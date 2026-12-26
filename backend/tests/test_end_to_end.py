"""The whole product in one run: webhook, queue, worker, approval, fix PR.

Only GitHub, Gemini and the login provider are replaced. The HTTP API, the
PostgreSQL queue, the worker and every workflow are the real ones.
"""

import asyncio
import hashlib
import hmac
import json
import os
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import jwt
import pytest
from alembic import command
from alembic.config import Config
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app import main
from app.api.v1 import delivery, platform
from app.api.v1.webhooks import github as webhook
from app.core import config as app_config
from app.integrations.gemini.client import GeminiClient
from app.modules.ci import delivery_store as webhook_store
from app.modules.delivery import store as job_store
from app.modules.delivery import worker
from app.modules.platform_auth import oidc
from app.modules.platform_auth import store as platform_store
from app.modules.repairs import store as repair_store
from app.modules.repairs.schemas import PatchContentDraft, RepairPlanDraft
from app.modules.repositories import service as repository_service
from app.modules.reviews.schemas import ReviewDraft
from evals.dataset import load_cases
from evals.github import HEAD_BRANCH, CaseGitHub

SERVER_URL = os.getenv("ADE_POSTGRES_TEST_URL")
BACKEND_DIR = Path(__file__).resolve().parents[1]
ISSUER = "https://issuer.example/"
SECRET = "webhook-secret"
INSTALLATION_ID = 77
REPOSITORY_ID = 501
API = "/api/v1"

pytestmark = pytest.mark.skipif(
    not SERVER_URL,
    reason="Set ADE_POSTGRES_TEST_URL to an isolated PostgreSQL test database.",
)


class FakeGitHub(CaseGitHub):
    """One repository that also accepts a new branch and pull request."""

    def __init__(self, case):
        super().__init__(case)
        self.commits = []
        self.pulls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def get_repository(self, owner, repo):
        return {
            "id": REPOSITORY_ID,
            "name": repo,
            "owner": {"id": 9, "login": owner},
        }

    async def find_pull_request_by_branch(self, owner, repo, branch):
        return next((p for p in self.pulls if p["head"] == branch), None)

    async def create_commit_on_new_branch(self, owner, repo, **commit):
        self.commits.append(commit)
        return "c" * 40

    async def create_pull_request(self, owner, repo, **pull):
        pull.update(number=21, html_url="https://github.example/pull/21")
        self.pulls.append(pull)
        return pull


@pytest.fixture
def database(monkeypatch):
    """A database of its own, so no job of another test is picked up."""
    name = f"ade_e2e_{uuid4().hex}"
    server = create_engine(SERVER_URL, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    url = make_url(SERVER_URL).set(database=name)
    monkeypatch.setenv(
        "REPOSITORY_INTELLIGENCE_DATABASE_URL",
        url.render_as_string(hide_password=False),
    )
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    command.upgrade(config, "head")
    # These keep the database they first connected to.
    for module, attribute in (
        (webhook_store, "_default_store"),
        (job_store, "_default_store"),
        (platform_store, "_default_store"),
        (repair_store, "_default_store"),
        (repository_service, "_default_cache"),
        (worker, "_default_worker"),
    ):
        monkeypatch.setattr(module, attribute, None)
    # The app decides this from the environment when it is imported.
    monkeypatch.setattr(
        main,
        "settings",
        replace(main.settings, delivery_worker_enabled=True),
    )
    yield
    with server.connect() as connection:
        connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
    server.dispose()


@pytest.fixture
def token(monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(oidc, "_jwks_client", lambda _: SimpleNamespace(
        get_signing_key_from_jwt=lambda _: SimpleNamespace(
            key=key.public_key(),
        ),
    ))
    for name, value in {
        "OIDC_ISSUER": ISSUER,
        "OIDC_AUDIENCE": "ade",
        "OIDC_JWKS_URL": f"{ISSUER}jwks",
        "PLATFORM_BOOTSTRAP_ISSUER": ISSUER,
        "PLATFORM_BOOTSTRAP_SUBJECT": "owner",
    }.items():
        monkeypatch.setenv(name, value)
    return jwt.encode(
        {
            "iss": ISSUER,
            "aud": "ade",
            "sub": "owner",
            "exp": int(time.time()) + 600,
        },
        key,
        algorithm="RS256",
    )


@pytest.fixture
def github(monkeypatch):
    """A pull request with a known bug, and an AI that finds and fixes it."""
    case = next(c for c in load_cases() if c.id == "py-last-unit")
    bug = case.bugs[0]
    line = max(bug.lines)
    fake = FakeGitHub(case)

    async def installation_token(_):
        return {"token": "test"}

    async def installation(installation_id):
        return {
            "installation_id": installation_id,
            "account_id": 9,
            "account_login": "acme",
        }

    async def answer(_self, _prompt, schema):
        if schema is ReviewDraft:
            return ReviewDraft.model_validate({
                "summary": "One defect was found in the change.",
                "findings": [{
                    "title": "The last unit cannot be sold",
                    "severity": "high",
                    "category": "correctness",
                    "confidence": 0.95,
                    "file_path": bug.file,
                    "line_start": line,
                    "line_end": line,
                    "evidence": case.head[bug.file].splitlines()[line - 1],
                    "explanation": bug.summary,
                    "recommendation": "Allow a remaining stock of zero.",
                }],
            })
        if schema is RepairPlanDraft:
            return RepairPlanDraft.model_validate({
                "summary": "Correct the stock comparison.",
                "changes": [{
                    "file_path": bug.file,
                    "source_refs": ["pr:1:finding:0"],
                    "rationale": "Selling the last unit must succeed.",
                }],
            })
        assert schema is PatchContentDraft
        return PatchContentDraft.model_validate({
            "summary": "Allow the last unit to be sold.",
            "files": [{
                "file_path": bug.file,
                "content": case.fixed[bug.file],
            }],
        })

    for module in (delivery, platform, worker):
        monkeypatch.setattr(module, "GitHubClient", lambda **_: fake)
        monkeypatch.setattr(
            module,
            "get_installation_access_token",
            installation_token,
        )
    monkeypatch.setattr(platform, "get_installation_metadata", installation)
    # Reviews refuse to start without a key, even though none is used here.
    monkeypatch.setattr(app_config, "settings", replace(
        app_config.settings,
        gemini_api_key="test",
    ))
    monkeypatch.setattr(GeminiClient, "__init__", lambda _self: None)
    monkeypatch.setattr(GeminiClient, "close", lambda _self: asyncio.sleep(0))
    monkeypatch.setattr(GeminiClient, "generate_structured", answer)
    monkeypatch.setattr(webhook, "WEBHOOK_SECRET", SECRET)
    return fake


@pytest.fixture
def client(database, github, token):
    # psycopg's async mode needs the selector loop on Windows.
    with TestClient(main.app, backend_options={
        "loop_factory": asyncio.SelectorEventLoop,
    }) as test_client:
        test_client.headers["Authorization"] = f"Bearer {token}"
        yield test_client


def _create(client, path, body):
    response = client.post(f"{API}/platform{path}", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _send_webhook(client, github, delivery_id, secret=SECRET):
    body = json.dumps({
        "action": "opened",
        "repository": {"id": REPOSITORY_ID, "full_name": "acme/orders-api"},
        "installation": {"id": INSTALLATION_ID},
        "pull_request": {
            "number": 1,
            "head": {
                "sha": github.head_sha,
                "ref": HEAD_BRANCH,
                "repo": {"id": REPOSITORY_ID},
            },
            "base": {"ref": "main"},
        },
    }).encode()
    signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post(f"{API}/webhooks/github", content=body, headers={
        "X-GitHub-Event": "pull_request",
        "X-GitHub-Delivery": delivery_id,
        "X-Hub-Signature-256": f"sha256={signature}",
    })


def _wait_for_job(client, job_id):
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        job = client.get(f"{API}/delivery/jobs/{job_id}").json()
        if job["status"] not in {"pending", "running"}:
            return job
        time.sleep(0.2)
    pytest.fail(f"The worker did not finish the job: {job}")


def test_webhook_to_human_approved_fix(client, github):
    organization = _create(client, "/organizations", {"slug": "acme"})
    organization_id = organization["organization_id"]
    client.headers["X-Organization-ID"] = organization_id
    base = f"/organizations/{organization_id}"
    _create(client, f"{base}/github-installations", {
        "installation_id": INSTALLATION_ID,
    })
    _create(client, f"{base}/repositories", {
        "owner": "acme",
        "repository": "orders-api",
        "installation_id": INSTALLATION_ID,
    })

    forged = _send_webhook(client, github, "delivery-0", secret="wrong")
    assert forged.status_code == 401

    queued = _send_webhook(client, github, "delivery-1").json()
    assert queued["status"] == "queued"
    repeated = _send_webhook(client, github, "delivery-1").json()
    assert repeated["status"] == "duplicate"

    job = _wait_for_job(client, queued["job_id"])
    assert job["status"] == "awaiting_approval", job
    findings = job["report"]["review_report"]["findings"]
    assert [item["title"] for item in findings] == [
        "The last unit cannot be sold",
    ]
    # Nothing reaches GitHub until a person approves.
    assert github.commits == [] and github.pulls == []

    publish = f"{API}/delivery/jobs/{queued['job_id']}/publish-fix"
    signed_out = client.post(publish, headers={"Authorization": ""})
    assert signed_out.status_code == 401
    assert github.commits == []

    published = client.post(publish).json()
    assert published["pull_number"] == 21
    bug_file = github.case.bugs[0].file
    assert github.commits[0]["files"] == {
        bug_file: github.case.fixed[bug_file],
    }
    assert github.commits[0]["branch"].startswith("ai-fix/")
    assert github.pulls[0]["base"] == HEAD_BRANCH

    again = client.post(publish).json()
    assert again["created"] is False
    assert len(github.pulls) == 1

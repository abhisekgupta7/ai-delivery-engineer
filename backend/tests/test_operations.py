import asyncio
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import main
from app.integrations.gemini.client import provider_schema
from app.integrations.github.auth import get_private_key
from app.integrations.github.client import (
    GitHubAPIError,
    GitHubClient,
    gather_bounded,
)
from app.modules.ci.classification import classify_failure_text
from app.modules.ci.context_builder import _extract_log_text
from app.modules.ci.schemas import CIFailureClass, CIWorkflowStep
from app.modules.pull_requests.prompt_budget import serialize_within_budget
from app.modules.reviews.schemas import ReviewDraft, ReviewFinding
from app.workflows import delivery_orchestration


def test_metrics_reports_delivery_gauges(monkeypatch):
    monkeypatch.setattr(
        main,
        "get_delivery_store",
        lambda: SimpleNamespace(operational_metrics=lambda: {
            "queue_depth": 3,
            "active_leases": 1,
            "failures_24h": 0,
            "oldest_pending_seconds": 2.5,
        }),
    )
    response = TestClient(main.app).get("/metrics")
    assert response.status_code == 200
    assert "ade_delivery_queue_depth 3" in response.text


def test_metrics_need_the_token_once_one_is_set(monkeypatch):
    monkeypatch.setenv("METRICS_TOKEN", "metrics-secret")
    monkeypatch.setattr(main, "get_delivery_store", lambda: SimpleNamespace(
        operational_metrics=lambda: dict.fromkeys((
            "queue_depth",
            "active_leases",
            "failures_24h",
            "oldest_pending_seconds",
        ), 0),
    ))
    client = TestClient(main.app)
    for value, status in (
        (None, 401),
        ("Bearer wrong", 401),
        ("Bearer metrics-secret", 200),
    ):
        headers = {"Authorization": value} if value else {}
        assert client.get("/metrics", headers=headers).status_code == status


@pytest.mark.parametrize("stored", [
    "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----\n",
    r"-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----",
])
def test_github_key_can_come_from_a_variable(monkeypatch, stored):
    monkeypatch.setenv("GITHUB_APP_ID", "1")
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "secret")
    monkeypatch.setenv("GITHUB_PRIVATE_KEY", stored)
    monkeypatch.setenv("GITHUB_PRIVATE_KEY_PATH", "missing.pem")
    assert get_private_key().splitlines()[1] == "abc"
    assert main._github_configuration_ready()

    monkeypatch.delenv("GITHUB_PRIVATE_KEY")
    assert not main._github_configuration_ready()


@pytest.mark.parametrize("image, docker, expected", [
    (None, False, 200),
    ("python@sha256:" + "a" * 64, True, 200),
    ("python@sha256:" + "a" * 64, False, 503),
    ("python:latest", True, 503),
])
def test_readiness_gates_on_verification_only_when_configured(
    monkeypatch,
    image,
    docker,
    expected,
):
    for name in ("OIDC_ISSUER", "OIDC_AUDIENCE", "OIDC_JWKS_URL"):
        monkeypatch.setenv(name, "https://issuer.example")
    monkeypatch.setattr(main, "_github_configuration_ready", lambda: True)
    monkeypatch.setattr(main, "_database_ready", lambda: True)
    monkeypatch.setattr(main, "_docker_runtime_ready", lambda: docker)
    monkeypatch.setattr(main, "settings", SimpleNamespace(
        review_enabled=False,
        code_quality_enabled=False,
        ci_diagnosis_enabled=False,
        gemini_api_key=None,
        verification_python_image=image,
        verification_node_image=None,
    ))
    assert TestClient(main.app).get("/ready").status_code == expected


@pytest.mark.skipif(sys.platform != "win32", reason="Windows event loops")
def test_worker_rejects_unsupported_windows_event_loop():
    async def check():
        main._require_worker_compatible_event_loop()

    with pytest.raises(RuntimeError, match="python -m app"):
        asyncio.run(check(), loop_factory=asyncio.ProactorEventLoop)
    asyncio.run(check(), loop_factory=asyncio.SelectorEventLoop)


@pytest.mark.asyncio
async def test_default_patch_application_forwards_organization(monkeypatch):
    received = {}

    async def apply(github, proposal, approval_id, **kwargs):
        received.update(kwargs)
        return "applied"

    monkeypatch.setattr(delivery_orchestration, "apply_approved_repair", apply)
    specialists = delivery_orchestration.DefaultDeliverySpecialists()
    # Same positional call the orchestration graph makes.
    result = await specialists.apply_patch(None, None, "id", None, "org-1")
    assert result == "applied"
    assert received == {"organization_id": "org-1", "store": None}


@pytest.mark.asyncio
@pytest.mark.parametrize("size, allowed", [(0, True), (12, False)])
async def test_file_content_accepts_only_genuinely_empty_files(size, allowed):
    client = GitHubClient(access_token="token")

    async def request(*args, **kwargs):
        return SimpleNamespace(json=lambda: {
            "type": "file",
            "encoding": "base64",
            "content": "",
            "size": size,
        })

    client._request = request
    try:
        if allowed:
            assert await client.get_file_content("o", "r", "a.ts", "sha") == ""
        else:
            with pytest.raises(GitHubAPIError, match="empty content"):
                await client.get_file_content("o", "r", "a.ts", "sha")
    finally:
        await client.close()


def test_provider_schema_moves_limits_into_hints():
    schema = provider_schema(ReviewDraft)
    assert "maxLength" not in str(schema) and "maxItems" not in str(schema)
    finding = schema["$defs"]["ReviewFinding"]
    assert set(finding["properties"]) == set(ReviewFinding.model_fields)
    assert "at most 160 characters" in (
        finding["properties"]["title"]["description"]
    )


def test_prompt_budget_keeps_source_diffs_ahead_of_bulk_content():
    context = {
        "changed_files": [
            {
                "filename": "package-lock.json",
                "patch": "+lock",
                "content": "L" * 50_000,
            },
            {
                "filename": "src/pay.ts",
                "patch": "+charge()",
                "content": "S" * 3_000,
            },
        ],
        "related_files": [{"path": "src/a.ts", "content": "R" * 3_000}],
    }
    roomy = serialize_within_budget(context, 10_000)
    assert "LLL" not in roomy and "SSS" in roomy and "RRR" in roomy

    tight = serialize_within_budget(context, 1_000)
    assert "+charge()" in tight and "[OMITTED" in tight
    assert "SSS" not in tight and "RRR" not in tight
    assert len(tight) <= 1_000
    assert context["changed_files"][0]["content"].startswith("LLL")


@pytest.mark.asyncio
async def test_gather_bounded_limits_concurrency_and_propagates_errors():
    active = peak = 0

    async def fetch(item):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.001)
        active -= 1
        if item == "bad":
            raise GitHubAPIError("boom")
        return item

    assert await gather_bounded(fetch, range(30)) == list(range(30))
    assert 1 < peak <= 8
    with pytest.raises(GitHubAPIError, match="boom"):
        await gather_bounded(fetch, ["bad", "ok"])


def test_plain_text_job_log_keeps_the_failed_step():
    stamp = "2026-12-25T13:03:15.9002487Z "
    log = "\n".join(stamp + line for line in [
        "##[group]Run npm ci",
        "installed",
        "##[group]Run npx tsc --noEmit",
        "token=ghp_" + "A" * 36,
        "##[error]src/a.ts(3,5): error TS18047: 'user' is possibly 'null'.",
        "##[error]Process completed with exit code 2.",
        "Post job cleanup.",
    ]).encode("utf-8-sig")
    steps = [CIWorkflowStep(name="Run npx tsc --noEmit")]

    text, truncated, status = _extract_log_text(log, steps, 5_000)
    assert (truncated, status) == (False, "available")
    assert text.startswith("##[group]Run npx tsc")
    assert text.endswith("exit code 2.")
    assert "installed" not in text and "ghp_A" not in text
    assert CIFailureClass.TYPE_CHECK in {
        signal.category for signal in classify_failure_text(text)
    }

    tail, truncated, _ = _extract_log_text(log, steps, 60)
    assert truncated and tail.endswith("exit code 2.") and len(tail) == 60

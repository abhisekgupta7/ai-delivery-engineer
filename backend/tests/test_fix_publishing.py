import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from test_phase5_repairs import (
    HEAD_SHA,
    PROPOSED,
    SOURCE,
    TEST_ORG_ID,
    FakeGitHub,
    _git_blob_sha,
    _plan_and_proposal,
    _register_proposal,
    repair_store,  # noqa: F401 (fixture)
)

from app.api.v1 import delivery
from app.api.v1.dependencies import current_organization, current_principal
from app.integrations.github.client import GitHubAPIError, GitHubClient
from app.main import app
from app.modules.platform_auth.schemas import (
    AuthenticatedPrincipal,
    OrganizationContext,
)
from app.modules.repairs.publisher import publish_approved_fix
from app.modules.repairs.schemas import RepairApprovalKind
from app.modules.repairs.store import RepairApprovalError
from app.modules.repairs.validation import RepairValidationError


class PublishingGitHub(FakeGitHub):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.commits = []
        self.pulls = []

    async def find_pull_request_by_branch(self, owner, repo, branch):
        return next((p for p in self.pulls if p["head"] == branch), None)

    async def create_commit_on_new_branch(self, owner, repo, **kwargs):
        self.commits.append(kwargs)
        return "c" * 40

    async def create_pull_request(self, owner, repo, **kwargs):
        pull = {**kwargs, "number": 21, "html_url": "https://github.test/21"}
        self.pulls.append(pull)
        return pull


def _approve(store, proposal, kind=RepairApprovalKind.PUBLISH_GITHUB_PR):
    return str(store.record_approval(
        proposal,
        "admin",
        kind,
        organization_id=TEST_ORG_ID,
        approved_by_issuer="https://issuer.test",
        approved_by_subject="admin",
    ).approval_id)


@pytest.mark.asyncio
async def test_approved_fix_opens_one_pull_request_on_a_new_branch(
    repair_store,  # noqa: F811
):
    _, proposal = _plan_and_proposal()
    _register_proposal(repair_store, proposal)
    approval_id = _approve(repair_store, proposal)
    github = PublishingGitHub()

    async def publish():
        return await publish_approved_fix(
            github,
            proposal,
            approval_id,
            organization_id=TEST_ORG_ID,
            store=repair_store,
        )

    first = await publish()
    second = await publish()

    assert first.created and not second.created
    assert first.pull_number == second.pull_number == 21
    assert len(github.commits) == len(github.pulls) == 1
    assert first.branch.startswith("ai-fix/")
    assert github.pulls[0]["base"] == "feature/repair"
    assert github.commits[0]["base_commit_sha"] == HEAD_SHA
    assert github.commits[0]["files"] == {"src/math.py": PROPOSED}
    events = [item["event_type"] for item in repair_store.list_audit(
        proposal.patch_digest, organization_id=TEST_ORG_ID,
    )]
    assert events.count("github_pr_published") == 1


@pytest.mark.asyncio
async def test_publishing_needs_its_own_approval(repair_store):  # noqa: F811
    _, proposal = _plan_and_proposal()
    _register_proposal(repair_store, proposal)
    apply_only = _approve(
        repair_store, proposal, RepairApprovalKind.APPLY_PATCH,
    )
    github = PublishingGitHub()
    with pytest.raises(RepairApprovalError):
        await publish_approved_fix(
            github,
            proposal,
            apply_only,
            organization_id=TEST_ORG_ID,
            store=repair_store,
        )
    assert github.commits == []


@pytest.mark.asyncio
@pytest.mark.parametrize("moved", [
    {"branch_sha": "d" * 40},
    {"file_sha": "e" * 40},
])
async def test_publishing_stops_when_the_branch_moved(
    repair_store,  # noqa: F811
    moved,
):
    _, proposal = _plan_and_proposal()
    _register_proposal(repair_store, proposal)
    approval_id = _approve(repair_store, proposal)
    github = PublishingGitHub(**moved)
    with pytest.raises(RepairValidationError):
        await publish_approved_fix(
            github,
            proposal,
            approval_id,
            organization_id=TEST_ORG_ID,
            store=repair_store,
        )
    assert github.commits == [] and github.pulls == []


def _git_api(existing_tree=None):
    """Minimal Git data API; existing_tree simulates a taken branch name."""
    writes = []

    def handle(request):
        path = request.url.path
        if request.method == "POST":
            writes.append((path, json.loads(request.content)))
            if path.endswith("/git/refs") and existing_tree:
                return httpx.Response(422, json={})
            return httpx.Response(201, json={
                "sha": "new-tree" if path.endswith("trees") else "new-commit",
            })
        if "/branches/" in path:
            return httpx.Response(200, json={"commit": {"sha": "old-commit"}})
        if "/git/trees/" in path:
            return httpx.Response(200, json={"tree": [{
                "path": "run.sh",
                "mode": "100755",
                "type": "blob",
                "sha": _git_blob_sha(SOURCE),
            }]})
        if path.endswith("old-commit"):
            return httpx.Response(200, json={
                "sha": "old-commit",
                "tree": {"sha": existing_tree},
                "parents": [{"sha": HEAD_SHA}],
            })
        return httpx.Response(200, json={
            "sha": HEAD_SHA, "tree": {"sha": "root"}, "parents": [],
        })

    client = GitHubClient(access_token="token")
    client._client = httpx.AsyncClient(
        base_url="https://api.github.test",
        transport=httpx.MockTransport(handle),
    )
    return client, writes


async def _commit(client, path="run.sh"):
    async with client:
        return await client.create_commit_on_new_branch(
            "example",
            "sample",
            branch="ai-fix/abc",
            base_commit_sha=HEAD_SHA,
            message="fix",
            files={path: "new"},
        )


@pytest.mark.asyncio
async def test_commit_preserves_mode_and_only_creates_a_ref():
    client, writes = _git_api()
    assert await _commit(client) == "new-commit"
    tree, commit, ref = (body for _, body in writes)
    assert tree["base_tree"] == "root"
    assert tree["tree"][0]["mode"] == "100755"
    assert commit["parents"] == [HEAD_SHA]
    assert ref == {"ref": "refs/heads/ai-fix/abc", "sha": "new-commit"}


@pytest.mark.asyncio
async def test_existing_fix_branch_is_reused_only_for_the_same_change():
    client, _ = _git_api(existing_tree="new-tree")
    assert await _commit(client) == "old-commit"
    client, _ = _git_api(existing_tree="someone-elses-tree")
    with pytest.raises(GitHubAPIError, match="different changes"):
        await _commit(client)


@pytest.mark.asyncio
async def test_commit_cannot_add_files_missing_from_the_base():
    client, writes = _git_api()
    with pytest.raises(GitHubAPIError, match="missing"):
        await _commit(client, "other.py")
    assert writes == []


@pytest.fixture
def publish_api(monkeypatch):
    context = {"role": "admin"}
    app.dependency_overrides[current_principal] = lambda: (
        AuthenticatedPrincipal(
            issuer="https://issuer.test", subject="admin", expires_at=9e9,
        )
    )
    app.dependency_overrides[current_organization] = lambda: (
        OrganizationContext(
            organization_id=TEST_ORG_ID,
            slug="org",
            role=context["role"],
            max_concurrent_jobs=1,
            daily_job_limit=1,
        )
    )
    _, proposal = _plan_and_proposal()
    context["job"] = SimpleNamespace(
        report=SimpleNamespace(patch_proposal=proposal),
    )
    monkeypatch.setattr(
        delivery, "get_delivery_job", lambda *_, **__: context["job"],
    )
    monkeypatch.setattr(delivery, "get_platform_store", lambda: (
        SimpleNamespace(require_repository=lambda *_: 456)
    ))
    monkeypatch.setattr(delivery, "record_human_approval", lambda *_, **__: (
        SimpleNamespace(approval_id="approval")
    ))

    async def token(_):
        return {"token": "token"}

    async def denied(*_, **__):
        raise GitHubAPIError("denied", status_code=403)

    monkeypatch.setattr(delivery, "get_installation_access_token", token)
    monkeypatch.setattr(delivery, "publish_approved_fix", denied)

    def post():
        return TestClient(app).post(
            f"/api/v1/delivery/jobs/{TEST_ORG_ID}/publish-fix",
        )

    yield context, post
    app.dependency_overrides.clear()


def test_publish_endpoint_guards(publish_api):
    context, post = publish_api
    response = post()
    assert response.status_code == 502
    assert "write access" in response.json()["detail"]

    context["job"] = SimpleNamespace(report=None)
    assert post().status_code == 409

    context["role"] = "operator"
    assert post().status_code == 403

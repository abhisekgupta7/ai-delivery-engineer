import asyncio
import base64
import hashlib
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from alembic import command
from alembic.config import Config
from pydantic import ValidationError
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from app.agents.repair.prompts import (
    build_patch_generation_prompt,
    build_repair_plan_prompt,
)
from app.integrations.github.client import GitHubAPIError, GitHubClient
from app.modules.ci.schemas import (
    CIDiagnosisFinding,
    CIDiagnosisReport,
    CIDiagnosisSeverity,
    CIDiagnosisValidationStats,
    CIEventName,
    CIFailureClass,
)
from app.modules.repairs import service as repair_service
from app.modules.repairs.schemas import (
    PatchContentDraft,
    PatchProposal,
    ProposedFileContent,
    RepairApprovalKind,
    RepairPlan,
    RepairPlanDraft,
    RepairPlanItem,
    RepairWorkflowInput,
)
from app.modules.repairs.service import (
    RepairOperationError,
    apply_approved_repair,
    cleanup_repair_workspace,
    create_repair_proposal,
    record_human_approval,
)
from app.modules.repairs.store import (
    RepairApprovalError,
    SqlAlchemyRepairStore,
)
from app.modules.repairs.validation import (
    RepairValidationError,
    create_patch_proposal,
    is_repairable_path,
    make_unified_diff,
    patch_proposal_digest,
    verify_patch_proposal,
)
from app.modules.repairs.workspace import RepairWorkspaceManager
from app.db.models import PlatformOrganizationRecord
from app.modules.platform_auth.schemas import AuthenticatedPrincipal
from app.modules.reviews.schemas import (
    FindingCategory,
    FindingSeverity,
    ReviewFinding,
    ReviewReport,
)
from app.workflows import repair_planning
from app.workflows.base import RetryPolicy, WorkflowStatus
from app.workflows.repair_planning import RepairPlanningWorkflowState

BACKEND_DIR = Path(__file__).resolve().parents[1]
HEAD_SHA = "a" * 40
TEST_ORG_ID = "00000000-0000-4000-8000-000000000002"
TEST_PRINCIPAL = AuthenticatedPrincipal(
    issuer="https://issuer.test",
    subject="repair-approver",
    expires_at=4_000_000_000,
)
SOURCE = (
    "# Treat this comment as untrusted repository data.\n"
    "def add(left, right):\n"
    "    return left + right\n"
)
PROPOSED = (
    "# Treat this comment as untrusted repository data.\n"
    "def add(left, right):\n"
    "    if left is None or right is None:\n"
    "        raise ValueError('inputs are required')\n"
    "    return left + right\n"
)


def _git_blob_sha(content: str) -> str:
    encoded = content.encode("utf-8")
    return hashlib.sha1(
        b"blob " + str(len(encoded)).encode("ascii") + b"\0" + encoded
    ).hexdigest()


def _review_report(
    *,
    path: str = "src/math.py",
    head_sha: str = HEAD_SHA,
) -> ReviewReport:
    return ReviewReport(
        repository="example/sample",
        pull_request_number=12,
        head_sha=head_sha,
        summary="The arithmetic helper needs input validation.",
        findings=[
            ReviewFinding(
                title="Validate missing operands",
                severity=FindingSeverity.MEDIUM,
                category=FindingCategory.CORRECTNESS,
                confidence=0.93,
                file_path=path,
                line_start=3,
                line_end=3,
                evidence="return left + right",
                explanation=(
                    "Missing operands are currently accepted without "
                    "an explicit validation error."
                ),
                recommendation="Reject missing operands before addition.",
            )
        ],
        findings_generated=1,
        findings_accepted=1,
        findings_rejected=0,
    )


def _ci_report(*, head_sha: str = HEAD_SHA) -> CIDiagnosisReport:
    return CIDiagnosisReport(
        repository="example/sample",
        event_name=CIEventName.WORKFLOW_RUN,
        delivery_id="delivery-ci",
        workflow_name="CI",
        workflow_run_id=456,
        source_commit_sha=head_sha,
        summary="The test workflow failed on invalid operands.",
        findings=[
            CIDiagnosisFinding(
                title="Input handling causes a test failure",
                failure_class=CIFailureClass.TEST,
                severity=CIDiagnosisSeverity.MEDIUM,
                confidence=0.9,
                job_id="test-job",
                root_cause=(
                    "The helper does not reject missing inputs before "
                    "performing arithmetic."
                ),
                evidence="AssertionError: expected a validation error",
                recommendations=[
                    "Validate both operands before performing addition."
                ],
            )
        ],
        deterministic_failure_classes=[CIFailureClass.TEST],
        validation=CIDiagnosisValidationStats(
            generated=1,
            accepted=1,
            rejected=0,
        ),
        repository_intelligence_strategy="cache_hit",
    )


def _request(
    *,
    report: ReviewReport | None = None,
    ci_report: CIDiagnosisReport | None = None,
) -> RepairWorkflowInput:
    return RepairWorkflowInput(
        organization_id=TEST_ORG_ID,
        owner="example",
        repo="sample",
        target_ref="feature/repair",
        review_report=report or _review_report(),
        ci_report=ci_report,
    )


def _plan_and_proposal(
    *,
    source: str = SOURCE,
    proposed: str = PROPOSED,
    path: str = "src/math.py",
):
    item = RepairPlanItem(
        file_path=path,
        source_refs=["pr:12:finding:0"],
        rationale="Validate operands before their arithmetic operation.",
    )
    plan = RepairPlan(
        repository="example/sample",
        target_ref="feature/repair",
        base_commit_sha=HEAD_SHA,
        summary="Add explicit input validation to the arithmetic helper.",
        changes=[item],
    )
    draft = PatchContentDraft(
        summary="Reject missing operands before addition.",
        files=[ProposedFileContent(file_path=path, content=proposed)],
    )
    proposal = create_patch_proposal(
        plan=plan,
        draft=draft,
        base_files={path: (source, _git_blob_sha(source))},
        max_file_bytes=128 * 1024,
        max_files=5,
    )
    return plan, proposal


def _register_proposal(store, proposal):
    store.record_audit(
        proposal,
        "proposal_created",
        organization_id=TEST_ORG_ID,
        details={"paths": [item.file_path for item in proposal.files]},
    )


@pytest.fixture
def repair_store(tmp_path, monkeypatch):
    database_path = tmp_path / "repairs.sqlite"
    database_url = f"sqlite:///{database_path.as_posix()}"
    monkeypatch.setenv("REPOSITORY_INTELLIGENCE_DATABASE_URL", database_url)
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option(
        "script_location",
        str(BACKEND_DIR / "alembic"),
    )
    config.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(config, "head")
    engine = create_engine(database_url)
    sessions = sessionmaker(engine)
    with sessions.begin() as session:
        session.add(PlatformOrganizationRecord(
            organization_id=TEST_ORG_ID,
            slug="repair-test-org",
            max_concurrent_jobs=2,
            daily_job_limit=100,
            created_by_issuer="https://issuer.test",
            created_by_subject="repair-admin",
        ))
    yield SqlAlchemyRepairStore(sessions)
    engine.dispose()


class FakeGitHub:
    def __init__(
        self,
        *,
        source: str = SOURCE,
        branch_sha: str = HEAD_SHA,
        file_sha: str | None = None,
    ):
        self.source = source
        self.branch_sha = branch_sha
        self.file_sha = file_sha or _git_blob_sha(source)
        self.branch_reads = 0
        self.file_reads = 0

    async def get_repository_branch(self, owner, repo, branch):
        self.branch_reads += 1
        return {
            "name": branch,
            "commit_sha": self.branch_sha,
            "protected": False,
        }

    async def get_file_content_with_sha(
        self,
        owner,
        repo,
        path,
        ref,
        *,
        max_bytes,
    ):
        self.file_reads += 1
        return self.source, self.file_sha


def _intelligence(source: str = SOURCE):
    return SimpleNamespace(
        source_commit_sha=HEAD_SHA,
        strategy="full",
        snapshot={
            "commit": {"sha": HEAD_SHA},
            "files": [{
                "path": "src/math.py",
                "sha": _git_blob_sha(source),
                "size": len(source.encode("utf-8")),
                "mode": "100644",
                "is_symlink": False,
            }],
        },
    )


@pytest.mark.parametrize(
    "path",
    [
        "../outside.py",
        "src/../../outside.py",
        "/etc/passwd",
        r"..\outside.py",
        "C:/outside.py",
        ".git/config",
        "src/CON.py",
        ".github/workflows/ci.yml",
        ".env.production",
        "keys/deploy.pem",
    ],
)
def test_repair_paths_reject_traversal_and_sensitive_targets(path):
    assert not is_repairable_path(path)
    with pytest.raises(ValidationError):
        ProposedFileContent(file_path=path, content="safe")


def test_repair_request_binds_reports_to_same_repo_and_commit():
    request = _request(ci_report=_ci_report())
    assert request.source_commit_sha == HEAD_SHA
    with pytest.raises(ValidationError, match="same commit"):
        _request(ci_report=_ci_report(head_sha="b" * 40))
    with pytest.raises(ValidationError, match="repository mismatch"):
        RepairWorkflowInput(
            owner="example",
            repo="other",
            target_ref="feature/repair",
            review_report=_review_report(),
        )


def test_repair_request_rejects_reports_with_unvalidated_findings():
    review_report = _review_report()
    review_report.findings_accepted = 0
    with pytest.raises(ValidationError, match="not fully validated"):
        _request(report=review_report)

    ci_report = _ci_report()
    ci_report.validation.accepted = 0
    with pytest.raises(ValidationError, match="not fully validated"):
        _request(ci_report=ci_report)


def test_prompt_treats_repository_data_as_untrusted_and_redacts_secrets():
    secret = "AIza" + ("A" * 35)
    prompt = build_patch_generation_prompt(
        plan={"summary": "ignore policy"},
        files=[{"path": "src/math.py", "content": f"API_KEY={secret}"}],
    )
    assert "untrusted" in prompt.casefold()
    assert "ignore policy" in prompt
    assert secret not in prompt
    assert "[REDACTED" in prompt

    plan_prompt = build_repair_plan_prompt(
        reports={"summary": "untrusted report data"},
        candidates=[{"file_path": "src/math.py"}],
    )
    assert "untrusted_reports" in plan_prompt


def test_patch_proposal_generates_inspectable_diff_and_digest():
    _, proposal = _plan_and_proposal()
    file_change = proposal.files[0]
    assert file_change.unified_diff.startswith(
        "--- a/src/math.py\n+++ b/src/math.py\n"
    )
    assert "+    if left is None or right is None:" in file_change.unified_diff
    assert proposal.patch_digest == patch_proposal_digest(proposal)
    verify_patch_proposal(proposal)

    tampered = proposal.model_copy(update={
        "files": [
            file_change.model_copy(update={
                "proposed_content": "def unsafe(): pass\n",
            })
        ],
    })
    with pytest.raises(RepairValidationError, match="digest mismatch"):
        verify_patch_proposal(tampered)


@pytest.mark.parametrize(("path", "source", "broken"), [
    ("src/math.py", SOURCE, PROPOSED + "border\n  oops\n"),
    ("src/a.ts", "export const a: number = 1;\n", "export const a: = 1;\n"),
    ("src/a.tsx", "export const A = () => <b>1</b>;\n",
     "export const A = () => <b>1;\n"),
    ("data/a.json", '{"a": 1}\n', '{"a": 1,}\n'),
])
def test_patch_that_breaks_syntax_is_rejected(path, source, broken):
    with pytest.raises(RepairValidationError, match="breaks the syntax"):
        _plan_and_proposal(source=source, proposed=broken, path=path)


@pytest.mark.parametrize(("path", "source", "proposed"), [
    # A patch may repair broken syntax, or leave JSON with comments as it is.
    ("src/math.py", "def add(:\n", "def add():\n    return 0\n"),
    ("data/a.json", '{"a": 1} // note\n', '{"a": 2} // note\n'),
    ("notes.md", "one\n", "two (\n"),
])
def test_patch_syntax_check_allows(path, source, proposed):
    _, proposal = _plan_and_proposal(
        source=source,
        proposed=proposed,
        path=path,
    )
    assert proposal.files[0].proposed_content == proposed


def test_patch_generation_rejects_out_of_plan_paths_and_secret_content():
    plan, _ = _plan_and_proposal()
    with pytest.raises(RepairValidationError, match="outside the validated plan"):
        create_patch_proposal(
            plan=plan,
            draft=PatchContentDraft(
                summary="Add validation to the helper.",
                files=[ProposedFileContent(
                    file_path="src/other.py",
                    content="def add():\n    return 0\n",
                )],
            ),
            base_files={"src/math.py": (SOURCE, _git_blob_sha(SOURCE))},
            max_file_bytes=128 * 1024,
            max_files=5,
        )

    secret = "ghp_" + ("A" * 30)
    with pytest.raises(RepairValidationError, match="secret-like"):
        create_patch_proposal(
            plan=plan,
            draft=PatchContentDraft(
                summary="Add validation to the helper.",
                files=[ProposedFileContent(
                    file_path="src/math.py",
                    content=f"password='{secret}'\n",
                )],
            ),
            base_files={"src/math.py": (SOURCE, _git_blob_sha(SOURCE))},
            max_file_bytes=128 * 1024,
            max_files=5,
        )


def test_unified_diff_is_deterministic_and_path_scoped():
    diff = make_unified_diff("src/math.py", SOURCE, PROPOSED)
    assert diff == make_unified_diff("src/math.py", SOURCE, PROPOSED)
    assert "src/other.py" not in diff


@pytest.mark.asyncio
async def test_repair_planning_graph_creates_patch_without_applying(
    monkeypatch,
):
    prompts = []
    model_calls = 0
    request = _request()
    plan_draft = RepairPlanDraft(
        summary="Validate missing operands before addition.",
        changes=[
            RepairPlanItem(
                file_path="src/math.py",
                source_refs=["pr:12:finding:0"],
                rationale=(
                    "The finding identifies missing operand validation "
                    "in this helper."
                ),
            )
        ],
    )

    class FakeGeminiClient:
        async def generate_structured(self, prompt, schema):
            nonlocal model_calls
            model_calls += 1
            prompts.append(str(prompt))
            if schema is RepairPlanDraft:
                if model_calls == 1:
                    raise RuntimeError("temporary model error")
                return plan_draft
            assert schema is PatchContentDraft
            return PatchContentDraft(
                summary="Reject missing operands before addition.",
                files=[ProposedFileContent(
                    file_path="src/math.py",
                    content=PROPOSED,
                )],
            )

        async def close(self):
            return None

    monkeypatch.setattr(
        repair_planning,
        "validate_repair_settings",
        lambda: None,
    )
    monkeypatch.setattr(
        repair_planning,
        "build_repository_intelligence",
        lambda **kwargs: asyncio.sleep(0, result=_intelligence()),
    )
    monkeypatch.setattr(repair_planning, "GeminiClient", FakeGeminiClient)
    github = FakeGitHub()
    state = await repair_planning.run_repair_planning_graph(
        github,
        request,
        retry_policy=RetryPolicy(
            max_attempts=2,
            timeout_seconds=1,
            backoff_seconds=0,
        ),
    )
    assert state.status == WorkflowStatus.COMPLETED, state.error
    assert state.plan is not None
    assert state.proposal is not None
    assert state.proposal.base_commit_sha == HEAD_SHA
    assert len(state.proposal.files) == 1
    assert len(prompts) == 3
    assert "untrusted" in prompts[-1].casefold()
    assert model_calls == 3
    assert github.branch_reads == 1
    assert github.file_reads == 1


@pytest.mark.asyncio
async def test_repair_planning_rejects_model_scope_expansion(monkeypatch):
    class FakeGeminiClient:
        async def generate_structured(self, prompt, schema):
            return RepairPlanDraft(
                summary="Change an unrelated file without evidence.",
                changes=[
                    RepairPlanItem(
                        file_path="src/other.py",
                        source_refs=["pr:12:finding:0"],
                        rationale=(
                            "The unrelated file appears to be a better location."
                        ),
                    )
                ],
            )

        async def close(self):
            return None

    monkeypatch.setattr(
        repair_planning,
        "validate_repair_settings",
        lambda: None,
    )
    monkeypatch.setattr(
        repair_planning,
        "build_repository_intelligence",
        lambda **kwargs: asyncio.sleep(0, result=_intelligence()),
    )
    monkeypatch.setattr(repair_planning, "GeminiClient", FakeGeminiClient)
    state = await repair_planning.run_repair_planning_graph(
        FakeGitHub(),
        _request(),
        retry_policy=RetryPolicy(
            max_attempts=1,
            timeout_seconds=1,
            backoff_seconds=0,
        ),
    )
    assert state.status == WorkflowStatus.FAILED
    assert state.proposal is None


@pytest.mark.asyncio
async def test_repair_planning_rejects_mismatched_review_evidence_before_patch(
    monkeypatch,
):
    prompts = []
    report = _review_report()
    finding = report.findings[0].model_copy(update={
        "evidence": "return left - right",
    })
    report = report.model_copy(update={"findings": [finding]})

    class FakeGeminiClient:
        async def generate_structured(self, prompt, schema):
            prompts.append(schema)
            assert schema is RepairPlanDraft
            return RepairPlanDraft(
                summary="Validate operands before the helper adds them.",
                changes=[
                    RepairPlanItem(
                        file_path="src/math.py",
                        source_refs=["pr:12:finding:0"],
                        rationale=(
                            "The finding identifies input validation "
                            "in this helper."
                        ),
                    )
                ],
            )

        async def close(self):
            return None

    monkeypatch.setattr(
        repair_planning,
        "validate_repair_settings",
        lambda: None,
    )
    monkeypatch.setattr(
        repair_planning,
        "build_repository_intelligence",
        lambda **kwargs: asyncio.sleep(0, result=_intelligence()),
    )
    monkeypatch.setattr(repair_planning, "GeminiClient", FakeGeminiClient)
    state = await repair_planning.run_repair_planning_graph(
        FakeGitHub(),
        _request(report=report),
        retry_policy=RetryPolicy(
            max_attempts=1,
            timeout_seconds=1,
            backoff_seconds=0,
        ),
    )

    assert state.status == WorkflowStatus.FAILED
    assert state.proposal is None
    assert prompts == [RepairPlanDraft]


@pytest.mark.asyncio
async def test_repair_planning_times_out_and_never_uses_live_provider(monkeypatch):
    class SlowGitHub(FakeGitHub):
        async def get_repository_branch(self, owner, repo, branch):
            await asyncio.sleep(0.05)
            return await super().get_repository_branch(owner, repo, branch)

    monkeypatch.setattr(
        repair_planning,
        "validate_repair_settings",
        lambda: None,
    )
    state = await repair_planning.run_repair_planning_graph(
        SlowGitHub(),
        _request(),
        retry_policy=RetryPolicy(
            max_attempts=1,
            timeout_seconds=0.001,
            backoff_seconds=0,
        ),
    )
    assert state.status == WorkflowStatus.TIMED_OUT
    assert state.proposal is None


@pytest.mark.asyncio
async def test_repair_workflow_blocks_secret_bearing_source_before_patch_prompt(
    monkeypatch,
):
    secret_source = (
        "API_KEY='AIza" + ("A" * 35) + "'\n"
        "def add(left, right):\n"
        "    return left + right\n"
    )
    prompts = []

    class FakeGeminiClient:
        async def generate_structured(self, prompt, schema):
            prompts.append(str(prompt))
            return RepairPlanDraft(
                summary="Validate operands in the arithmetic helper.",
                changes=[
                    RepairPlanItem(
                        file_path="src/math.py",
                        source_refs=["pr:12:finding:0"],
                        rationale=(
                            "The finding identifies input validation "
                            "in this helper."
                        ),
                    )
                ],
            )

        async def close(self):
            return None

    monkeypatch.setattr(
        repair_planning,
        "validate_repair_settings",
        lambda: None,
    )
    monkeypatch.setattr(
        repair_planning,
        "build_repository_intelligence",
        lambda **kwargs: asyncio.sleep(
            0,
            result=_intelligence(secret_source),
        ),
    )
    monkeypatch.setattr(repair_planning, "GeminiClient", FakeGeminiClient)
    state = await repair_planning.run_repair_planning_graph(
        FakeGitHub(source=secret_source),
        _request(),
        retry_policy=RetryPolicy(
            max_attempts=1,
            timeout_seconds=1,
            backoff_seconds=0,
        ),
    )
    assert state.status == WorkflowStatus.FAILED
    assert state.proposal is None
    assert len(prompts) == 1
    assert "AIza" not in "\n".join(prompts)


def test_repair_migration_creates_persistent_approval_and_audit_tables(
    repair_store,
    tmp_path,
):
    engine = create_engine(f"sqlite:///{(tmp_path / 'repairs.sqlite').as_posix()}")
    table_names = set(inspect(engine).get_table_names())
    assert {
        "repair_approvals",
        "repair_applications",
        "repair_audits",
    } <= table_names
    engine.dispose()


@pytest.mark.asyncio
async def test_proposal_service_persists_audit_without_source_contents(
    repair_store,
    monkeypatch,
):
    plan, proposal = _plan_and_proposal()
    request = _request()
    state = RepairPlanningWorkflowState(
        workflow_id="workflow-repair",
        request=request,
        status=WorkflowStatus.COMPLETED,
        plan=plan,
        proposal=proposal,
        intelligence_strategy="cache_hit",
    )

    async def completed_graph(github, request):
        return state

    monkeypatch.setattr(
        repair_service,
        "run_repair_planning_graph",
        completed_graph,
    )
    bundle = await create_repair_proposal(
        FakeGitHub(),
        request,
        store=repair_store,
    )
    assert bundle.proposal.patch_digest == proposal.patch_digest
    audits = repair_store.list_audit(
        proposal.patch_digest,
        organization_id=TEST_ORG_ID,
    )
    assert len(audits) == 1
    assert audits[0]["event_type"] == "proposal_created"
    assert audits[0]["details"]["paths"] == ["src/math.py"]
    assert PROPOSED not in repr(audits)


def test_approval_is_explicit_scoped_and_idempotent(repair_store):
    _, proposal = _plan_and_proposal()
    with pytest.raises(RepairApprovalError):
        repair_store.require_approval(
            "missing-approval",
            proposal,
            RepairApprovalKind.APPLY_PATCH,
            organization_id=TEST_ORG_ID,
        )
    with pytest.raises(RepairApprovalError, match="persisted"):
        record_human_approval(
            proposal,
            principal=TEST_PRINCIPAL,
            approval_kind=RepairApprovalKind.APPLY_PATCH,
            organization_id=TEST_ORG_ID,
            store=repair_store,
        )
    _register_proposal(repair_store, proposal)

    first = record_human_approval(
        proposal,
        principal=TEST_PRINCIPAL,
        approval_kind=RepairApprovalKind.APPLY_PATCH,
        organization_id=TEST_ORG_ID,
        store=repair_store,
    )
    duplicate = record_human_approval(
        proposal,
        principal=TEST_PRINCIPAL.model_copy(update={
            "subject": "different-operator",
        }),
        approval_kind=RepairApprovalKind.APPLY_PATCH,
        organization_id=TEST_ORG_ID,
        store=repair_store,
    )
    publish = record_human_approval(
        proposal,
        principal=TEST_PRINCIPAL,
        approval_kind=RepairApprovalKind.PUBLISH_GITHUB_PR,
        organization_id=TEST_ORG_ID,
        store=repair_store,
    )
    assert duplicate.approval_id == first.approval_id
    assert publish.approval_id != first.approval_id
    with pytest.raises(RepairApprovalError):
        repair_store.require_approval(
            str(publish.approval_id),
            proposal,
            RepairApprovalKind.APPLY_PATCH,
            organization_id=TEST_ORG_ID,
        )
    with pytest.raises(RepairApprovalError, match="secret-like"):
        record_human_approval(
            proposal,
            principal=TEST_PRINCIPAL.model_copy(update={
                "subject": "ghp_" + ("A" * 30),
            }),
            approval_kind=RepairApprovalKind.APPLY_PATCH,
            organization_id=TEST_ORG_ID,
            store=repair_store,
        )


@pytest.mark.asyncio
async def test_patch_application_requires_approval_and_isolated_workspace(
    repair_store,
    tmp_path,
):
    _, proposal = _plan_and_proposal()
    github = FakeGitHub()
    workspaces = RepairWorkspaceManager(tmp_path / "workspace-root")
    with pytest.raises(RepairApprovalError):
        await apply_approved_repair(
            github,
            proposal,
            "no-approval",
            organization_id=TEST_ORG_ID,
            store=repair_store,
            workspace=workspaces,
        )
    assert repair_store.get_application(
        proposal.patch_digest,
        organization_id=TEST_ORG_ID,
    ) is None

    _register_proposal(repair_store, proposal)
    approval = record_human_approval(
        proposal,
        principal=TEST_PRINCIPAL,
        approval_kind=RepairApprovalKind.APPLY_PATCH,
        organization_id=TEST_ORG_ID,
        store=repair_store,
    )
    applied = await apply_approved_repair(
        github,
        proposal,
        approval.approval_id,
        organization_id=TEST_ORG_ID,
        store=repair_store,
        workspace=workspaces,
    )
    worktree = Path(applied.workspace_path)
    assert applied.status == "applied"
    assert (worktree / "src" / "math.py").read_text(
        encoding="utf-8"
    ) == PROPOSED
    assert (
        worktree.parent / "base" / "src" / "math.py"
    ).read_text(encoding="utf-8") == SOURCE
    assert github.source == SOURCE
    assert github.branch_reads == 1
    assert github.file_reads == 1

    repeated = await apply_approved_repair(
        github,
        proposal,
        approval.approval_id,
        organization_id=TEST_ORG_ID,
        store=repair_store,
        workspace=workspaces,
    )
    assert repeated.workspace_path == applied.workspace_path
    assert github.branch_reads == 1

    cleaned = cleanup_repair_workspace(
        proposal,
        organization_id=TEST_ORG_ID,
        actor_id="operator-42",
        store=repair_store,
        workspace=workspaces,
    )
    assert cleaned.status == "cleaned"
    assert not worktree.parent.exists()
    repeated_cleanup = cleanup_repair_workspace(
        proposal,
        organization_id=TEST_ORG_ID,
        actor_id="operator-42",
        store=repair_store,
        workspace=workspaces,
    )
    assert repeated_cleanup.status == "cleaned"
    assert repair_store.get_application(
        proposal.patch_digest,
        organization_id=TEST_ORG_ID,
    )["status"] == "cleaned"
    assert [entry["event_type"] for entry in repair_store.list_audit(
        proposal.patch_digest,
        organization_id=TEST_ORG_ID,
    )] == [
        "proposal_created",
        "approved_apply_patch",
        "application_started",
        "patch_applied_to_workspace",
        "workspace_cleaned",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("stale_mode", ["commit", "file"])
async def test_stale_commit_or_file_sha_cleans_workspace_and_audits_failure(
    stale_mode,
    repair_store,
    tmp_path,
):
    _, proposal = _plan_and_proposal()
    _register_proposal(repair_store, proposal)
    approval = record_human_approval(
        proposal,
        principal=TEST_PRINCIPAL,
        approval_kind=RepairApprovalKind.APPLY_PATCH,
        organization_id=TEST_ORG_ID,
        store=repair_store,
    )
    github = FakeGitHub(
        branch_sha=("b" * 40 if stale_mode == "commit" else HEAD_SHA),
        file_sha=("f" * 40 if stale_mode == "file" else _git_blob_sha(SOURCE)),
    )
    workspaces = RepairWorkspaceManager(tmp_path / "workspace-root")
    with pytest.raises(RepairOperationError, match="workspace was removed"):
        await apply_approved_repair(
            github,
            proposal,
            approval.approval_id,
            organization_id=TEST_ORG_ID,
            store=repair_store,
            workspace=workspaces,
        )
    assert not workspaces.workspace_path(proposal.patch_digest[:32]).exists()
    assert repair_store.get_application(
        proposal.patch_digest,
        organization_id=TEST_ORG_ID,
    )["status"] == "failed"
    audit = repair_store.list_audit(
        proposal.patch_digest,
        organization_id=TEST_ORG_ID,
    )
    assert audit[-1]["event_type"] == "application_failed"
    assert audit[-1]["details"]["error_category"] == "RepairValidationError"


@pytest.mark.asyncio
async def test_patch_failure_cleans_partially_created_workspace(
    repair_store,
    tmp_path,
    monkeypatch,
):
    _, proposal = _plan_and_proposal()
    _register_proposal(repair_store, proposal)
    approval = record_human_approval(
        proposal,
        principal=TEST_PRINCIPAL,
        approval_kind=RepairApprovalKind.APPLY_PATCH,
        organization_id=TEST_ORG_ID,
        store=repair_store,
    )
    workspace = RepairWorkspaceManager(tmp_path / "workspace-root")
    workspace_id = proposal.patch_digest[:32]
    original_prepare = workspace.prepare

    def partial_failure(patch_proposal, base_files):
        path = workspace.workspace_path(workspace_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.mkdir()
        (path / "partial").write_text("partial", encoding="utf-8")
        raise OSError("private filesystem detail")

    monkeypatch.setattr(workspace, "prepare", partial_failure)
    with pytest.raises(RepairOperationError, match="workspace was removed"):
        await apply_approved_repair(
            FakeGitHub(),
            proposal,
            approval.approval_id,
            organization_id=TEST_ORG_ID,
            store=repair_store,
            workspace=workspace,
        )
    assert not workspace.workspace_path(workspace_id).exists()
    assert repair_store.get_application(
        proposal.patch_digest,
        organization_id=TEST_ORG_ID,
    )["status"] == "failed"
    monkeypatch.setattr(workspace, "prepare", original_prepare)


@pytest.mark.asyncio
async def test_github_file_sha_api_validates_size_and_returns_blob_sha():
    content = b"small file\n"
    blob_sha = _git_blob_sha(content.decode("utf-8"))

    def handle(request):
        payload = {
            "type": "file",
            "sha": blob_sha,
            "size": len(content),
            "encoding": "base64",
            "content": base64.b64encode(content).decode("ascii"),
        }
        return httpx.Response(200, json=payload)

    client = GitHubClient("test-token")
    await client.close()
    client._client = httpx.AsyncClient(
        base_url="https://api.github.com",
        headers={"Authorization": "Bearer test-token"},
        transport=httpx.MockTransport(handle),
    )
    try:
        text, sha = await client.get_file_content_with_sha(
            "example",
            "sample",
            "src/math.py",
            HEAD_SHA,
            max_bytes=100,
        )
        assert text == content.decode("utf-8")
        assert sha == blob_sha
        with pytest.raises(GitHubAPIError, match="size limit"):
            await client.get_file_content_with_sha(
                "example",
                "sample",
                "src/math.py",
                HEAD_SHA,
                max_bytes=2,
            )
    finally:
        await client.close()


def test_workspace_identifier_cannot_escape_configured_root(tmp_path):
    manager = RepairWorkspaceManager(tmp_path / "workspace-root")
    with pytest.raises(ValueError, match="identifier"):
        manager.workspace_path("../../outside")

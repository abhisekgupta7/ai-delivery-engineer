import asyncio
import base64
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import httpx
from alembic import command
from alembic.config import Config
from pydantic import ValidationError
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from app.db.models import PlatformOrganizationRecord
from app.modules.ci.schemas import (
    CIDiagnosisFinding,
    CIDiagnosisReport,
    CIDiagnosisSeverity,
    CIDiagnosisValidationStats,
    CIEventName,
    CIFailureClass,
)
from app.integrations.github.client import GitHubAPIError, GitHubClient
from app.modules.repairs.schemas import (
    PatchContentDraft,
    ProposedFileContent,
    RepairApprovalKind,
    RepairPlan,
    RepairPlanItem,
)
from app.modules.repairs.store import SqlAlchemyRepairStore
from app.modules.repairs.validation import create_patch_proposal
from app.modules.verification.planner import plan_verification_checks
from app.modules.verification.runner import DockerCheckRunner
from app.modules.verification.schemas import (
    CheckCategory,
    CheckComparison,
    CheckExecutionStatus,
    CheckRunResult,
    VerificationCheckSpec,
    VerificationCheckResult,
    VerificationRequest,
    VerificationStatus,
)
from app.modules.verification.service import verify_approved_repair
from app.modules.verification.store import (
    SqlAlchemyVerificationStore,
    VerificationApprovalError,
)
from app.modules.verification.workspace import VerificationWorkspaceManager
from app.modules.verification import context as verification_context
from app.workflows import independent_verification

BACKEND_DIR = Path(__file__).resolve().parents[1]
COMMIT = "a" * 40
TEST_ORG_ID = "00000000-0000-4000-8000-000000000003"
SOURCE = (
    "# original source\n"
    "def add(left, right):\n"
    "    return left + right\n"
)
PATCHED = (
    "# original source\n"
    "def add(left, right):\n"
    "    if left is None or right is None:\n"
    "        raise ValueError('inputs are required')\n"
    "    return left + right\n"
)
PYTEST_CONFIG = b"[pytest]\ntestpaths = tests\npython_files = test_*.py\n"


def _git_blob_sha(content: bytes | str) -> str:
    data = content.encode("utf-8") if isinstance(content, str) else content
    header = b"blob " + str(len(data)).encode("ascii") + b"\0"
    return hashlib.sha1(header + data).hexdigest()


def _make_proposal(
    base: str = SOURCE,
    patched: str = PATCHED,
    *,
    commit: str = COMMIT,
    file_sha: str | None = None,
):
    base_bytes = base.encode("utf-8")
    plan = RepairPlan(
        repository="example/sample",
        target_ref="feature/repair",
        base_commit_sha=commit,
        summary="Validate arithmetic operands before using the helper.",
        changes=[
            RepairPlanItem(
                file_path="src/math.py",
                source_refs=["ci:delivery:finding:0"],
                rationale="The diagnosis calls for rejecting missing operands.",
            )
        ],
    )
    return create_patch_proposal(
        plan=plan,
        draft=PatchContentDraft(
            summary="Reject missing arithmetic operands.",
            files=[
                ProposedFileContent(
                    file_path="src/math.py",
                    content=patched,
                )
            ],
        ),
        base_files={
            "src/math.py": (
                base,
                file_sha or _git_blob_sha(base_bytes),
            ),
        },
        max_file_bytes=128 * 1024,
        max_files=5,
    )


def _ci_report() -> CIDiagnosisReport:
    return CIDiagnosisReport(
        repository="example/sample",
        event_name=CIEventName.WORKFLOW_RUN,
        delivery_id="delivery-ci",
        workflow_name="tests",
        workflow_run_id=99,
        source_commit_sha=COMMIT,
        summary="The test workflow failed for missing input validation.",
        findings=[
            CIDiagnosisFinding(
                title="Missing input validation",
                failure_class=CIFailureClass.TEST,
                severity=CIDiagnosisSeverity.HIGH,
                confidence=0.9,
                job_id="test-job",
                root_cause=(
                    "The helper does not reject missing inputs before "
                    "performing arithmetic."
                ),
                evidence="AssertionError: expected a validation error",
                recommendations=["Reject missing operands."],
            )
        ],
        deterministic_failure_classes=[CIFailureClass.TEST],
        validation=CIDiagnosisValidationStats(
            generated=1,
            accepted=1,
            rejected=0,
        ),
        repository_intelligence_strategy="full",
    )


@pytest.fixture
def verification_stores(tmp_path, monkeypatch):
    database_path = tmp_path / "verification.sqlite"
    database_url = f"sqlite:///{database_path.as_posix()}"
    monkeypatch.setenv("REPOSITORY_INTELLIGENCE_DATABASE_URL", database_url)
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    config.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(config, "head")
    engine = create_engine(database_url)
    sessions = sessionmaker(engine)
    with sessions.begin() as session:
        session.add(PlatformOrganizationRecord(
            organization_id=TEST_ORG_ID,
            slug="verification-test-org",
            max_concurrent_jobs=2,
            daily_job_limit=100,
            created_by_issuer="https://issuer.test",
            created_by_subject="verification-admin",
        ))
    yield (
        SqlAlchemyRepairStore(sessions),
        SqlAlchemyVerificationStore(sessions),
        engine,
    )
    engine.dispose()


class FixtureGitHub:
    def __init__(self, source: str = SOURCE, extra: dict | None = None):
        self.files = {
            "pytest.ini": PYTEST_CONFIG,
            "src/math.py": source.encode("utf-8"),
        }
        self.files.update(extra or {})
        self.blobs = {
            path: (_git_blob_sha(content), content)
            for path, content in self.files.items()
        }

    async def get_repository_blob(
        self,
        owner,
        repo,
        blob_sha,
        *,
        max_bytes,
    ):
        for sha, content in self.blobs.values():
            if sha == blob_sha:
                assert len(content) <= max_bytes
                return content, sha
        raise AssertionError("Unexpected Git blob request.")


def _repository_intelligence(github: FixtureGitHub):
    files = []
    for path, (sha, content) in github.blobs.items():
        files.append({
            "path": path,
            "sha": sha,
            "size": len(content),
            "mode": "100644",
            "is_symlink": False,
        })
    return SimpleNamespace(
        source_commit_sha=COMMIT,
        strategy="cache_hit",
        snapshot={
            "repository": {
                "owner": "example",
                "name": "sample",
            },
            "commit": {"sha": COMMIT},
            "files": files,
            "submodules": [],
        },
    )


class FixtureRunner:
    def __init__(
        self,
        baseline_status=CheckExecutionStatus.PASSED,
        patched_status=CheckExecutionStatus.PASSED,
        *,
        baseline_output="passed",
        patched_output="passed",
        tamper=False,
        cleanup_failed=False,
    ):
        self.baseline_status = baseline_status
        self.patched_status = patched_status
        self.baseline_output = baseline_output
        self.patched_output = patched_output
        self.tamper = tamper
        self.cleanup_failed = cleanup_failed
        self.calls = []

    async def run(self, check, workspace, *, timeout_seconds):
        source = (workspace / "src" / "math.py").read_text(
            encoding="utf-8"
        )
        side = "patched" if source == PATCHED else "baseline"
        self.calls.append((check.check_id, side, timeout_seconds))
        if self.tamper and side == "patched":
            (workspace / "src" / "math.py").write_text(
                "changed by a test runner\n",
                encoding="utf-8",
            )
        status = (
            self.patched_status
            if side == "patched"
            else self.baseline_status
        )
        output = (
            self.patched_output
            if side == "patched"
            else self.baseline_output
        )
        return CheckRunResult(
            status=status,
            exit_code=0 if status == CheckExecutionStatus.PASSED else 1,
            duration_ms=15,
            tool_version="pytest 8.3.5",
            output_sha256=hashlib.sha256(output.encode()).hexdigest(),
            output_excerpt=output,
            cleanup_failed=self.cleanup_failed,
        )


def _request(
    proposal,
    approval,
    *,
    ci_report=None,
    original_failure_check_ids=None,
    verification_id=None,
):
    return VerificationRequest(
        verification_id=verification_id or uuid4(),
        organization_id=TEST_ORG_ID,
        proposal=proposal,
        approval_id=approval.approval_id,
        ci_report=ci_report,
        original_failure_check_ids=original_failure_check_ids or [],
    )


def _authorize_proposal(repair_store, proposal):
    repair_store.record_audit(
        proposal,
        "proposal_created",
        organization_id=TEST_ORG_ID,
        details={"paths": ["src/math.py"]},
    )
    return repair_store.record_approval(
        proposal,
        "human-operator-1",
        RepairApprovalKind.APPLY_PATCH,
        organization_id=TEST_ORG_ID,
        approved_by_issuer="https://issuer.test",
        approved_by_subject="human-operator-1",
    )


def _patch_repo_intelligence(monkeypatch, github):
    monkeypatch.setattr(
        verification_context,
        "build_repository_intelligence",
        lambda **kwargs: asyncio.sleep(
            0,
            result=_repository_intelligence(github),
        ),
    )


@pytest.mark.asyncio
async def test_verification_runs_baseline_and_patched_with_approval(
    verification_stores,
    tmp_path,
    monkeypatch,
):
    repair_store, verification_store, engine = verification_stores
    proposal = _make_proposal()
    approval = _authorize_proposal(repair_store, proposal)
    github = FixtureGitHub()
    _patch_repo_intelligence(monkeypatch, github)
    runner = FixtureRunner()

    report = await verify_approved_repair(
        github,
        _request(proposal, approval),
        store=verification_store,
        runner=runner,
        workspace=VerificationWorkspaceManager(tmp_path / "work"),
    )

    assert report.status == VerificationStatus.VERIFIED
    assert report.base_commit_sha == COMMIT
    assert report.proposal_digest == proposal.patch_digest
    assert report.checks[0].comparison.value == "passed"
    assert {side for _, side, _ in runner.calls} == {"baseline", "patched"}
    assert report.checks[0].baseline.tool_version == "pytest 8.3.5"
    assert report.source_tree_sha256
    assert verification_store.get(
        report.verification_id,
        organization_id=TEST_ORG_ID,
    ) == report
    assert "verification_runs" in inspect(engine).get_table_names()


@pytest.mark.asyncio
async def test_verification_confirms_original_ci_failure_resolution(
    verification_stores,
    tmp_path,
    monkeypatch,
):
    repair_store, verification_store, _ = verification_stores
    proposal = _make_proposal()
    approval = _authorize_proposal(repair_store, proposal)
    github = FixtureGitHub()
    _patch_repo_intelligence(monkeypatch, github)
    runner = FixtureRunner(
        baseline_status=CheckExecutionStatus.FAILED,
        patched_status=CheckExecutionStatus.PASSED,
        baseline_output="assertion expected validation",
        patched_output="all tests passed",
    )

    report = await verify_approved_repair(
        github,
        _request(
            proposal,
            approval,
            ci_report=_ci_report(),
            original_failure_check_ids=["python.pytest"],
        ),
        store=verification_store,
        runner=runner,
        workspace=VerificationWorkspaceManager(tmp_path / "work"),
    )

    assert report.status == VerificationStatus.VERIFIED
    assert report.original_failure_resolution == "resolved"
    assert report.checks[0].comparison.value == "resolved"


@pytest.mark.asyncio
async def test_ci_failure_without_explicit_check_mapping_is_inconclusive(
    verification_stores,
    tmp_path,
    monkeypatch,
):
    repair_store, verification_store, _ = verification_stores
    proposal = _make_proposal()
    approval = _authorize_proposal(repair_store, proposal)
    github = FixtureGitHub()
    _patch_repo_intelligence(monkeypatch, github)
    runner = FixtureRunner(
        baseline_status=CheckExecutionStatus.FAILED,
        patched_status=CheckExecutionStatus.PASSED,
        baseline_output="failing old check",
        patched_output="pass",
    )

    report = await verify_approved_repair(
        github,
        _request(proposal, approval, ci_report=_ci_report()),
        store=verification_store,
        runner=runner,
        workspace=VerificationWorkspaceManager(tmp_path / "work"),
    )

    assert report.status == VerificationStatus.INCONCLUSIVE
    assert report.original_failure_resolution == "unavailable"


def test_original_failure_mapping_must_cover_every_ci_failure_category(
    verification_stores,
):
    repair_store, _, _ = verification_stores
    proposal = _make_proposal()
    approval = _authorize_proposal(repair_store, proposal)
    test_report = _ci_report()
    build_finding = test_report.findings[0].model_copy(update={
        "failure_class": CIFailureClass.BUILD,
    })
    ci_report = test_report.model_copy(update={
        "findings": [test_report.findings[0], build_finding],
        "validation": test_report.validation.model_copy(update={
            "generated": 2,
            "accepted": 2,
        }),
    })
    request = _request(
        proposal,
        approval,
        ci_report=ci_report,
        original_failure_check_ids=["python.pytest"],
    )
    check = VerificationCheckSpec(
        check_id="python.pytest",
        category=CheckCategory.TEST,
        command="python_pytest",
        ecosystem="python",
        image="python@sha256:" + "a" * 64,
        manifest_digest="b" * 64,
    )
    passed = CheckRunResult(
        status=CheckExecutionStatus.PASSED,
        duration_ms=1,
        tool_version="pytest 8.3.5",
        output_sha256="c" * 64,
    )
    failed = passed.model_copy(update={
        "status": CheckExecutionStatus.FAILED,
    })
    result = VerificationCheckResult(
        spec=check,
        baseline=failed,
        patched=passed,
        comparison=CheckComparison.RESOLVED,
    )

    resolution, _ = independent_verification._original_failure_resolution(
        request,
        [result],
    )

    assert resolution == "unavailable"


@pytest.mark.asyncio
async def test_verification_detects_regression_and_unsuccessful_patch(
    verification_stores,
    tmp_path,
    monkeypatch,
):
    repair_store, verification_store, _ = verification_stores
    proposal = _make_proposal()
    approval = _authorize_proposal(repair_store, proposal)
    github = FixtureGitHub()
    _patch_repo_intelligence(monkeypatch, github)
    runner = FixtureRunner(
        baseline_status=CheckExecutionStatus.PASSED,
        patched_status=CheckExecutionStatus.FAILED,
        baseline_output="passed",
        patched_output="new assertion failed",
    )

    report = await verify_approved_repair(
        github,
        _request(proposal, approval),
        store=verification_store,
        runner=runner,
        workspace=VerificationWorkspaceManager(tmp_path / "work"),
    )

    assert report.status == VerificationStatus.REGRESSIONS
    assert report.regressions == ["python.pytest"]


@pytest.mark.asyncio
async def test_verification_reports_preexisting_failure_without_claiming_success(
    verification_stores,
    tmp_path,
    monkeypatch,
):
    repair_store, verification_store, _ = verification_stores
    proposal = _make_proposal()
    approval = _authorize_proposal(repair_store, proposal)
    github = FixtureGitHub()
    _patch_repo_intelligence(monkeypatch, github)
    runner = FixtureRunner(
        baseline_status=CheckExecutionStatus.FAILED,
        patched_status=CheckExecutionStatus.FAILED,
        baseline_output="same preexisting failure",
        patched_output="same preexisting failure",
    )

    report = await verify_approved_repair(
        github,
        _request(proposal, approval),
        store=verification_store,
        runner=runner,
        workspace=VerificationWorkspaceManager(tmp_path / "work"),
    )

    assert report.status == VerificationStatus.PREEXISTING_FAILURES
    assert report.preexisting_failures == ["python.pytest"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("runner_status", "expected_status"),
    [
        (CheckExecutionStatus.TIMED_OUT, VerificationStatus.TIMED_OUT),
        (CheckExecutionStatus.UNAVAILABLE, VerificationStatus.UNAVAILABLE),
        (CheckExecutionStatus.OUTPUT_LIMIT, VerificationStatus.UNAVAILABLE),
    ],
)
async def test_verification_does_not_claim_success_for_unavailable_checks(
    verification_stores,
    tmp_path,
    monkeypatch,
    runner_status,
    expected_status,
):
    repair_store, verification_store, _ = verification_stores
    proposal = _make_proposal()
    approval = _authorize_proposal(repair_store, proposal)
    github = FixtureGitHub()
    _patch_repo_intelligence(monkeypatch, github)
    runner = FixtureRunner(runner_status, runner_status)

    report = await verify_approved_repair(
        github,
        _request(proposal, approval),
        store=verification_store,
        runner=runner,
        workspace=VerificationWorkspaceManager(tmp_path / "work"),
    )

    assert report.status == expected_status
    assert report.status != VerificationStatus.VERIFIED


@pytest.mark.asyncio
async def test_verification_rejects_patch_with_stale_base_commit(
    verification_stores,
    tmp_path,
    monkeypatch,
):
    repair_store, verification_store, _ = verification_stores
    proposal = _make_proposal(commit="b" * 40)
    approval = _authorize_proposal(repair_store, proposal)
    github = FixtureGitHub()
    _patch_repo_intelligence(monkeypatch, github)

    report = await verify_approved_repair(
        github,
        _request(proposal, approval),
        store=verification_store,
        runner=FixtureRunner(),
        workspace=VerificationWorkspaceManager(tmp_path / "work"),
    )

    assert report.status == VerificationStatus.UNAVAILABLE
    assert report.checks == []
    assert report.error_category == "VerificationContextError"


@pytest.mark.asyncio
async def test_verification_persists_redacted_command_output(
    verification_stores,
    tmp_path,
    monkeypatch,
):
    repair_store, verification_store, _ = verification_stores
    proposal = _make_proposal()
    approval = _authorize_proposal(repair_store, proposal)
    github = FixtureGitHub()
    _patch_repo_intelligence(monkeypatch, github)
    secret = "ghp_" + ("B" * 30)

    report = await verify_approved_repair(
        github,
        _request(proposal, approval),
        store=verification_store,
        runner=FixtureRunner(
            baseline_output=f"test output token={secret}",
            patched_output=f"test output token={secret}",
        ),
        workspace=VerificationWorkspaceManager(tmp_path / "work"),
    )

    assert report.status == VerificationStatus.VERIFIED
    assert secret not in repr(report)
    assert "[REDACTED]" in report.checks[0].baseline.output_excerpt


@pytest.mark.asyncio
async def test_github_blob_retrieval_verifies_digest_and_bounds_size():
    content = b"\x00\x01source bytes"
    blob_sha = _git_blob_sha(content)

    def handler(request):
        return httpx.Response(
            200,
            json={
                "sha": blob_sha,
                "size": len(content),
                "encoding": "base64",
                "content": base64.b64encode(content).decode("ascii"),
            },
        )

    client = GitHubClient("test-token")
    await client.close()
    client._client = httpx.AsyncClient(
        base_url="https://api.github.com",
        transport=httpx.MockTransport(handler),
    )
    try:
        result, returned_sha = await client.get_repository_blob(
            "example",
            "sample",
            blob_sha,
            max_bytes=100,
        )
        assert result == content
        assert returned_sha == blob_sha
        with pytest.raises(GitHubAPIError, match="size limit"):
            await client.get_repository_blob(
                "example",
                "sample",
                blob_sha,
                max_bytes=1,
            )
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_blob_fetch_failure_cancels_remaining_context_requests(
    tmp_path,
    monkeypatch,
):
    cancellation_observed = asyncio.Event()
    entries = [
        {
            "path": "src/first.py",
            "sha": "a" * 40,
            "size": 1,
            "mode": "100644",
            "is_symlink": False,
        },
        {
            "path": "src/second.py",
            "sha": "b" * 40,
            "size": 1,
            "mode": "100644",
            "is_symlink": False,
        },
    ]
    intelligence = SimpleNamespace(
        source_commit_sha=COMMIT,
        strategy="full",
        snapshot={
            "commit": {"sha": COMMIT},
            "repository": {"owner": "example", "name": "sample"},
            "files": entries,
        },
    )
    monkeypatch.setattr(
        verification_context,
        "build_repository_intelligence",
        lambda **kwargs: asyncio.sleep(0, result=intelligence),
    )

    class FailingGitHub:
        async def get_repository_blob(
            self,
            owner,
            repo,
            blob_sha,
            *,
            max_bytes,
        ):
            if blob_sha == "a" * 40:
                raise RuntimeError("fixture blob failure")
            try:
                await asyncio.Event().wait()
            finally:
                cancellation_observed.set()

    with pytest.raises(RuntimeError, match="fixture blob failure"):
        await verification_context.materialize_verification_workspace(
            FailingGitHub(),
            _make_proposal(),
            VerificationWorkspaceManager(tmp_path / "work"),
        )

    assert cancellation_observed.is_set()


@pytest.mark.asyncio
async def test_verification_detects_workspace_tampering(
    verification_stores,
    tmp_path,
    monkeypatch,
):
    repair_store, verification_store, _ = verification_stores
    proposal = _make_proposal()
    approval = _authorize_proposal(repair_store, proposal)
    github = FixtureGitHub()
    _patch_repo_intelligence(monkeypatch, github)

    report = await verify_approved_repair(
        github,
        _request(proposal, approval),
        store=verification_store,
        runner=FixtureRunner(tamper=True),
        workspace=VerificationWorkspaceManager(tmp_path / "work"),
    )

    assert report.status == VerificationStatus.WORKSPACE_TAMPERED
    assert report.checks[0].patched.workspace_tampered
    assert (tmp_path / "work").exists()
    assert list((tmp_path / "work").iterdir()) == []


@pytest.mark.asyncio
async def test_container_cleanup_failure_blocks_verified_status(
    verification_stores,
    tmp_path,
    monkeypatch,
):
    repair_store, verification_store, _ = verification_stores
    proposal = _make_proposal()
    approval = _authorize_proposal(repair_store, proposal)
    github = FixtureGitHub()
    _patch_repo_intelligence(monkeypatch, github)

    report = await verify_approved_repair(
        github,
        _request(proposal, approval),
        store=verification_store,
        runner=FixtureRunner(cleanup_failed=True),
        workspace=VerificationWorkspaceManager(tmp_path / "work"),
    )

    assert report.status == VerificationStatus.FAILED


@pytest.mark.asyncio
async def test_verification_is_idempotent_for_repeated_request_id(
    verification_stores,
    tmp_path,
    monkeypatch,
):
    repair_store, verification_store, _ = verification_stores
    proposal = _make_proposal()
    approval = _authorize_proposal(repair_store, proposal)
    github = FixtureGitHub()
    _patch_repo_intelligence(monkeypatch, github)
    runner = FixtureRunner()
    request = _request(
        proposal,
        approval,
        verification_id=uuid4(),
    )
    workspace = VerificationWorkspaceManager(tmp_path / "work")

    first = await verify_approved_repair(
        github,
        request,
        store=verification_store,
        runner=runner,
        workspace=workspace,
    )
    second = await verify_approved_repair(
        github,
        request,
        store=verification_store,
        runner=runner,
        workspace=workspace,
    )

    assert first == second
    assert len(runner.calls) == 2


@pytest.mark.asyncio
async def test_verification_requires_exact_persisted_apply_approval(
    verification_stores,
):
    _, verification_store, _ = verification_stores
    proposal = _make_proposal()
    request = VerificationRequest(
        organization_id=TEST_ORG_ID,
        proposal=proposal,
        approval_id=uuid4(),
    )
    with pytest.raises(VerificationApprovalError):
        await independent_verification.run_independent_verification_graph(
            FixtureGitHub(),
            request,
            verification_store,
        )


def test_verification_planner_uses_project_configuration_and_lock_digest(
    monkeypatch,
):
    monkeypatch.setattr(
        "app.modules.verification.planner.settings",
        SimpleNamespace(
            verification_python_image="python@sha256:" + "a" * 64,
            verification_node_image="node@sha256:" + "b" * 64,
        ),
    )
    files = {
        "pytest.ini": PYTEST_CONFIG,
        "pyproject.toml": (
            b"[build-system]\nrequires=[]\nbuild-backend='setuptools.build_meta'\n"
            b"[tool.ruff]\nline-length=88\n[tool.mypy]\nstrict=true\n"
        ),
        "frontend/package.json": json.dumps({
            "scripts": {
                "test": "test-command",
                "build": "build-command",
                "lint": "lint-command",
            }
        }).encode(),
        "frontend/package-lock.json": b'{"lockfileVersion":3}',
        "frontend/tsconfig.json": b'{"compilerOptions":{}}',
    }

    specs = plan_verification_checks(files)

    assert {
        "python.pytest",
        "python.build",
        "python.ruff",
        "python.mypy",
        "node.frontend.test",
        "node.frontend.build",
        "node.frontend.lint",
        "node.frontend.typescript",
    } == {spec.check_id for spec in specs}
    assert all("@sha256:" in spec.image for spec in specs)
    assert next(
        spec for spec in specs if spec.check_id == "node.frontend.build"
    ).manifest_digest


def test_container_command_builder_is_fixed_and_hardened(tmp_path):
    runner = DockerCheckRunner(docker_executable="docker")
    check = VerificationCheckSpec(
        check_id="python.pytest",
        category="test",
        command="python_pytest",
        ecosystem="python",
        image="python@sha256:" + "a" * 64,
        manifest_digest="c" * 64,
    )
    argv = runner._container_argv(
        check,
        tmp_path,
        "python",
        ("-m", "pytest", "-q"),
        "ade-verify-" + "d" * 24,
    )
    assert "--network=none" in argv
    assert "--read-only" in argv
    assert "--cap-drop=ALL" in argv
    assert "--user=65532:65532" in argv
    assert "sh" not in argv
    with pytest.raises(ValueError, match="allowlisted"):
        runner._container_argv(
            check,
            tmp_path,
            "sh",
            ("-c", "echo unsafe"),
            "ade-verify-" + "d" * 24,
        )
    with pytest.raises(ValidationError, match="pinned"):
        VerificationCheckSpec(
            check_id="python.pytest",
            category="test",
            command="python_pytest",
            ecosystem="python",
            image="python:latest",
            manifest_digest="c" * 64,
        )


def test_docker_runner_uses_direct_argv_and_enforces_output_limit(
    monkeypatch,
    tmp_path,
):
    class Process:
        def __init__(self, stdout, stderr):
            self.stdout = io.BytesIO(stdout)
            self.stderr = io.BytesIO(stderr)
            self.returncode = 0

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

        def terminate(self):
            self.returncode = -15

        def kill(self):
            self.returncode = -9

    calls = []

    def fake_popen(argv, **kwargs):
        calls.append((argv, kwargs))
        return Process(b"v" * 2048, b"")

    monkeypatch.setattr(
        "app.modules.verification.runner.subprocess.Popen",
        fake_popen,
    )
    monkeypatch.setattr(
        "app.modules.verification.runner.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0),
    )
    monkeypatch.setattr(
        "app.modules.verification.runner.settings",
        SimpleNamespace(verification_max_output_bytes=1024),
    )
    runner = DockerCheckRunner(docker_executable="docker")
    process = runner._capture_process(
        ["docker", "run"],
        1,
        "ade-verify-" + "e" * 24,
    )

    assert process.output_limit
    assert calls[0][1]["shell"] is False
    assert calls[0][0] == ["docker", "run"]


def test_docker_runner_stops_timed_out_container(monkeypatch):
    class Process:
        def __init__(self):
            self.stdout = io.BytesIO(b"")
            self.stderr = io.BytesIO(b"")
            self.returncode = None
            self.terminated = False

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            if self.returncode is None:
                raise TimeoutError("process did not stop")
            return self.returncode

        def terminate(self):
            self.terminated = True
            self.returncode = -15

        def kill(self):
            self.returncode = -9

    process = Process()
    cleanup_calls = []
    monkeypatch.setattr(
        "app.modules.verification.runner.subprocess.Popen",
        lambda *args, **kwargs: process,
    )
    monkeypatch.setattr(
        "app.modules.verification.runner.subprocess.run",
        lambda *args, **kwargs: (
            cleanup_calls.append(args[0]),
            SimpleNamespace(returncode=0),
        )[1],
    )
    result = DockerCheckRunner("docker")._capture_process(
        ["docker", "run"],
        0,
        "ade-verify-" + "f" * 24,
    )

    assert result.timed_out
    assert process.terminated
    assert cleanup_calls[0][1] == "kill"


@pytest.mark.asyncio
async def test_missing_docker_runtime_is_reported_as_unavailable(tmp_path):
    check = VerificationCheckSpec(
        check_id="python.pytest",
        category="test",
        command="python_pytest",
        ecosystem="python",
        image="python@sha256:" + "a" * 64,
        manifest_digest="c" * 64,
    )
    result = await DockerCheckRunner(
        docker_executable=str(tmp_path / "docker-not-installed")
    ).run(check, tmp_path, timeout_seconds=1)
    assert result.status == CheckExecutionStatus.UNAVAILABLE


@pytest.mark.asyncio
async def test_secret_paths_and_secret_bearing_files_are_not_materialized(
    verification_stores,
    tmp_path,
    monkeypatch,
):
    repair_store, verification_store, _ = verification_stores
    proposal = _make_proposal()
    approval = _authorize_proposal(repair_store, proposal)
    secret = "ghp_" + ("A" * 30)
    github = FixtureGitHub(extra={
        ".env.production": b"PRIVATE=value\n",
        "src/embedded.py": f"API_KEY='{secret}'\n".encode(),
    })
    _patch_repo_intelligence(monkeypatch, github)
    report = await verify_approved_repair(
        github,
        _request(proposal, approval),
        store=verification_store,
        runner=FixtureRunner(),
        workspace=VerificationWorkspaceManager(tmp_path / "work"),
    )

    assert ".env.production" in report.excluded_paths
    assert "src/embedded.py" in report.excluded_paths
    assert secret not in repr(report)


def test_verification_check_schema_rejects_unpinned_or_unsafe_paths():
    with pytest.raises(ValidationError, match="pinned"):
        VerificationCheckSpec(
            check_id="python.pytest",
            category="test",
            command="python_pytest",
            ecosystem="python",
            image="python:latest",
            manifest_digest="a" * 64,
        )
    with pytest.raises(ValidationError, match="working directory"):
        VerificationCheckSpec(
            check_id="python.pytest",
            category="test",
            command="python_pytest",
            ecosystem="python",
            working_directory="../../host",
            image="python@sha256:" + "a" * 64,
            manifest_digest="a" * 64,
        )


def test_comparison_requires_matching_tool_and_project_configuration():
    spec = VerificationCheckSpec(
        check_id="python.pytest",
        category="test",
        command="python_pytest",
        ecosystem="python",
        image="python@sha256:" + "a" * 64,
        manifest_digest="b" * 64,
        patched_manifest_digest="b" * 64,
    )
    failed = CheckRunResult(
        status=CheckExecutionStatus.FAILED,
        duration_ms=1,
        tool_version="pytest 8.3.5",
        output_sha256="c" * 64,
        failure_fingerprint="d" * 64,
    )
    same_failure = failed.model_copy()
    assert independent_verification._compare_results(
        spec,
        failed,
        same_failure,
    ) == CheckComparison.PREEXISTING

    changed_version = same_failure.model_copy(update={
        "tool_version": "pytest 9.0.0",
    })
    assert independent_verification._compare_results(
        spec,
        failed,
        changed_version,
    ) == CheckComparison.INCONCLUSIVE

    changed_config = spec.model_copy(update={
        "patched_manifest_digest": "e" * 64,
    })
    assert independent_verification._compare_results(
        changed_config,
        failed,
        same_failure,
    ) == CheckComparison.INCONCLUSIVE

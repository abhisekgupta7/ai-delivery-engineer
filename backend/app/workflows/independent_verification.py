import asyncio
import logging
import shutil
import uuid
from pathlib import Path
from typing import Any

from langsmith import traceable, tracing_context
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import settings, validate_verification_settings
from app.core.observability import configure_langsmith
from app.integrations.github.client import GitHubClient
from app.modules.ci.schemas import CIFailureClass
from app.modules.repairs.schemas import RepairApprovalKind
from app.modules.repairs.validation import verify_patch_proposal
from app.modules.verification.context import (
    VerificationContextError,
    materialize_verification_workspace,
)
from app.modules.verification.planner import (
    merge_verification_plans,
    plan_verification_checks,
)
from app.modules.verification.runner import DockerCheckRunner
from app.modules.verification.schemas import (
    CheckCategory,
    CheckComparison,
    CheckExecutionStatus,
    CheckRunResult,
    VerificationCheckResult,
    VerificationCheckSpec,
    VerificationReport,
    VerificationRequest,
    VerificationStatus,
)
from app.modules.verification.store import (
    SqlAlchemyVerificationStore,
)
from app.modules.verification.workspace import (
    VerificationWorkspaceError,
    VerificationWorkspaceManager,
)
logger = logging.getLogger(__name__)
_LANGSMITH_CONFIG = configure_langsmith()
_CI_CATEGORY_MAP = {
    CIFailureClass.BUILD: CheckCategory.BUILD,
    CIFailureClass.TEST: CheckCategory.TEST,
    CIFailureClass.LINT: CheckCategory.LINT,
    CIFailureClass.TYPE_CHECK: CheckCategory.TYPE_CHECK,
}


class IndependentVerificationState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_id: str
    request: VerificationRequest
    status: VerificationStatus = VerificationStatus.PENDING
    checks: list[VerificationCheckSpec] = Field(default_factory=list)
    check_results: list[VerificationCheckResult] = Field(default_factory=list)
    workspace_id: str | None = None
    base_path: str | None = None
    patched_path: str | None = None
    base_hashes: dict[str, str] = Field(default_factory=dict)
    patched_hashes: dict[str, str] = Field(default_factory=dict)
    excluded_paths: list[str] = Field(default_factory=list)
    source_tree_sha256: str | None = None
    intelligence_strategy: str | None = None
    error_category: str | None = None
    workspace_cleanup_failed: bool = False
    report: VerificationReport | None = None


def _trace_verification_inputs(inputs: dict[str, Any]) -> dict[str, Any]:
    state = inputs.get("state")
    if not isinstance(state, IndependentVerificationState):
        return {"verification": "unavailable"}
    return {
        "verification_id": str(state.request.verification_id),
        "repository": state.request.proposal.repository,
        "proposal_digest": state.request.proposal.patch_digest,
        "base_commit_sha": state.request.proposal.base_commit_sha,
        "check_count": len(state.checks),
    }


def _trace_verification_outputs(
    state: IndependentVerificationState,
) -> dict[str, Any]:
    return {
        "verification_id": str(state.request.verification_id),
        "status": state.report.status.value if state.report else "failed",
        "check_count": len(state.report.checks) if state.report else 0,
    }


def _read_workspace_files(root: Path) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise VerificationWorkspaceError(
                "Workspace contains an unexpected symbolic link."
            )
        if path.is_file():
            relative = path.relative_to(root).as_posix()
            files[relative] = path.read_bytes()
    return files


def _compare_results(
    spec: VerificationCheckSpec,
    baseline: CheckRunResult,
    patched: CheckRunResult,
) -> CheckComparison:
    if (
        spec.manifest_digest != spec.patched_manifest_digest
        or baseline.tool_version != patched.tool_version
    ):
        return CheckComparison.INCONCLUSIVE
    if (
        baseline.workspace_tampered
        or patched.workspace_tampered
    ):
        return CheckComparison.INCONCLUSIVE
    if (
        baseline.status == CheckExecutionStatus.UNAVAILABLE
        or patched.status == CheckExecutionStatus.UNAVAILABLE
    ):
        return CheckComparison.UNAVAILABLE
    if (
        baseline.status != CheckExecutionStatus.PASSED
        and baseline.status != CheckExecutionStatus.FAILED
    ) or (
        patched.status != CheckExecutionStatus.PASSED
        and patched.status != CheckExecutionStatus.FAILED
    ):
        return CheckComparison.INCONCLUSIVE
    if baseline.status == CheckExecutionStatus.PASSED:
        if patched.status == CheckExecutionStatus.PASSED:
            return CheckComparison.PASSED
        return CheckComparison.REGRESSION
    if patched.status == CheckExecutionStatus.PASSED:
        return CheckComparison.RESOLVED
    baseline_failure = (
        baseline.failure_fingerprint or baseline.output_sha256
    )
    patched_failure = (
        patched.failure_fingerprint or patched.output_sha256
    )
    if baseline_failure == patched_failure:
        return CheckComparison.PREEXISTING
    return CheckComparison.REGRESSION


def _original_failure_resolution(
    request: VerificationRequest,
    checks: list[VerificationCheckResult],
) -> tuple[str, list[str]]:
    report = request.ci_report
    if report is None:
        return "not_applicable", []

    categories = sorted({
        finding.failure_class.value
        for finding in report.findings
    })
    if not categories or not request.original_failure_check_ids:
        return "unavailable", categories
    failure_classes = {
        finding.failure_class for finding in report.findings
    }
    mapped_categories = {
        _CI_CATEGORY_MAP.get(failure_class)
        for failure_class in failure_classes
    }
    if None in mapped_categories:
        return "unavailable", categories
    by_id = {item.spec.check_id: item for item in checks}
    covered_categories = set()
    for check_id in request.original_failure_check_ids:
        result = by_id.get(check_id)
        if result is None or result.spec.category not in mapped_categories:
            return "unavailable", categories
        covered_categories.add(result.spec.category)
        if result.comparison in {
            CheckComparison.UNAVAILABLE,
            CheckComparison.INCONCLUSIVE,
        }:
            return "unavailable", categories
        if result.baseline.status != CheckExecutionStatus.FAILED:
            return "not_reproduced", categories
        if (
            result.comparison != CheckComparison.RESOLVED
            or result.patched.status != CheckExecutionStatus.PASSED
        ):
            return "unresolved", categories
    if covered_categories != mapped_categories:
        return "unavailable", categories
    return "resolved", categories


def _make_report(
    state: IndependentVerificationState,
) -> VerificationReport:
    checks = state.check_results
    regressions = [
        item.spec.check_id
        for item in checks
        if item.comparison == CheckComparison.REGRESSION
    ]
    preexisting = [
        item.spec.check_id
        for item in checks
        if item.comparison == CheckComparison.PREEXISTING
    ]
    unavailable = [
        item.spec.check_id
        for item in checks
        if item.comparison in {
            CheckComparison.UNAVAILABLE,
            CheckComparison.INCONCLUSIVE,
        }
    ]
    original_resolution, categories = _original_failure_resolution(
        state.request,
        checks,
    )
    if state.status == VerificationStatus.TIMED_OUT:
        status = VerificationStatus.TIMED_OUT
    elif state.status == VerificationStatus.UNAVAILABLE:
        status = VerificationStatus.UNAVAILABLE
    elif state.status == VerificationStatus.FAILED or state.error_category:
        status = VerificationStatus.FAILED
    elif state.workspace_cleanup_failed:
        status = VerificationStatus.FAILED
    elif any(
        result.baseline.workspace_tampered or result.patched.workspace_tampered
        for result in checks
    ):
        status = VerificationStatus.WORKSPACE_TAMPERED
    elif any(
        CheckExecutionStatus.TIMED_OUT in {
            result.baseline.status,
            result.patched.status,
        }
        for result in checks
    ):
        status = VerificationStatus.TIMED_OUT
    elif not checks or unavailable or any(
        result.baseline.status == CheckExecutionStatus.UNAVAILABLE
        or result.patched.status == CheckExecutionStatus.UNAVAILABLE
        or result.baseline.status == CheckExecutionStatus.OUTPUT_LIMIT
        or result.patched.status == CheckExecutionStatus.OUTPUT_LIMIT
        for result in checks
    ):
        status = VerificationStatus.UNAVAILABLE
    elif regressions:
        status = VerificationStatus.REGRESSIONS
    elif any(
        result.patched.status == CheckExecutionStatus.FAILED
        for result in checks
    ):
        status = (
            VerificationStatus.PREEXISTING_FAILURES
            if preexisting
            and all(
                result.comparison == CheckComparison.PREEXISTING
                for result in checks
                if result.patched.status == CheckExecutionStatus.FAILED
            )
            else VerificationStatus.PATCH_FAILED
        )
    elif original_resolution not in {"not_applicable", "resolved"}:
        status = VerificationStatus.INCONCLUSIVE
    else:
        status = VerificationStatus.VERIFIED

    return VerificationReport(
        verification_id=state.request.verification_id,
        approval_id=state.request.approval_id,
        proposal_digest=state.request.proposal.patch_digest,
        repository=state.request.proposal.repository,
        base_commit_sha=state.request.proposal.base_commit_sha,
        status=status,
        checks=checks,
        original_failure_resolution=original_resolution,
        original_failure_categories=categories,
        original_failure_check_ids=(
            state.request.original_failure_check_ids
        ),
        regressions=regressions,
        preexisting_failures=preexisting,
        unavailable_checks=unavailable,
        excluded_paths=state.excluded_paths,
        repository_intelligence_strategy=state.intelligence_strategy,
        source_tree_sha256=state.source_tree_sha256,
        error_category=state.error_category,
    )


def build_independent_verification_graph(
    github: GitHubClient,
    store: SqlAlchemyVerificationStore,
    runner: DockerCheckRunner | None = None,
    workspace_manager: VerificationWorkspaceManager | None = None,
):
    executor = runner or DockerCheckRunner()
    manager = workspace_manager or VerificationWorkspaceManager()

    async def load_context(state: IndependentVerificationState):
        request = state.request
        proposal = request.proposal
        context: dict[str, Any] | None = None
        try:
            if request.organization_id is None:
                raise ValueError(
                    "Verification requires an authenticated organization."
                )
            verify_patch_proposal(proposal)
            store.require_approval(
                str(request.approval_id),
                proposal,
                RepairApprovalKind.APPLY_PATCH,
                organization_id=request.organization_id,
            )
            context = await asyncio.wait_for(
                materialize_verification_workspace(
                    github,
                    proposal,
                    manager,
                ),
                timeout=settings.verification_operation_timeout_seconds,
            )
            base_files = _read_workspace_files(Path(context["base_path"]))
            patched_files = _read_workspace_files(
                Path(context["patched_path"])
            )
            checks = merge_verification_plans(
                plan_verification_checks(base_files),
                plan_verification_checks(patched_files),
            )
            if len(checks) > 30:
                raise VerificationContextError(
                    "Project defines too many verification checks."
                )
            return {
                **context,
                "checks": checks,
                "status": VerificationStatus.RUNNING,
            }
        except TimeoutError:
            return {
                "status": VerificationStatus.TIMED_OUT,
                "error_category": "context_timeout",
            }
        except Exception as exc:
            cleanup_failed = False
            if context is not None:
                try:
                    manager.cleanup(context["workspace_id"])
                except OSError:
                    cleanup_failed = True
            logger.warning(
                "Verification context preparation failed",
                extra={
                    "verification_id": str(request.verification_id),
                    "proposal_digest": proposal.patch_digest,
                    "error_category": exc.__class__.__name__,
                },
            )
            return {
                "status": (
                    VerificationStatus.FAILED
                    if "Approval" in exc.__class__.__name__
                    or isinstance(exc, (ValueError, AssertionError))
                    else VerificationStatus.UNAVAILABLE
                ),
                "error_category": exc.__class__.__name__,
                "workspace_cleanup_failed": cleanup_failed,
            }

    async def run_checks(state: IndependentVerificationState):
        if state.status != VerificationStatus.RUNNING:
            return {}
        results: list[VerificationCheckResult] = []
        cleanup_failed = state.workspace_cleanup_failed
        deadline = (
            asyncio.get_running_loop().time()
            + settings.verification_operation_timeout_seconds
        )
        templates = {
            "baseline": (Path(state.base_path), state.base_hashes),
            "patched": (Path(state.patched_path), state.patched_hashes),
        }
        for spec in state.checks:
            side_results: dict[str, CheckRunResult] = {}
            for side in ("baseline", "patched"):
                enabled = (
                    spec.baseline_enabled
                    if side == "baseline"
                    else spec.patched_enabled
                )
                if not enabled:
                    side_results[side] = CheckRunResult(
                        status=CheckExecutionStatus.UNAVAILABLE,
                        duration_ms=0,
                        output_excerpt=(
                            "Check is not defined by this side's project config."
                        ),
                    )
                    continue
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 1:
                    side_results[side] = CheckRunResult(
                        status=CheckExecutionStatus.TIMED_OUT,
                        duration_ms=0,
                        output_excerpt="Verification operation timed out.",
                    )
                    continue
                template, expected_hashes = templates[side]
                scratch: Path | None = None
                try:
                    scratch = manager.create_check_workspace(
                        state.workspace_id,
                        template,
                    )
                    outcome = await executor.run(
                        spec,
                        scratch,
                        timeout_seconds=(
                            min(
                                settings.verification_check_timeout_seconds,
                                max(1, int(remaining)),
                            )
                        ),
                    )
                    cleanup_failed = cleanup_failed or outcome.cleanup_failed
                    changed = manager.check_integrity(
                        scratch,
                        expected_hashes,
                    )
                    if changed:
                        outcome = outcome.model_copy(update={
                            "workspace_tampered": True,
                            "output_excerpt": (
                                outcome.output_excerpt
                                + "\nTracked source changed during check: "
                                + ", ".join(changed[:20])
                            )[:8000],
                        })
                    side_results[side] = outcome
                except Exception as exc:
                    logger.warning(
                        "Verification check execution failed",
                        extra={
                            "verification_id": str(
                                state.request.verification_id
                            ),
                            "check_id": spec.check_id,
                            "side": side,
                            "error_category": exc.__class__.__name__,
                        },
                    )
                    side_results[side] = CheckRunResult(
                        status=CheckExecutionStatus.UNAVAILABLE,
                        duration_ms=0,
                        output_excerpt="Isolated check execution failed.",
                    )
                finally:
                    if scratch is not None:
                        try:
                            shutil.rmtree(scratch)
                        except OSError as exc:
                            cleanup_failed = True
                            logger.error(
                                "Verification scratch cleanup failed",
                                extra={
                                    "verification_id": str(
                                        state.request.verification_id
                                    ),
                                    "check_id": spec.check_id,
                                    "side": side,
                                    "error_category": (
                                        exc.__class__.__name__
                                    ),
                                },
                            )

            baseline = side_results["baseline"]
            patched = side_results["patched"]
            results.append(VerificationCheckResult(
                spec=spec,
                baseline=baseline,
                patched=patched,
                comparison=_compare_results(spec, baseline, patched),
            ))
        return {
            "check_results": results,
            "status": VerificationStatus.RUNNING,
            "workspace_cleanup_failed": cleanup_failed,
        }

    async def persist_report(state: IndependentVerificationState):
        cleanup_failed = state.workspace_cleanup_failed
        if state.workspace_id is not None:
            try:
                manager.cleanup(state.workspace_id)
            except OSError as exc:
                cleanup_failed = True
                logger.error(
                    "Verification workspace cleanup failed",
                    extra={
                        "verification_id": str(
                            state.request.verification_id
                        ),
                        "error_category": exc.__class__.__name__,
                    },
                )
        report = _make_report(state.model_copy(update={
            "workspace_cleanup_failed": cleanup_failed,
        }))
        if state.request.organization_id is None:
            raise ValueError(
                "Verification requires an authenticated organization."
            )
        saved = store.complete(
            report,
            organization_id=state.request.organization_id,
        )
        logger.info(
            "Independent verification completed",
            extra={
                "verification_id": str(saved.verification_id),
                "proposal_digest": saved.proposal_digest,
                "status": saved.status.value,
                "check_count": len(saved.checks),
            },
        )
        return {
            "report": saved,
            "status": saved.status,
            "workspace_cleanup_failed": cleanup_failed,
        }

    def route(state: IndependentVerificationState) -> str:
        return "run_checks" if state.status == VerificationStatus.RUNNING else "persist"

    graph = StateGraph(IndependentVerificationState)
    graph.add_node("load_context", load_context)
    graph.add_node("run_checks", run_checks)
    graph.add_node("persist", persist_report)
    graph.set_entry_point("load_context")
    graph.add_conditional_edges(
        "load_context",
        route,
        {"run_checks": "run_checks", "persist": "persist"},
    )
    graph.add_edge("run_checks", "persist")
    graph.add_edge("persist", END)
    return graph.compile(checkpointer=MemorySaver())


@traceable(
    name="independent_repair_verification",
    run_type="chain",
    project_name=_LANGSMITH_CONFIG.get("project"),
    enabled=bool(_LANGSMITH_CONFIG),
    process_inputs=_trace_verification_inputs,
    process_outputs=_trace_verification_outputs,
)
async def run_independent_verification_graph(
    github: GitHubClient,
    request: VerificationRequest,
    store: SqlAlchemyVerificationStore,
    *,
    runner: DockerCheckRunner | None = None,
    workspace_manager: VerificationWorkspaceManager | None = None,
) -> IndependentVerificationState:
    validate_verification_settings()
    verify_patch_proposal(request.proposal)
    if request.organization_id is None:
        raise ValueError(
            "Verification requires an authenticated organization."
        )
    store.require_approval(
        str(request.approval_id),
        request.proposal,
        RepairApprovalKind.APPLY_PATCH,
        organization_id=request.organization_id,
    )
    cached = store.begin(request)
    if cached is not None:
        return IndependentVerificationState(
            workflow_id=str(uuid.uuid4()),
            request=request,
            status=cached.status,
            report=cached,
        )
    graph = build_independent_verification_graph(
        github,
        store,
        runner,
        workspace_manager,
    )
    initial = IndependentVerificationState(
        workflow_id=str(uuid.uuid4()),
        request=request,
    )
    with tracing_context(enabled=False):
        result = await graph.ainvoke(
            initial,
            config={
                "configurable": {
                    "thread_id": str(request.verification_id),
                },
            },
        )
    if isinstance(result, IndependentVerificationState):
        return result
    return IndependentVerificationState.model_validate(result)

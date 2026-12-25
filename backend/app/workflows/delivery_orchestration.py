import asyncio
import time
from datetime import datetime, timezone
from typing import Any, Protocol

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph
from langsmith import traceable, tracing_context
from pydantic import BaseModel, ConfigDict, Field

from app.agents.code_quality.service import analyze_pull_request_quality
from app.agents.review.service import review_pull_request
from app.core.config import settings
from app.core.observability import configure_langsmith
from app.integrations.github.client import GitHubClient
from app.modules.ci.redaction import redact_secrets
from app.modules.ci.schemas import CIDiagnosisReport
from app.modules.code_quality.schemas import CodeQualityReport
from app.modules.delivery.schemas import (
    ApprovalTransition,
    DeliveryReport,
    DeliveryRequest,
    DeliveryStatus,
    SpecialistOutcome,
    SpecialistStatus,
)
from app.modules.repairs.schemas import (
    RepairApplicationResult,
    PatchProposal,
    RepairPlan,
    RepairWorkflowInput,
)
from app.modules.repairs.service import (
    apply_approved_repair,
    create_repair_proposal,
)
from app.modules.repairs.store import SqlAlchemyRepairStore
from app.modules.repairs.validation import verify_patch_proposal
from app.modules.reviews.schemas import ReviewReport
from app.modules.verification.schemas import (
    VerificationReport,
    VerificationRequest,
)
from app.modules.verification.service import verify_approved_repair
from app.modules.verification.store import SqlAlchemyVerificationStore

_LANGSMITH_CONFIG = configure_langsmith()
_SPECIALIST_TIMEOUT = settings.delivery_specialist_timeout_seconds


class DeliverySpecialists(Protocol):
    async def review(
        self,
        github: GitHubClient,
        request: DeliveryRequest,
    ) -> ReviewReport: ...

    async def code_quality(
        self,
        github: GitHubClient,
        request: DeliveryRequest,
    ) -> CodeQualityReport: ...

    async def ci_diagnosis(
        self,
        github: GitHubClient,
        request: DeliveryRequest,
    ) -> CIDiagnosisReport: ...

    async def repair(
        self,
        github: GitHubClient,
        request: RepairWorkflowInput,
        store: SqlAlchemyRepairStore | None,
    ) -> tuple[RepairPlan, PatchProposal]: ...

    async def apply_patch(
        self,
        github: GitHubClient,
        proposal: PatchProposal,
        approval_id: str,
        store: SqlAlchemyRepairStore | None,
        organization_id: str,
    ) -> RepairApplicationResult: ...

    async def verify(
        self,
        github: GitHubClient,
        request: VerificationRequest,
        store: SqlAlchemyVerificationStore | None,
    ) -> VerificationReport: ...


class DefaultDeliverySpecialists:
    async def review(
        self,
        github: GitHubClient,
        request: DeliveryRequest,
    ) -> ReviewReport:
        report, _ = await review_pull_request(
            github,
            request.owner,
            request.repo,
            request.pull_number or 0,
        )
        return report

    async def code_quality(
        self,
        github: GitHubClient,
        request: DeliveryRequest,
    ) -> CodeQualityReport:
        report, _ = await analyze_pull_request_quality(
            github,
            request.owner,
            request.repo,
            request.pull_number or 0,
        )
        return report

    async def ci_diagnosis(
        self,
        github: GitHubClient,
        request: DeliveryRequest,
    ) -> CIDiagnosisReport:
        from app.agents.ci_diagnosis.service import diagnose_ci_event

        if request.ci_event is None:
            raise ValueError("CI diagnosis event is unavailable.")
        return await diagnose_ci_event(github, request.ci_event)

    async def repair(
        self,
        github: GitHubClient,
        request: RepairWorkflowInput,
        store: SqlAlchemyRepairStore | None,
    ) -> tuple[RepairPlan, PatchProposal]:
        bundle = await create_repair_proposal(
            github,
            request,
            store=store,
        )
        return bundle.plan, bundle.proposal

    async def apply_patch(
        self,
        github: GitHubClient,
        proposal: PatchProposal,
        approval_id: str,
        store: SqlAlchemyRepairStore | None,
        organization_id: str,
    ) -> RepairApplicationResult:
        return await apply_approved_repair(
            github,
            proposal,
            approval_id,
            organization_id=organization_id,
            store=store,
        )

    async def verify(
        self,
        github: GitHubClient,
        request: VerificationRequest,
        store: SqlAlchemyVerificationStore | None,
    ) -> VerificationReport:
        return await verify_approved_repair(
            github,
            request,
            store=store,
        )


class DeliveryOrchestrationState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request: DeliveryRequest
    status: DeliveryStatus = DeliveryStatus.PENDING
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    completed_at: datetime | None = None
    outcomes: dict[str, SpecialistOutcome] = Field(default_factory=dict)
    review_report: ReviewReport | None = None
    code_quality_report: CodeQualityReport | None = None
    ci_report: CIDiagnosisReport | None = None
    repair_plan: RepairPlan | None = None
    patch_proposal: PatchProposal | None = None
    verification_report: VerificationReport | None = None
    required_approvals: list[str] = Field(default_factory=list)
    approval_transition: ApprovalTransition = ApprovalTransition.NOT_REQUESTED
    report: DeliveryReport | None = None


def _trace_inputs(inputs: dict[str, Any]) -> dict[str, Any]:
    request = inputs.get("request")
    if not isinstance(request, DeliveryRequest):
        return {"delivery": "unavailable"}
    return {
        "delivery_id": str(request.delivery_id),
        "repository": request.repository,
        "source_commit_sha": request.source_commit_sha,
        "requested_specialists": [
            name
            for name, enabled in (
                ("pr_review", request.run_review),
                ("code_quality", request.run_code_quality),
                ("ci_diagnosis", request.ci_event is not None),
                ("repair_planning", request.run_repair),
                ("patch_application", request.apply_approved_patch),
                ("verification", request.verification_request is not None),
            )
            if enabled
        ],
    }


def _trace_outputs(state: DeliveryOrchestrationState) -> dict[str, Any]:
    if not isinstance(state, DeliveryOrchestrationState):
        return {"status": "failed"}
    return {
        "delivery_id": str(state.request.delivery_id),
        "status": state.report.status.value if state.report else "failed",
        "specialist_outcomes": {
            key: {
                "status": value.status.value,
                "duration_ms": value.duration_ms,
                "error_category": value.error_category,
            }
            for key, value in state.outcomes.items()
        },
        "approval_transition": state.approval_transition.value,
    }


def _safe_failure(exc: Exception) -> tuple[str, str]:
    return (
        exc.__class__.__name__[:120],
        redact_secrets(str(exc))[:2000] or exc.__class__.__name__,
    )


def _record_skip(
    outcomes: dict[str, SpecialistOutcome],
    name: str,
    message: str = "Not requested.",
) -> dict[str, SpecialistOutcome]:
    outcomes[name] = SpecialistOutcome(
        status=SpecialistStatus.SKIPPED,
        attempts=0,
        message=message,
    )
    return outcomes


async def _run_timed(operation, *, timeout: float = _SPECIALIST_TIMEOUT):
    started = time.monotonic()
    result = await asyncio.wait_for(operation(), timeout=timeout)
    return result, int((time.monotonic() - started) * 1000)


def build_delivery_orchestration_graph(
    github: GitHubClient,
    *,
    specialists: DeliverySpecialists | None = None,
    repair_store: SqlAlchemyRepairStore | None = None,
    verification_store: SqlAlchemyVerificationStore | None = None,
    checkpointer: Any | None = None,
    interrupt_before: list[str] | None = None,
):
    services = specialists or DefaultDeliverySpecialists()

    async def review(state: DeliveryOrchestrationState):
        outcomes = dict(state.outcomes)
        if not state.request.run_review:
            return {"outcomes": _record_skip(outcomes, "pr_review")}
        try:
            report, duration = await _run_timed(
                lambda: services.review(github, state.request)
            )
            if (
                report.repository.casefold()
                != state.request.repository.casefold()
                or report.pull_request_number != state.request.pull_number
                or report.head_sha.lower()
                != state.request.source_commit_sha
            ):
                raise ValueError(
                    "PR review identity or source commit does not match delivery."
                )
            outcomes["pr_review"] = SpecialistOutcome(
                status=SpecialistStatus.SUCCEEDED,
                duration_ms=duration,
                source_commit_sha=report.head_sha.lower(),
            )
            return {"outcomes": outcomes, "review_report": report}
        except asyncio.TimeoutError as exc:
            _, message = _safe_failure(exc)
            outcomes["pr_review"] = SpecialistOutcome(
                status=SpecialistStatus.TIMED_OUT,
                error_category="timeout",
                message=message,
            )
        except Exception as exc:
            category, message = _safe_failure(exc)
            outcomes["pr_review"] = SpecialistOutcome(
                status=SpecialistStatus.FAILED,
                error_category=category,
                message=message,
            )
        return {"outcomes": outcomes}

    async def code_quality(state: DeliveryOrchestrationState):
        outcomes = dict(state.outcomes)
        if not state.request.run_code_quality:
            return {"outcomes": _record_skip(outcomes, "code_quality")}
        try:
            report, duration = await _run_timed(
                lambda: services.code_quality(github, state.request)
            )
            if (
                report.repository.casefold()
                != state.request.repository.casefold()
                or report.pull_request_number != state.request.pull_number
                or report.head_sha.lower()
                != state.request.source_commit_sha
            ):
                raise ValueError(
                    "Code-quality identity or source commit does not match delivery."
                )
            outcomes["code_quality"] = SpecialistOutcome(
                status=SpecialistStatus.SUCCEEDED,
                duration_ms=duration,
                source_commit_sha=report.head_sha.lower(),
            )
            return {
                "outcomes": outcomes,
                "code_quality_report": report,
            }
        except asyncio.TimeoutError as exc:
            _, message = _safe_failure(exc)
            outcomes["code_quality"] = SpecialistOutcome(
                status=SpecialistStatus.TIMED_OUT,
                error_category="timeout",
                message=message,
            )
        except Exception as exc:
            category, message = _safe_failure(exc)
            outcomes["code_quality"] = SpecialistOutcome(
                status=SpecialistStatus.FAILED,
                error_category=category,
                message=message,
            )
        return {"outcomes": outcomes}

    async def ci_diagnosis(state: DeliveryOrchestrationState):
        outcomes = dict(state.outcomes)
        if state.request.ci_event is None:
            return {"outcomes": _record_skip(outcomes, "ci_diagnosis")}
        try:
            report, duration = await _run_timed(
                lambda: services.ci_diagnosis(github, state.request)
            )
            if (
                report.repository.casefold()
                != state.request.repository.casefold()
                or report.source_commit_sha.lower()
                != state.request.source_commit_sha
                or report.delivery_id
                != state.request.ci_event.delivery_id
            ):
                raise ValueError(
                    "CI diagnosis identity or source commit does not match delivery."
                )
            outcomes["ci_diagnosis"] = SpecialistOutcome(
                status=SpecialistStatus.SUCCEEDED,
                duration_ms=duration,
                source_commit_sha=report.source_commit_sha.lower(),
            )
            return {"outcomes": outcomes, "ci_report": report}
        except asyncio.TimeoutError as exc:
            _, message = _safe_failure(exc)
            outcomes["ci_diagnosis"] = SpecialistOutcome(
                status=SpecialistStatus.TIMED_OUT,
                error_category="timeout",
                message=message,
            )
        except Exception as exc:
            category, message = _safe_failure(exc)
            outcomes["ci_diagnosis"] = SpecialistOutcome(
                status=SpecialistStatus.FAILED,
                error_category=category,
                message=message,
            )
        return {"outcomes": outcomes}

    async def repair(state: DeliveryOrchestrationState):
        outcomes = dict(state.outcomes)
        if not state.request.run_repair:
            return {"outcomes": _record_skip(outcomes, "repair_planning")}
        review_report = state.review_report
        if (
            review_report is None
            or not review_report.findings
            or outcomes.get("pr_review", SpecialistOutcome(
                status=SpecialistStatus.SKIPPED
            )).status != SpecialistStatus.SUCCEEDED
        ):
            review_report = None
        ci_report = state.ci_report
        if (
            ci_report is None
            or not ci_report.findings
            or outcomes.get("ci_diagnosis", SpecialistOutcome(
                status=SpecialistStatus.SKIPPED
            )).status != SpecialistStatus.SUCCEEDED
        ):
            ci_report = None
        if review_report is None and ci_report is None:
            outcomes["repair_planning"] = SpecialistOutcome(
                status=SpecialistStatus.SKIPPED,
                attempts=0,
                message=(
                    "No successful, validated PR or CI findings are available."
                ),
            )
            return {"outcomes": outcomes}
        try:
            repair_input = RepairWorkflowInput(
                organization_id=state.request.organization_id,
                owner=state.request.owner,
                repo=state.request.repo,
                target_ref=state.request.target_ref,
                review_report=review_report,
                ci_report=ci_report,
            )
            (plan, proposal), duration = await _run_timed(
                lambda: services.repair(
                    github,
                    repair_input,
                    repair_store,
                )
            )
            verify_patch_proposal(proposal)
            if (
                proposal.repository.casefold()
                != state.request.repository.casefold()
                or proposal.base_commit_sha
                != state.request.source_commit_sha
                or proposal.target_ref != state.request.target_ref
                or plan.repository.casefold()
                != state.request.repository.casefold()
                or plan.base_commit_sha != state.request.source_commit_sha
                or plan.target_ref != state.request.target_ref
            ):
                raise ValueError(
                    "Repair proposal identity or commit does not match delivery."
                )
            outcomes["repair_planning"] = SpecialistOutcome(
                status=SpecialistStatus.AWAITING_APPROVAL,
                duration_ms=duration,
                source_commit_sha=proposal.base_commit_sha,
            )
            return {
                "outcomes": outcomes,
                "repair_plan": plan,
                "patch_proposal": proposal,
                "required_approvals": ["apply_patch"],
                "approval_transition": ApprovalTransition.AWAITING_APPLY_PATCH,
            }
        except asyncio.TimeoutError as exc:
            _, message = _safe_failure(exc)
            outcomes["repair_planning"] = SpecialistOutcome(
                status=SpecialistStatus.TIMED_OUT,
                error_category="timeout",
                message=message,
            )
        except Exception as exc:
            category, message = _safe_failure(exc)
            outcomes["repair_planning"] = SpecialistOutcome(
                status=SpecialistStatus.FAILED,
                error_category=category,
                message=message,
            )
        return {"outcomes": outcomes}

    async def apply_patch(state: DeliveryOrchestrationState):
        outcomes = dict(state.outcomes)
        request = state.request
        if not request.apply_approved_patch:
            return {"outcomes": _record_skip(outcomes, "patch_application")}
        proposal = request.approved_proposal
        approval_id = request.apply_approval_id
        if proposal is None or approval_id is None:
            outcomes["patch_application"] = SpecialistOutcome(
                status=SpecialistStatus.FAILED,
                error_category="approval_missing",
                message="Persisted APPLY_PATCH approval is required.",
            )
            return {"outcomes": outcomes}
        if request.organization_id is None:
            outcomes["patch_application"] = SpecialistOutcome(
                status=SpecialistStatus.FAILED,
                error_category="tenant_context_missing",
                message="Authenticated organization context is required.",
            )
            return {"outcomes": outcomes}
        try:
            result, duration = await _run_timed(
                lambda: services.apply_patch(
                    github,
                    proposal,
                    str(approval_id),
                    repair_store,
                    request.organization_id,
                )
            )
            if result.proposal_digest != proposal.patch_digest:
                raise ValueError("Applied patch digest does not match approval.")
            if result.status not in {"applied", "cleaned"}:
                raise RuntimeError("Approved patch application did not succeed.")
            outcomes["patch_application"] = SpecialistOutcome(
                status=SpecialistStatus.SUCCEEDED,
                duration_ms=duration,
                source_commit_sha=proposal.base_commit_sha,
            )
            return {
                "outcomes": outcomes,
                "approval_transition": (
                    ApprovalTransition.APPROVED_PATCH_APPLIED
                ),
            }
        except asyncio.TimeoutError as exc:
            _, message = _safe_failure(exc)
            outcomes["patch_application"] = SpecialistOutcome(
                status=SpecialistStatus.TIMED_OUT,
                error_category="timeout",
                message=message,
            )
            return {
                "outcomes": outcomes,
                "approval_transition": (
                    ApprovalTransition.APPROVED_PATCH_APPLICATION_FAILED
                ),
            }
        except Exception as exc:
            category, message = _safe_failure(exc)
            outcomes["patch_application"] = SpecialistOutcome(
                status=SpecialistStatus.FAILED,
                error_category=category,
                message=message,
            )
            return {
                "outcomes": outcomes,
                "approval_transition": (
                    ApprovalTransition.APPROVED_PATCH_APPLICATION_FAILED
                ),
            }
        return {"outcomes": outcomes}

    async def verification(state: DeliveryOrchestrationState):
        outcomes = dict(state.outcomes)
        request = state.request
        verification_request = request.verification_request
        if verification_request is None and request.apply_approved_patch:
            if (
                request.approved_proposal is not None
                and request.apply_approval_id is not None
            ):
                verification_request = VerificationRequest(
                    proposal=request.approved_proposal,
                    approval_id=request.apply_approval_id,
                    ci_report=state.ci_report,
                    organization_id=request.organization_id,
                )
        if verification_request is None:
            return {"outcomes": _record_skip(outcomes, "verification")}
        if (
            request.apply_approved_patch
            and outcomes.get("patch_application") is not None
            and outcomes["patch_application"].status
            != SpecialistStatus.SUCCEEDED
        ):
            outcomes["verification"] = SpecialistOutcome(
                status=SpecialistStatus.SKIPPED,
                attempts=0,
                message="Patch application did not succeed.",
            )
            return {"outcomes": outcomes}
        try:
            report, duration = await _run_timed(
                lambda: services.verify(
                    github,
                    verification_request.model_copy(update={
                        "organization_id": request.organization_id,
                    }),
                    verification_store,
                ),
                timeout=max(
                    _SPECIALIST_TIMEOUT,
                    settings.verification_operation_timeout_seconds + 60,
                ),
            )
            if (
                report.repository.casefold()
                != request.repository.casefold()
                or report.base_commit_sha != request.source_commit_sha
                or report.proposal_digest
                != verification_request.proposal.patch_digest
                or report.approval_id != verification_request.approval_id
            ):
                raise ValueError(
                    "Verification report identity does not match delivery."
                )
            status = (
                SpecialistStatus.SUCCEEDED
                if report.status.value == "verified"
                else SpecialistStatus.UNAVAILABLE
                if report.status.value == "unavailable"
                else SpecialistStatus.TIMED_OUT
                if report.status.value == "timed_out"
                else SpecialistStatus.FAILED
            )
            outcomes["verification"] = SpecialistOutcome(
                status=status,
                duration_ms=duration,
                source_commit_sha=report.base_commit_sha,
                error_category=(
                    None if status == SpecialistStatus.SUCCEEDED
                    else report.status.value
                ),
                message=(
                    None if status == SpecialistStatus.SUCCEEDED
                    else f"Verification result: {report.status.value}."
                ),
            )
            approval_transition = (
                ApprovalTransition.VERIFICATION_COMPLETED
                if status == SpecialistStatus.SUCCEEDED
                else state.approval_transition
            )
            return {
                "outcomes": outcomes,
                "verification_report": report,
                "approval_transition": approval_transition,
            }
        except asyncio.TimeoutError as exc:
            _, message = _safe_failure(exc)
            outcomes["verification"] = SpecialistOutcome(
                status=SpecialistStatus.TIMED_OUT,
                error_category="timeout",
                message=message,
            )
        except Exception as exc:
            category, message = _safe_failure(exc)
            outcomes["verification"] = SpecialistOutcome(
                status=SpecialistStatus.FAILED,
                error_category=category,
                message=message,
            )
        return {"outcomes": outcomes}

    def route_after_review(state: DeliveryOrchestrationState) -> str:
        return (
            "code_quality"
            if state.request.run_code_quality
            else "ci_diagnosis"
            if state.request.ci_event is not None
            else "repair"
            if state.request.run_repair
            else "apply_patch"
            if state.request.apply_approved_patch
            else "verification"
            if state.request.verification_request is not None
            else "finalize"
        )

    def route_after_quality(state: DeliveryOrchestrationState) -> str:
        return (
            "ci_diagnosis"
            if state.request.ci_event is not None
            else "repair"
            if state.request.run_repair
            else "apply_patch"
            if state.request.apply_approved_patch
            else "verification"
            if state.request.verification_request is not None
            else "finalize"
        )

    def route_after_ci(state: DeliveryOrchestrationState) -> str:
        return (
            "repair"
            if state.request.run_repair
            else "apply_patch"
            if state.request.apply_approved_patch
            else "verification"
            if state.request.verification_request is not None
            else "finalize"
        )

    def route_after_repair(state: DeliveryOrchestrationState) -> str:
        if state.request.apply_approved_patch:
            return "apply_patch"
        if state.request.verification_request is not None:
            return "verification"
        return "finalize"

    def route_after_apply(state: DeliveryOrchestrationState) -> str:
        if (
            state.request.verification_request is not None
            or state.request.apply_approved_patch
        ):
            return "verification"
        return "finalize"

    async def finalize(state: DeliveryOrchestrationState):
        outcomes = state.outcomes
        expected_outcomes = {
            "pr_review",
            "code_quality",
            "ci_diagnosis",
            "repair_planning",
            "patch_application",
            "verification",
        }
        outcomes = dict(outcomes)
        for name in expected_outcomes - set(outcomes):
            outcomes[name] = SpecialistOutcome(
                status=SpecialistStatus.SKIPPED,
                attempts=0,
                message="Not requested for this delivery.",
            )
        values = list(outcomes.values())
        failed = [
            value for value in values
            if value.status in {
                SpecialistStatus.FAILED,
                SpecialistStatus.TIMED_OUT,
                SpecialistStatus.UNAVAILABLE,
            }
        ]
        succeeded = [
            value for value in values
            if value.status == SpecialistStatus.SUCCEEDED
        ]
        approval_waiting = any(
            value.status == SpecialistStatus.AWAITING_APPROVAL
            for value in values
        )
        if approval_waiting and not failed:
            status = DeliveryStatus.AWAITING_APPROVAL
        elif failed and succeeded:
            status = DeliveryStatus.PARTIAL
        elif failed:
            status = DeliveryStatus.FAILED
        elif approval_waiting:
            status = DeliveryStatus.AWAITING_APPROVAL
        else:
            status = DeliveryStatus.COMPLETED
        completed_at = datetime.now(timezone.utc)
        report = DeliveryReport(
            delivery_id=state.request.delivery_id,
            repository=state.request.repository,
            source_commit_sha=state.request.source_commit_sha,
            status=status,
            created_at=state.created_at,
            completed_at=completed_at,
            outcomes=outcomes,
            review_report=state.review_report,
            code_quality_report=state.code_quality_report,
            ci_report=state.ci_report,
            repair_plan=state.repair_plan,
            patch_proposal=state.patch_proposal,
            verification_report=state.verification_report,
            required_approvals=state.required_approvals,
            approval_transition=state.approval_transition,
            failure_details=failed,
        )
        return {
            "status": status,
            "completed_at": completed_at,
            "report": report,
        }

    graph = StateGraph(DeliveryOrchestrationState)
    graph.add_node("review", review)
    graph.add_node("code_quality", code_quality)
    graph.add_node("ci_diagnosis", ci_diagnosis)
    graph.add_node("repair", repair)
    graph.add_node("apply_patch", apply_patch)
    graph.add_node("verification", verification)
    graph.add_node("finalize", finalize)
    graph.set_entry_point("review")
    graph.add_conditional_edges(
        "review",
        route_after_review,
        {
            "code_quality": "code_quality",
            "ci_diagnosis": "ci_diagnosis",
            "repair": "repair",
            "apply_patch": "apply_patch",
            "verification": "verification",
            "finalize": "finalize",
        },
    )
    graph.add_conditional_edges(
        "code_quality",
        route_after_quality,
        {
            "ci_diagnosis": "ci_diagnosis",
            "repair": "repair",
            "apply_patch": "apply_patch",
            "verification": "verification",
            "finalize": "finalize",
        },
    )
    graph.add_conditional_edges(
        "ci_diagnosis",
        route_after_ci,
        {
            "repair": "repair",
            "apply_patch": "apply_patch",
            "verification": "verification",
            "finalize": "finalize",
        },
    )
    graph.add_conditional_edges(
        "repair",
        route_after_repair,
        {
            "apply_patch": "apply_patch",
            "verification": "verification",
            "finalize": "finalize",
        },
    )
    graph.add_conditional_edges(
        "apply_patch",
        route_after_apply,
        {"verification": "verification", "finalize": "finalize"},
    )
    graph.add_edge("verification", "finalize")
    graph.add_edge("finalize", END)
    return graph.compile(
        checkpointer=checkpointer or MemorySaver(),
        interrupt_before=interrupt_before,
    )


@traceable(
    name="delivery_orchestration",
    run_type="chain",
    project_name=_LANGSMITH_CONFIG.get("project"),
    enabled=bool(_LANGSMITH_CONFIG),
    process_inputs=_trace_inputs,
    process_outputs=_trace_outputs,
)
async def invoke_or_resume_delivery_graph(
    graph: Any,
    request: DeliveryRequest,
) -> DeliveryOrchestrationState:
    thread_id = (
        f"{request.organization_id}:{request.delivery_id}"
        if request.organization_id is not None
        else str(request.delivery_id)
    )
    config = {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": 30,
    }
    snapshot = await graph.aget_state(config)
    with tracing_context(enabled=False):
        if snapshot.values:
            result = (
                await graph.ainvoke(None, config=config)
                if snapshot.next
                else snapshot.values
            )
        else:
            result = await graph.ainvoke(
                DeliveryOrchestrationState(request=request),
                config=config,
            )
    if isinstance(result, DeliveryOrchestrationState):
        return result
    return DeliveryOrchestrationState.model_validate(result)


async def run_delivery_orchestration_graph(
    github: GitHubClient,
    request: DeliveryRequest,
    *,
    specialists: DeliverySpecialists | None = None,
    repair_store: SqlAlchemyRepairStore | None = None,
    verification_store: SqlAlchemyVerificationStore | None = None,
    checkpointer: Any | None = None,
) -> DeliveryOrchestrationState:
    graph = build_delivery_orchestration_graph(
        github,
        specialists=specialists,
        repair_store=repair_store,
        verification_store=verification_store,
        checkpointer=checkpointer,
    )
    return await invoke_or_resume_delivery_graph(graph, request)

import uuid
from typing import Any

from langsmith import traceable, tracing_context
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph
from pydantic import BaseModel, ConfigDict, Field

from app.agents.ci_diagnosis.prompts import (
    build_ci_diagnosis_prompt,
    build_ci_diagnosis_prompt_template,
)
from app.agents.ci_diagnosis.validator import validate_diagnosis
from app.core.config import settings
from app.core.observability import configure_langsmith
from app.integrations.gemini.client import GeminiClient
from app.modules.ci.context_builder import build_ci_context
from app.modules.ci.schemas import (
    CIContext,
    CIDiagnosisDraft,
    CIDiagnosisReport,
    CIEventDisposition,
    CIWebhookEvent,
)
from app.workflows.base import (
    RetryPolicy,
    WorkflowError,
    WorkflowOperationError,
    WorkflowStatus,
    run_with_retry,
)

_LANGSMITH_CONFIG = configure_langsmith()


class CIWorkflowInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event: CIWebhookEvent


class CIDiagnosisWorkflowState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_id: str
    event: CIWebhookEvent
    status: WorkflowStatus = WorkflowStatus.PENDING
    attempt: int = 0
    context: CIContext | None = None
    draft: CIDiagnosisDraft | None = None
    report: CIDiagnosisReport | None = None
    diagnostics: dict[str, Any] = Field(default_factory=dict)
    error: WorkflowError | None = None


class _SafeCIContextError(RuntimeError):
    pass


class _SafeCIModelError(RuntimeError):
    pass


def _trace_ci_inputs(inputs: dict[str, Any]) -> dict[str, Any]:
    event = inputs.get("event")
    if not isinstance(event, CIWebhookEvent):
        return {"event": "unavailable"}
    return {
        "event_name": event.event_name.value,
        "delivery_id": event.delivery_id,
        "repository": (
            f"{event.repository_owner}/{event.repository_name}"
        ),
        "head_sha": event.head_sha,
    }


def _trace_ci_outputs(
    state: CIDiagnosisWorkflowState,
) -> dict[str, Any]:
    context = state.context
    report = state.report
    return {
        "status": state.status.value,
        "source_commit_sha": (
            report.source_commit_sha
            if report is not None
            else context.source_commit_sha
            if context is not None
            else state.event.head_sha
        ),
        "failure_count": len(context.failures) if context is not None else 0,
        "accepted_findings": (
            report.validation.accepted if report is not None else 0
        ),
    }


def build_ci_diagnosis_graph(
    github: Any,
    retry_policy: RetryPolicy | None = None,
):
    policy = retry_policy or RetryPolicy(
        max_attempts=2,
        timeout_seconds=settings.ci_diagnosis_timeout_seconds,
        backoff_seconds=1.0,
    )

    async def build_context(state: CIDiagnosisWorkflowState):
        async def create_context():
            try:
                return await build_ci_context(github, state.event)
            except Exception as exc:
                raise _SafeCIContextError(
                    f"CI context construction failed ({exc.__class__.__name__})."
                ) from None

        try:
            context = await run_with_retry(
                create_context,
                policy=policy,
                operation_name="build_ci_context",
            )
            if context.source_commit_sha != state.event.head_sha:
                raise ValueError(
                    "CI context repository intelligence commit mismatch."
                )
            if context.event.delivery_id != state.event.delivery_id:
                raise ValueError("CI context delivery identity mismatch.")
            if context.repository != (
                f"{state.event.repository_owner}/"
                f"{state.event.repository_name}"
            ):
                raise ValueError("CI context repository identity mismatch.")
            return {
                "context": context,
                "status": WorkflowStatus.RUNNING,
                "attempt": 0,
            }
        except TimeoutError:
            return {
                "status": WorkflowStatus.TIMED_OUT,
                "error": WorkflowError(
                    category="timeout",
                    message="CI context construction timed out.",
                    retryable=False,
                ),
            }
        except Exception as exc:
            return {
                "status": WorkflowStatus.FAILED,
                "error": WorkflowError(
                    category=(
                        exc.category
                        if isinstance(exc, WorkflowOperationError)
                        else exc.__class__.__name__
                    ),
                    message=(
                        "CI context construction failed after retries."
                    ),
                    retryable=False,
                ),
            }

    async def diagnose(state: CIDiagnosisWorkflowState):
        if state.status != WorkflowStatus.RUNNING or state.context is None:
            return {}

        gemini: GeminiClient | None = None

        async def generate():
            if gemini is None:
                raise _SafeCIModelError("CI model was not initialized.")
            prompt = build_ci_diagnosis_prompt_template().format(
                ci_context=build_ci_diagnosis_prompt(state.context)
            )
            try:
                return await gemini.generate_structured(
                    prompt,
                    CIDiagnosisDraft,
                )
            except Exception as exc:
                raise _SafeCIModelError(
                    f"Structured CI diagnosis failed ({exc.__class__.__name__})."
                ) from None

        try:
            gemini = GeminiClient()
            draft = await run_with_retry(
                generate,
                policy=policy,
                operation_name="gemini_structured_ci_diagnosis",
            )
            return {"draft": draft, "attempt": 1}
        except TimeoutError:
            return {
                "status": WorkflowStatus.TIMED_OUT,
                "error": WorkflowError(
                    category="timeout",
                    message="Structured CI diagnosis timed out.",
                    retryable=False,
                ),
            }
        except Exception as exc:
            return {
                "status": WorkflowStatus.FAILED,
                "error": WorkflowError(
                    category=(
                        exc.category
                        if isinstance(exc, WorkflowOperationError)
                        else exc.__class__.__name__
                    ),
                    message="Structured CI diagnosis failed after retries.",
                    retryable=False,
                ),
            }
        finally:
            if gemini is not None:
                await gemini.close()

    async def validate_and_report(state: CIDiagnosisWorkflowState):
        if (
            state.status != WorkflowStatus.RUNNING
            or state.context is None
            or state.draft is None
        ):
            return {}
        try:
            validated, stats = validate_diagnosis(
                state.draft,
                state.context,
            )
            context = state.context
            report = CIDiagnosisReport(
                repository=context.repository,
                event_name=context.event.event_name,
                delivery_id=context.event.delivery_id,
                workflow_name=context.workflow_name,
                workflow_run_id=context.workflow_run_id,
                source_commit_sha=context.source_commit_sha,
                summary=validated.summary,
                findings=validated.findings,
                deterministic_failure_classes=sorted(
                    {
                        signal.category
                        for failure in context.failures
                        for signal in failure.signals
                    },
                    key=lambda category: category.value,
                ),
                validation=stats,
                repository_intelligence_strategy=(
                    context.repository_intelligence_strategy
                ),
            )
            return {
                "draft": validated,
                "report": report,
                "diagnostics": {
                    "source_commit_sha": context.source_commit_sha,
                    "failure_count": len(context.failures),
                    "signal_count": sum(
                        len(failure.signals)
                        for failure in context.failures
                    ),
                    "validation": stats.model_dump(),
                },
                "status": WorkflowStatus.COMPLETED,
            }
        except Exception as exc:
            return {
                "status": WorkflowStatus.FAILED,
                "error": WorkflowError(
                    category="validation",
                    message=(
                        "CI diagnosis validation failed "
                        f"({exc.__class__.__name__})."
                    ),
                    retryable=False,
                ),
            }

    def route(state: CIDiagnosisWorkflowState):
        if state.status in {
            WorkflowStatus.FAILED,
            WorkflowStatus.TIMED_OUT,
        }:
            return "failed"
        if state.status == WorkflowStatus.COMPLETED:
            return "completed"
        return "continue"

    graph = StateGraph(CIDiagnosisWorkflowState)
    graph.add_node("build_context", build_context)
    graph.add_node("diagnose", diagnose)
    graph.add_node("validate_and_report", validate_and_report)
    graph.add_node("failed", lambda state: state)
    graph.add_node("completed", lambda state: state)
    graph.set_entry_point("build_context")
    graph.add_conditional_edges(
        "build_context",
        route,
        {
            "continue": "diagnose",
            "failed": "failed",
            "completed": "completed",
        },
    )
    graph.add_conditional_edges(
        "diagnose",
        route,
        {
            "continue": "validate_and_report",
            "failed": "failed",
            "completed": "completed",
        },
    )
    graph.add_edge("validate_and_report", "completed")
    graph.add_edge("failed", END)
    graph.add_edge("completed", END)
    return graph.compile(checkpointer=MemorySaver())


@traceable(
    name="ci_diagnosis_workflow",
    run_type="chain",
    project_name=_LANGSMITH_CONFIG.get("project"),
    enabled=bool(_LANGSMITH_CONFIG),
    process_inputs=_trace_ci_inputs,
    process_outputs=_trace_ci_outputs,
)
async def run_ci_diagnosis_graph(
    github: Any,
    event: CIWebhookEvent,
    *,
    retry_policy: RetryPolicy | None = None,
) -> CIDiagnosisWorkflowState:
    workflow_input = CIWorkflowInput(event=event)
    if workflow_input.event.disposition != CIEventDisposition.DIAGNOSE:
        raise ValueError("CI diagnosis requires a completed failing event.")

    workflow_id = str(uuid.uuid4())
    graph = build_ci_diagnosis_graph(github, retry_policy)
    initial = CIDiagnosisWorkflowState(
        workflow_id=workflow_id,
        event=workflow_input.event,
    )
    with tracing_context(enabled=False):
        result = await graph.ainvoke(
            initial,
            config={"configurable": {"thread_id": workflow_id}},
        )
    if isinstance(result, CIDiagnosisWorkflowState):
        return result
    return CIDiagnosisWorkflowState.model_validate(result)

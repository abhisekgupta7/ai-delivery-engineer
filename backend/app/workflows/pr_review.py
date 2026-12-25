import asyncio
import uuid
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph
from pydantic import BaseModel, ConfigDict, Field

from app.agents.review.validator import validate_findings
from app.core.config import settings
from app.integrations.gemini.client import GeminiClient
from app.modules.code_quality.analyzer import analyze_code_quality
from app.modules.pull_requests.context_builder import build_pull_request_context
from app.modules.reviews.schemas import ReviewDraft, ReviewReport
from app.agents.review.prompts import (
    build_review_prompt,
    build_review_prompt_template,
)
from app.workflows.base import (
    RetryPolicy,
    WorkflowError,
    WorkflowOperationError,
    WorkflowStatus,
    run_with_retry,
)


class PRReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner: str = Field(min_length=1)
    repo: str = Field(min_length=1)
    pull_number: int = Field(ge=1)


class PRReviewWorkflowState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_id: str
    owner: str
    repo: str
    pull_number: int
    status: WorkflowStatus = WorkflowStatus.PENDING
    attempt: int = 0
    context: dict[str, Any] | None = None
    static_analysis: dict[str, Any] = Field(default_factory=dict)
    draft: ReviewDraft | None = None
    report: ReviewReport | None = None
    diagnostics: dict[str, Any] = Field(default_factory=dict)
    error: WorkflowError | None = None


def build_pr_review_graph(github: Any, retry_policy: RetryPolicy | None = None):
    policy = retry_policy or RetryPolicy(
        max_attempts=3,
        timeout_seconds=settings.operation_timeout_seconds,
        backoff_seconds=1.0,
    )

    async def build_context(state: PRReviewWorkflowState):
        try:
            context = await run_with_retry(
                lambda: build_pull_request_context(
                    github=github,
                    owner=state.owner,
                    repo=state.repo,
                    pull_number=state.pull_number,
                ),
                policy=policy,
                operation_name="build_pull_request_context",
            )
            return {
                "context": context,
                "status": WorkflowStatus.RUNNING,
                "attempt": 0,
            }
        except TimeoutError as exc:
            return {
                "status": WorkflowStatus.TIMED_OUT,
                "error": WorkflowError(
                    category="timeout",
                    message=str(exc),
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
                    message=str(exc),
                    retryable=False,
                ),
            }

    async def analyze(state: PRReviewWorkflowState):
        if state.status != WorkflowStatus.RUNNING or state.context is None:
            return {}

        gemini: GeminiClient | None = None

        async def generate():
            if gemini is None:
                raise RuntimeError("Gemini client was not initialized.")
            prompt_template = build_review_prompt_template()
            review_context = {
                **state.context,
                "deterministic_quality_signals": state.static_analysis.get(
                    "findings",
                    [],
                ),
            }
            prompt = prompt_template.format(
                review_context=build_review_prompt(review_context)
            )
            return await gemini.generate_review(prompt)

        try:
            gemini = GeminiClient()
            draft = await run_with_retry(
                generate,
                policy=policy,
                operation_name="gemini_structured_review",
            )
            return {"draft": draft, "attempt": 1}
        except TimeoutError as exc:
            return {
                "status": WorkflowStatus.TIMED_OUT,
                "error": WorkflowError(
                    category="timeout",
                    message=str(exc),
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
                    message=str(exc),
                    retryable=False,
                ),
            }
        finally:
            if gemini is not None:
                await gemini.close()

    async def static_analysis(state: PRReviewWorkflowState):
        if state.status != WorkflowStatus.RUNNING or state.context is None:
            return {}
        try:
            analysis = analyze_code_quality(state.context)
            expected_sha = state.context.get(
                "pull_request",
                {},
            ).get("head_sha")
            source_sha = state.context.get(
                "static_analysis",
                {},
            ).get("source_commit_sha")
            if source_sha and expected_sha and source_sha != expected_sha:
                raise ValueError(
                    "Static repository evidence commit does not match PR head."
                )
            return {"static_analysis": analysis.model_dump(mode="json")}
        except Exception as exc:
            return {
                "status": WorkflowStatus.FAILED,
                "error": WorkflowError(
                    category="static_analysis",
                    message=str(exc),
                    retryable=False,
                ),
            }

    async def validate(state: PRReviewWorkflowState):
        if (
            state.status != WorkflowStatus.RUNNING
            or state.context is None
            or state.draft is None
        ):
            return {}

        validated, stats = validate_findings(
            draft=state.draft,
            context=state.context,
            min_confidence=settings.min_confidence,
            max_findings=settings.max_findings,
        )
        pr = state.context["pull_request"]
        report = ReviewReport(
            repository=f"{state.owner}/{state.repo}",
            pull_request_number=state.pull_number,
            head_sha=pr["head_sha"],
            summary=validated.summary,
            findings=validated.findings,
            findings_generated=stats.generated,
            findings_accepted=stats.accepted,
            findings_rejected=stats.rejected,
        )
        return {
            "draft": validated,
            "report": report,
            "diagnostics": {
                "validation": stats.model_dump(),
                "dependency_analysis": state.context["dependency_analysis"],
                "static_analysis": state.static_analysis,
                "context_summary": state.context["summary"],
            },
            "status": WorkflowStatus.COMPLETED,
        }

    def route(state: PRReviewWorkflowState):
        if state.status in {
            WorkflowStatus.FAILED,
            WorkflowStatus.TIMED_OUT,
        }:
            return "failed"
        if state.status == WorkflowStatus.COMPLETED:
            return "completed"
        return "continue"

    graph = StateGraph(PRReviewWorkflowState)
    graph.add_node("build_context", build_context)
    graph.add_node("static_analysis", static_analysis)
    graph.add_node("analyze", analyze)
    graph.add_node("validate", validate)
    graph.add_node("failed", lambda state: state)
    graph.add_node("completed", lambda state: state)

    graph.set_entry_point("build_context")
    graph.add_conditional_edges(
        "build_context",
        route,
        {
            "continue": "static_analysis",
            "failed": "failed",
            "completed": "completed",
        },
    )
    graph.add_conditional_edges(
        "static_analysis",
        route,
        {
            "continue": "analyze",
            "failed": "failed",
            "completed": "completed",
        },
    )
    graph.add_conditional_edges(
        "analyze",
        route,
        {
            "continue": "validate",
            "failed": "failed",
            "completed": "completed",
        },
    )
    graph.add_edge("validate", "completed")
    graph.add_edge("failed", END)
    graph.add_edge("completed", END)

    return graph.compile(checkpointer=MemorySaver())


async def run_pr_review_graph(
    github: Any,
    owner: str,
    repo: str,
    pull_number: int,
    *,
    retry_policy: RetryPolicy | None = None,
) -> PRReviewWorkflowState:
    PRReviewInput(
        owner=owner,
        repo=repo,
        pull_number=pull_number,
    )
    workflow_id = str(uuid.uuid4())
    graph = build_pr_review_graph(
        github=github,
        retry_policy=retry_policy,
    )
    initial = PRReviewWorkflowState(
        workflow_id=workflow_id,
        owner=owner,
        repo=repo,
        pull_number=pull_number,
    )
    result = await graph.ainvoke(
        initial,
        config={"configurable": {"thread_id": workflow_id}},
    )
    if isinstance(result, PRReviewWorkflowState):
        return result
    return PRReviewWorkflowState.model_validate(result)

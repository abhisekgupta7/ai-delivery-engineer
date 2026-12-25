import uuid
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph
from pydantic import BaseModel, ConfigDict, Field

from app.agents.code_quality.prompts import (
    build_code_quality_prompt,
    build_code_quality_prompt_template,
)
from app.agents.code_quality.validator import validate_quality_findings
from app.core.config import settings
from app.integrations.gemini.client import GeminiClient
from app.modules.code_quality.analyzer import analyze_code_quality
from app.modules.code_quality.schemas import (
    CodeQualityDraft,
    CodeQualityFinding,
    CodeQualityReport,
    FindingSource,
    StaticQualityAnalysis,
)
from app.modules.pull_requests.context_builder import build_pull_request_context
from app.workflows.base import (
    RetryPolicy,
    WorkflowError,
    WorkflowOperationError,
    WorkflowStatus,
    run_with_retry,
)


class CodeQualityWorkflowInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner: str = Field(min_length=1, max_length=100)
    repo: str = Field(min_length=1, max_length=100)
    pull_number: int = Field(ge=1)


class CodeQualityWorkflowState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_id: str
    owner: str = Field(min_length=1, max_length=100)
    repo: str = Field(min_length=1, max_length=100)
    pull_number: int = Field(ge=1)
    status: WorkflowStatus = WorkflowStatus.PENDING
    attempt: int = 0
    context: dict[str, Any] | None = None
    static_analysis: StaticQualityAnalysis | None = None
    draft: CodeQualityDraft | None = None
    report: CodeQualityReport | None = None
    diagnostics: dict[str, Any] = Field(default_factory=dict)
    error: WorkflowError | None = None


def build_code_quality_graph(
    github: Any,
    retry_policy: RetryPolicy | None = None,
):
    policy = retry_policy or RetryPolicy(
        max_attempts=3,
        timeout_seconds=settings.operation_timeout_seconds,
        backoff_seconds=1.0,
    )

    async def build_context(state: CodeQualityWorkflowState):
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

    async def deterministic_analysis(state: CodeQualityWorkflowState):
        if state.status != WorkflowStatus.RUNNING or state.context is None:
            return {}
        try:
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
            analysis = analyze_code_quality(state.context)
            return {"static_analysis": analysis}
        except Exception as exc:
            return {
                "status": WorkflowStatus.FAILED,
                "error": WorkflowError(
                    category="static_analysis",
                    message=str(exc),
                    retryable=False,
                ),
            }

    async def semantic_analysis(state: CodeQualityWorkflowState):
        if (
            state.status != WorkflowStatus.RUNNING
            or state.context is None
            or state.static_analysis is None
        ):
            return {}

        gemini: GeminiClient | None = None

        async def generate():
            if gemini is None:
                raise RuntimeError("Gemini client was not initialized.")
            context = {
                **state.context,
                "deterministic_findings": [
                    finding.model_dump(mode="json")
                    for finding in state.static_analysis.findings
                ],
            }
            prompt = build_code_quality_prompt_template().format(
                quality_context=build_code_quality_prompt(context)
            )
            return await gemini.generate_structured(
                prompt,
                CodeQualityDraft,
            )

        try:
            gemini = GeminiClient()
            draft = await run_with_retry(
                generate,
                policy=policy,
                operation_name="gemini_structured_code_quality",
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

    async def validate_and_report(state: CodeQualityWorkflowState):
        if (
            state.status != WorkflowStatus.RUNNING
            or state.context is None
            or state.static_analysis is None
            or state.draft is None
        ):
            return {}
        validated, validation = validate_quality_findings(
            state.draft,
            state.context,
        )
        static_findings = state.static_analysis.findings
        static_keys = {
            (item.file_path, item.line, item.category)
            for item in static_findings
        }
        semantic_findings: list[CodeQualityFinding] = []
        duplicate_count = 0
        for finding in validated.findings:
            key = (finding.file_path, finding.line, finding.category)
            if key in static_keys:
                duplicate_count += 1
                continue
            static_keys.add(key)
            semantic_findings.append(
                finding.model_copy(
                    update={"source": FindingSource.SEMANTIC}
                )
            )
        if duplicate_count:
            reasons = dict(validation.rejected_reasons)
            reasons["duplicate_of_static"] = duplicate_count
            validation = validation.model_copy(update={
                "rejected": validation.rejected + duplicate_count,
                "rejected_reasons": reasons,
            })

        findings = [*static_findings, *semantic_findings]
        context = state.context
        pr = context["pull_request"]
        report = CodeQualityReport(
            repository=context["repository"]["full_name"],
            pull_request_number=state.pull_number,
            head_sha=pr["head_sha"],
            summary=state.draft.summary,
            findings=findings,
            static_findings=len(static_findings),
            semantic_findings=len(semantic_findings),
            validation=validation,
            static_metrics=state.static_analysis.metrics,
        )
        return {
            "report": report,
            "diagnostics": {
                "source_commit_sha": state.static_analysis.source_commit_sha,
                "static_metrics": state.static_analysis.metrics,
                "validation": validation.model_dump(),
                "dependency_analysis": context.get(
                    "dependency_analysis",
                    {},
                ),
            },
            "status": WorkflowStatus.COMPLETED,
        }

    def route(state: CodeQualityWorkflowState):
        if state.status in {
            WorkflowStatus.FAILED,
            WorkflowStatus.TIMED_OUT,
        }:
            return "failed"
        if state.status == WorkflowStatus.COMPLETED:
            return "completed"
        return "continue"

    graph = StateGraph(CodeQualityWorkflowState)
    graph.add_node("build_context", build_context)
    graph.add_node("deterministic_analysis", deterministic_analysis)
    graph.add_node("semantic_analysis", semantic_analysis)
    graph.add_node("validate_and_report", validate_and_report)
    graph.add_node("failed", lambda state: state)
    graph.add_node("completed", lambda state: state)
    graph.set_entry_point("build_context")
    graph.add_conditional_edges(
        "build_context",
        route,
        {
            "continue": "deterministic_analysis",
            "failed": "failed",
            "completed": "completed",
        },
    )
    graph.add_conditional_edges(
        "deterministic_analysis",
        route,
        {
            "continue": "semantic_analysis",
            "failed": "failed",
            "completed": "completed",
        },
    )
    graph.add_conditional_edges(
        "semantic_analysis",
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


async def run_code_quality_graph(
    github: Any,
    owner: str,
    repo: str,
    pull_number: int,
    *,
    retry_policy: RetryPolicy | None = None,
) -> CodeQualityWorkflowState:
    workflow_input = CodeQualityWorkflowInput(
        owner=owner,
        repo=repo,
        pull_number=pull_number,
    )
    state_id = str(uuid.uuid4())
    graph = build_code_quality_graph(github, retry_policy)
    initial = CodeQualityWorkflowState(
        workflow_id=state_id,
        owner=workflow_input.owner,
        repo=workflow_input.repo,
        pull_number=workflow_input.pull_number,
    )
    result = await graph.ainvoke(
        initial,
        config={"configurable": {"thread_id": state_id}},
    )
    if isinstance(result, CodeQualityWorkflowState):
        return result
    return CodeQualityWorkflowState.model_validate(result)

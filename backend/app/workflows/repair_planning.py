import uuid
from pathlib import PurePosixPath
from typing import Any

from langsmith import traceable, tracing_context
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph
from pydantic import BaseModel, ConfigDict, Field

from app.agents.repair.prompts import (
    build_patch_generation_prompt,
    build_patch_generation_prompt_template,
    build_repair_plan_prompt,
    build_repair_plan_prompt_template,
)
from app.core.config import (
    settings,
    validate_repair_settings,
)
from app.core.observability import configure_langsmith
from app.integrations.gemini.client import GeminiClient
from app.modules.ci.redaction import redact_secrets
from app.modules.repairs.schemas import (
    PatchContentDraft,
    PatchProposal,
    RepairPlan,
    RepairPlanDraft,
    RepairPlanItem,
    RepairWorkflowInput,
)
from app.modules.repairs.validation import (
    RepairValidationError,
    create_patch_proposal,
    is_repairable_path,
)
from app.modules.repositories.service import build_repository_intelligence
from app.workflows.base import (
    RetryPolicy,
    WorkflowError,
    WorkflowOperationError,
    WorkflowStatus,
    run_with_retry,
)

_LANGSMITH_CONFIG = configure_langsmith()
_MAX_CANDIDATE_FILES = 500
_REPAIRABLE_EXTENSIONS = {
    ".css",
    ".html",
    ".js",
    ".jsx",
    ".json",
    ".md",
    ".py",
    ".sql",
    ".toml",
    ".ts",
    ".tsx",
    ".txt",
    ".xml",
    ".yaml",
    ".yml",
}


class RepairPlanningWorkflowState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_id: str
    request: RepairWorkflowInput
    status: WorkflowStatus = WorkflowStatus.PENDING
    attempt: int = 0
    source_refs: dict[str, dict[str, Any]] = Field(default_factory=dict)
    candidates: list[dict[str, Any]] = Field(default_factory=list)
    candidate_by_path: dict[str, dict[str, Any]] = Field(default_factory=dict)
    source_files: dict[str, dict[str, str]] = Field(default_factory=dict)
    intelligence_strategy: str | None = None
    plan: RepairPlan | None = None
    patch_draft: PatchContentDraft | None = None
    proposal: PatchProposal | None = None
    error: WorkflowError | None = None


def _trace_repair_inputs(inputs: dict[str, Any]) -> dict[str, Any]:
    request = inputs.get("request")
    if not isinstance(request, RepairWorkflowInput):
        return {"request": "unavailable"}
    return {
        "repository": f"{request.owner}/{request.repo}",
        "target_ref": request.target_ref,
        "base_commit_sha": request.source_commit_sha,
        "review_findings": (
            len(request.review_report.findings)
            if request.review_report is not None
            else 0
        ),
        "ci_findings": (
            len(request.ci_report.findings)
            if request.ci_report is not None
            else 0
        ),
    }


def _trace_repair_outputs(
    state: RepairPlanningWorkflowState,
) -> dict[str, Any]:
    return {
        "status": state.status.value,
        "base_commit_sha": state.request.source_commit_sha,
        "planned_file_count": (
            len(state.plan.changes) if state.plan is not None else 0
        ),
        "proposal_digest": (
            state.proposal.patch_digest
            if state.proposal is not None
            else None
        ),
    }


def _report_sources(
    request: RepairWorkflowInput,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    report_data: dict[str, Any] = {}
    source_refs: dict[str, dict[str, Any]] = {}
    if request.review_report is not None:
        findings = []
        for index, finding in enumerate(request.review_report.findings):
            source_ref = (
                f"pr:{request.review_report.pull_request_number}:"
                f"finding:{index}"
            )
            source_refs[source_ref] = {
                "kind": "pr_review",
                "file_path": finding.file_path,
            }
            findings.append({
                "source_ref": source_ref,
                **finding.model_dump(mode="json"),
            })
        report_data["pr_review"] = {
            "pull_request_number": request.review_report.pull_request_number,
            "summary": request.review_report.summary,
            "findings": findings,
        }

    if request.ci_report is not None:
        findings = []
        for index, finding in enumerate(request.ci_report.findings):
            source_ref = (
                f"ci:{request.ci_report.delivery_id}:finding:{index}"
            )
            source_refs[source_ref] = {"kind": "ci_diagnosis"}
            findings.append({
                "source_ref": source_ref,
                **finding.model_dump(mode="json"),
            })
        report_data["ci_diagnosis"] = {
            "event_name": request.ci_report.event_name.value,
            "workflow_name": request.ci_report.workflow_name,
            "summary": request.ci_report.summary,
            "findings": findings,
        }
    return report_data, source_refs


def _validate_plan_draft(
    draft: RepairPlanDraft,
    *,
    request: RepairWorkflowInput,
    source_refs: dict[str, dict[str, Any]],
    candidate_by_path: dict[str, dict[str, Any]],
) -> RepairPlan:
    if len(draft.changes) > settings.repair_max_files:
        raise RepairValidationError("Repair plan exceeds the file-count limit.")
    seen_paths: set[str] = set()
    validated_changes: list[RepairPlanItem] = []
    for change in draft.changes:
        path = change.file_path
        if path in seen_paths:
            raise RepairValidationError(
                "Repair plan repeats a repository path."
            )
        seen_paths.add(path)
        candidate = candidate_by_path.get(path)
        if candidate is None or not is_repairable_path(path):
            raise RepairValidationError(
                "Repair plan includes a path outside the eligible scope."
            )
        if not change.source_refs or any(
            source_ref not in source_refs
            for source_ref in change.source_refs
        ):
            raise RepairValidationError(
                "Repair plan cites an unknown finding."
            )
        if len(change.source_refs) != len(set(change.source_refs)):
            raise RepairValidationError(
                "Repair plan repeats a finding reference."
            )
        for source_ref in change.source_refs:
            source = source_refs[source_ref]
            if (
                source["kind"] == "pr_review"
                and source["file_path"] != path
            ):
                raise RepairValidationError(
                    "PR review findings can only authorize their own file."
                )
        validated_changes.append(RepairPlanItem(
            file_path=path,
            source_refs=change.source_refs,
            rationale=redact_secrets(change.rationale)[:2000],
        ))

    return RepairPlan(
        repository=f"{request.owner}/{request.repo}",
        target_ref=request.target_ref,
        base_commit_sha=request.source_commit_sha,
        summary=redact_secrets(draft.summary)[:3000],
        changes=validated_changes,
    )


def _validate_review_evidence(
    request: RepairWorkflowInput,
    file_path: str,
    content: str,
) -> None:
    report = request.review_report
    if report is None:
        return
    lines = content.splitlines()
    for finding in report.findings:
        if finding.file_path != file_path:
            continue
        if (
            finding.line_start != finding.line_end
            or finding.line_start > len(lines)
            or finding.evidence.strip() not in lines[finding.line_start - 1]
        ):
            raise RepairValidationError(
                "PR review evidence does not match the base file."
            )


def build_repair_planning_graph(
    github: Any,
    retry_policy: RetryPolicy | None = None,
):
    validate_repair_settings()
    policy = retry_policy or RetryPolicy(
        max_attempts=2,
        timeout_seconds=settings.repair_operation_timeout_seconds,
        backoff_seconds=1.0,
    )

    async def load_context(state: RepairPlanningWorkflowState):
        request = state.request
        try:
            async def load():
                branch = await github.get_repository_branch(
                    request.owner,
                    request.repo,
                    request.target_ref,
                )
                if branch["commit_sha"].lower() != request.source_commit_sha:
                    raise RepairValidationError(
                        "Target branch no longer matches the report commit."
                    )
                intelligence = await build_repository_intelligence(
                    github=github,
                    owner=request.owner,
                    repo=request.repo,
                    ref=request.source_commit_sha,
                )
                if intelligence.source_commit_sha != request.source_commit_sha:
                    raise RepairValidationError(
                        "Repository intelligence commit mismatch."
                    )
                return intelligence

            intelligence = await run_with_retry(
                load,
                policy=policy,
                operation_name="load_repair_repository_context",
            )
            candidates = []
            candidate_by_path = {}
            for item in intelligence.snapshot["files"]:
                path = item.get("path")
                if not isinstance(path, str) or not is_repairable_path(path):
                    continue
                if item.get("is_symlink") or item.get("mode") == "120000":
                    continue
                extension = PurePosixPath(path).suffix.casefold()
                if extension not in _REPAIRABLE_EXTENSIONS:
                    continue
                size = item.get("size")
                if isinstance(size, int) and size > settings.repair_max_file_bytes:
                    continue
                candidate = {
                    "file_path": path,
                    "file_sha": item.get("sha"),
                    "size": size,
                }
                candidates.append(candidate)
                candidate_by_path[path] = item
            candidates.sort(key=lambda item: item["file_path"])
            if len(candidates) > _MAX_CANDIDATE_FILES:
                raise RepairValidationError(
                    "Repository has too many candidate files; narrow the repair scope."
                )

            report_data, source_refs = _report_sources(request)
            if request.review_report is not None:
                requested_paths = {
                    finding.file_path
                    for finding in request.review_report.findings
                }
                if not requested_paths <= set(candidate_by_path):
                    raise RepairValidationError(
                        "A PR finding refers to an ineligible repository file."
                    )
            prompt = build_repair_plan_prompt(
                reports=report_data,
                candidates=candidates,
            )
            if len(prompt) > settings.repair_max_context_chars:
                raise RepairValidationError(
                    "Repair planning context exceeds the configured limit."
                )
            return {
                "source_refs": source_refs,
                "candidates": candidates,
                "candidate_by_path": candidate_by_path,
                "intelligence_strategy": intelligence.strategy,
                "status": WorkflowStatus.RUNNING,
            }
        except TimeoutError:
            return {
                "status": WorkflowStatus.TIMED_OUT,
                "error": WorkflowError(
                    category="timeout",
                    message="Repair repository context timed out.",
                ),
            }
        except Exception as exc:
            category = (
                exc.category
                if isinstance(exc, WorkflowOperationError)
                else exc.__class__.__name__
            )
            return {
                "status": WorkflowStatus.FAILED,
                "error": WorkflowError(
                    category=category,
                    message="Repair repository context could not be validated.",
                ),
            }

    async def plan(state: RepairPlanningWorkflowState):
        if state.status != WorkflowStatus.RUNNING:
            return {}
        request = state.request
        report_data, _ = _report_sources(request)
        prompt = build_repair_plan_prompt(
            reports=report_data,
            candidates=state.candidates,
        )
        model: GeminiClient | None = None

        async def generate():
            if model is None:
                raise RuntimeError("Repair planning model was not initialized.")
            prompt_text = build_repair_plan_prompt_template().format(
                repair_context=prompt,
            )
            return await model.generate_structured(
                prompt_text,
                RepairPlanDraft,
            )

        try:
            model = GeminiClient()
            draft = await run_with_retry(
                generate,
                policy=policy,
                operation_name="generate_repair_plan",
            )
            validated_plan = _validate_plan_draft(
                draft,
                request=request,
                source_refs=state.source_refs,
                candidate_by_path=state.candidate_by_path,
            )
            return {
                "plan": validated_plan,
                "attempt": 1,
            }
        except TimeoutError:
            return {
                "status": WorkflowStatus.TIMED_OUT,
                "error": WorkflowError(
                    category="timeout",
                    message="Repair planning timed out.",
                ),
            }
        except Exception as exc:
            category = (
                exc.category
                if isinstance(exc, WorkflowOperationError)
                else exc.__class__.__name__
            )
            return {
                "status": WorkflowStatus.FAILED,
                "error": WorkflowError(
                    category=category,
                    message="Repair plan generation or validation failed.",
                ),
            }
        finally:
            if model is not None:
                await model.close()

    async def load_source_files(state: RepairPlanningWorkflowState):
        if state.status != WorkflowStatus.RUNNING or state.plan is None:
            return {}
        request = state.request

        async def load_all():
            files: dict[str, dict[str, str]] = {}
            for change in state.plan.changes:
                metadata = state.candidate_by_path[change.file_path]
                content, file_sha = await github.get_file_content_with_sha(
                    request.owner,
                    request.repo,
                    change.file_path,
                    request.source_commit_sha,
                    max_bytes=settings.repair_max_file_bytes,
                )
                expected_sha = metadata.get("sha")
                if file_sha != expected_sha:
                    raise RepairValidationError(
                        "Repository file SHA changed during planning."
                    )
                if "\x00" in content or redact_secrets(content) != content:
                    raise RepairValidationError(
                        "Repair generation is blocked for files containing secrets."
                    )
                _validate_review_evidence(
                    request,
                    change.file_path,
                    content,
                )
                files[change.file_path] = {
                    "content": content,
                    "file_sha": file_sha,
                }
            return files

        try:
            files = await run_with_retry(
                load_all,
                policy=policy,
                operation_name="load_repair_source_files",
            )
            prompt_files = [
                {
                    "file_path": path,
                    "file_sha": item["file_sha"],
                    "content": item["content"],
                }
                for path, item in files.items()
            ]
            prompt = build_patch_generation_prompt(
                plan=state.plan.model_dump(mode="json"),
                files=prompt_files,
            )
            if len(prompt) > settings.repair_max_context_chars:
                raise RepairValidationError(
                    "Patch generation context exceeds the configured limit."
                )
            return {
                "source_files": files,
                "status": WorkflowStatus.RUNNING,
            }
        except TimeoutError:
            return {
                "status": WorkflowStatus.TIMED_OUT,
                "error": WorkflowError(
                    category="timeout",
                    message="Repair source-file retrieval timed out.",
                ),
            }
        except Exception as exc:
            category = (
                exc.category
                if isinstance(exc, WorkflowOperationError)
                else exc.__class__.__name__
            )
            return {
                "status": WorkflowStatus.FAILED,
                "error": WorkflowError(
                    category=category,
                    message="Repair source files failed validation.",
                ),
            }

    async def generate_patch(state: RepairPlanningWorkflowState):
        if (
            state.status != WorkflowStatus.RUNNING
            or state.plan is None
        ):
            return {}
        model: GeminiClient | None = None

        async def generate():
            if model is None:
                raise RuntimeError("Patch generation model was not initialized.")
            files = [
                {
                    "file_path": path,
                    "file_sha": item["file_sha"],
                    "content": item["content"],
                }
                for path, item in state.source_files.items()
            ]
            prompt = build_patch_generation_prompt(
                plan=state.plan.model_dump(mode="json"),
                files=files,
            )
            prompt_text = build_patch_generation_prompt_template().format(
                patch_context=prompt,
            )
            return await model.generate_structured(
                prompt_text,
                PatchContentDraft,
            )

        try:
            model = GeminiClient()
            draft = await run_with_retry(
                generate,
                policy=policy,
                operation_name="generate_repair_patch",
            )
            if any(
                "\x00" in item.content
                or redact_secrets(item.content) != item.content
                for item in draft.files
            ):
                raise RepairValidationError(
                    "Generated patch contains secret-like content."
                )
            safe_draft = PatchContentDraft(
                summary=redact_secrets(draft.summary)[:3000],
                files=draft.files,
            )
            return {"patch_draft": safe_draft, "attempt": 1}
        except TimeoutError:
            return {
                "status": WorkflowStatus.TIMED_OUT,
                "error": WorkflowError(
                    category="timeout",
                    message="Structured patch generation timed out.",
                ),
            }
        except Exception as exc:
            category = (
                exc.category
                if isinstance(exc, WorkflowOperationError)
                else exc.__class__.__name__
            )
            return {
                "status": WorkflowStatus.FAILED,
                "error": WorkflowError(
                    category=category,
                    message="Structured patch generation failed.",
                ),
            }
        finally:
            if model is not None:
                await model.close()

    async def inspect_patch(state: RepairPlanningWorkflowState):
        if (
            state.status != WorkflowStatus.RUNNING
            or state.plan is None
            or state.patch_draft is None
        ):
            return {}
        try:
            base_files = {
                path: (item["content"], item["file_sha"])
                for path, item in state.source_files.items()
            }
            proposal = create_patch_proposal(
                plan=state.plan,
                draft=state.patch_draft,
                base_files=base_files,
                max_file_bytes=settings.repair_max_file_bytes,
                max_files=settings.repair_max_files,
            )
            return {
                "proposal": proposal,
                "status": WorkflowStatus.COMPLETED,
            }
        except Exception as exc:
            return {
                "status": WorkflowStatus.FAILED,
                "error": WorkflowError(
                    category=exc.__class__.__name__,
                    message="Generated patch failed deterministic inspection.",
                ),
            }

    def route(state: RepairPlanningWorkflowState):
        if state.status in {WorkflowStatus.FAILED, WorkflowStatus.TIMED_OUT}:
            return "failed"
        if state.status == WorkflowStatus.COMPLETED:
            return "completed"
        return "continue"

    graph = StateGraph(RepairPlanningWorkflowState)
    graph.add_node("load_context", load_context)
    graph.add_node("plan", plan)
    graph.add_node("load_source_files", load_source_files)
    graph.add_node("generate_patch", generate_patch)
    graph.add_node("inspect_patch", inspect_patch)
    graph.add_node("failed", lambda state: state)
    graph.add_node("completed", lambda state: state)
    graph.set_entry_point("load_context")
    for node, next_node in (
        ("load_context", "plan"),
        ("plan", "load_source_files"),
        ("load_source_files", "generate_patch"),
        ("generate_patch", "inspect_patch"),
    ):
        graph.add_conditional_edges(
            node,
            route,
            {
                "continue": next_node,
                "failed": "failed",
                "completed": "completed",
            },
        )
    graph.add_edge("inspect_patch", "completed")
    graph.add_edge("failed", END)
    graph.add_edge("completed", END)
    return graph.compile(checkpointer=MemorySaver())


@traceable(
    name="repair_planning_workflow",
    run_type="chain",
    project_name=_LANGSMITH_CONFIG.get("project"),
    enabled=bool(_LANGSMITH_CONFIG),
    process_inputs=_trace_repair_inputs,
    process_outputs=_trace_repair_outputs,
)
async def run_repair_planning_graph(
    github: Any,
    request: RepairWorkflowInput,
    *,
    retry_policy: RetryPolicy | None = None,
) -> RepairPlanningWorkflowState:
    workflow_id = str(uuid.uuid4())
    graph = build_repair_planning_graph(github, retry_policy)
    initial = RepairPlanningWorkflowState(
        workflow_id=workflow_id,
        request=request,
    )
    with tracing_context(enabled=False):
        result = await graph.ainvoke(
            initial,
            config={"configurable": {"thread_id": workflow_id}},
        )
    if isinstance(result, RepairPlanningWorkflowState):
        return result
    return RepairPlanningWorkflowState.model_validate(result)

from typing import Any

from app.core.config import validate_code_quality_settings
from app.integrations.github.client import GitHubClient
from app.modules.code_quality.schemas import CodeQualityReport
from app.workflows.base import WorkflowStatus
from app.workflows.code_quality import run_code_quality_graph


async def analyze_pull_request_quality(
    github: GitHubClient,
    owner: str,
    repo: str,
    pull_number: int,
) -> tuple[CodeQualityReport, dict[str, Any]]:
    validate_code_quality_settings()
    state = await run_code_quality_graph(
        github=github,
        owner=owner,
        repo=repo,
        pull_number=pull_number,
    )
    if state.status != WorkflowStatus.COMPLETED or state.report is None:
        raise RuntimeError(
            state.error.message
            if state.error is not None
            else f"Code-quality workflow ended with status {state.status}"
        )
    return state.report, state.diagnostics

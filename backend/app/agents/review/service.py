
from typing import Any

from app.core.config import validate_review_settings
from app.integrations.github.client import GitHubClient
from app.modules.reviews.schemas import ReviewReport
from app.workflows.base import WorkflowStatus
from app.workflows.pr_review import run_pr_review_graph


async def review_pull_request(
    github: GitHubClient,
    owner: str,
    repo: str,
    pull_number: int,
) -> tuple[ReviewReport, dict[str, Any]]:
    validate_review_settings()
    state = await run_pr_review_graph(
        github=github,
        owner=owner,
        repo=repo,
        pull_number=pull_number,
    )

    if state.status != WorkflowStatus.COMPLETED or state.report is None:
        raise RuntimeError(
            state.error.message
            if state.error is not None
            else f"PR review workflow ended with status {state.status}"
        )

    return state.report, state.diagnostics

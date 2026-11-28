from app.core.config import validate_ci_settings
from app.integrations.github.client import GitHubClient
from app.modules.ci.schemas import CIWebhookEvent
from app.workflows.base import WorkflowStatus
from app.workflows.ci_diagnosis import run_ci_diagnosis_graph


async def diagnose_ci_event(
    github: GitHubClient,
    event: CIWebhookEvent,
):
    validate_ci_settings()
    state = await run_ci_diagnosis_graph(github, event)
    if state.status != WorkflowStatus.COMPLETED or state.report is None:
        if state.status == WorkflowStatus.TIMED_OUT:
            raise TimeoutError("CI diagnosis workflow timed out.")
        raise RuntimeError(
            state.error.message
            if state.error is not None
            else f"CI diagnosis workflow ended with status {state.status}."
        )
    return state.report

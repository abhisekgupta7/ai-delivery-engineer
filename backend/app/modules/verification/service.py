import logging

from app.integrations.github.client import GitHubClient
from app.modules.verification.runner import DockerCheckRunner
from app.modules.verification.schemas import (
    VerificationReport,
    VerificationRequest,
)
from app.modules.verification.store import (
    SqlAlchemyVerificationStore,
    get_verification_store,
)
from app.modules.verification.workspace import VerificationWorkspaceManager
from app.workflows.independent_verification import (
    run_independent_verification_graph,
)

logger = logging.getLogger(__name__)


class VerificationOperationError(RuntimeError):
    pass


async def verify_approved_repair(
    github: GitHubClient,
    request: VerificationRequest,
    *,
    store: SqlAlchemyVerificationStore | None = None,
    runner: DockerCheckRunner | None = None,
    workspace: VerificationWorkspaceManager | None = None,
) -> VerificationReport:
    active_store = store or get_verification_store()
    state = await run_independent_verification_graph(
        github,
        request,
        active_store,
        runner=runner,
        workspace_manager=workspace,
    )
    if state.report is None:
        logger.error(
            "Independent verification completed without a persisted report",
            extra={
                "verification_id": str(request.verification_id),
                "proposal_digest": request.proposal.patch_digest,
                "error_category": state.error_category or "missing_report",
            },
        )
        raise VerificationOperationError(
            "Verification failed before a report could be persisted."
        )
    return state.report

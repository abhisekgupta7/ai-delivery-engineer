import logging
import uuid
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.integrations.github.client import GitHubClient
from app.modules.ci.redaction import redact_secrets
from app.modules.repairs.schemas import (
    PatchProposal,
    RepairApproval,
    RepairApprovalKind,
    RepairApplicationResult,
    RepairProposalBundle,
    RepairWorkflowInput,
)
from app.modules.platform_auth.schemas import AuthenticatedPrincipal
from app.modules.repairs.store import (
    RepairApplicationInProgress,
    RepairApprovalError,
    SqlAlchemyRepairStore,
    get_repair_store,
)
from app.modules.repairs.validation import (
    RepairValidationError,
    is_repairable_path,
    make_unified_diff,
    verify_patch_proposal,
)
from app.modules.repairs.workspace import RepairWorkspaceManager
from app.workflows.base import WorkflowStatus
from app.workflows.repair_planning import run_repair_planning_graph

logger = logging.getLogger(__name__)


class RepairOperationError(RuntimeError):
    pass


async def create_repair_proposal(
    github: GitHubClient,
    request: RepairWorkflowInput,
    *,
    store: SqlAlchemyRepairStore | None = None,
) -> RepairProposalBundle:
    active_store = store or get_repair_store()
    if request.organization_id is None:
        raise RepairOperationError(
            "Repair planning requires an authenticated organization."
        )
    state = await run_repair_planning_graph(github, request)
    if (
        state.status != WorkflowStatus.COMPLETED
        or state.plan is None
        or state.proposal is None
    ):
        category = state.error.category if state.error is not None else "unknown"
        logger.warning(
            "Repair planning did not produce an applicable proposal",
            extra={
                "repository": f"{request.owner}/{request.repo}",
                "base_commit_sha": request.source_commit_sha,
                "error_category": category,
            },
        )
        raise RepairOperationError(
            "Repair planning failed; no patch proposal was created."
        )

    active_store.record_audit(
        state.proposal,
        "proposal_created",
        organization_id=request.organization_id,
        details={
            "paths": [item.file_path for item in state.proposal.files],
            "repository_intelligence_strategy": (
                state.intelligence_strategy or "unknown"
            ),
        },
    )
    logger.info(
        "Repair proposal created",
        extra={
            "repository": state.proposal.repository,
            "base_commit_sha": state.proposal.base_commit_sha,
            "proposal_digest": state.proposal.patch_digest,
            "file_count": len(state.proposal.files),
        },
    )
    return RepairProposalBundle(
        plan=state.plan,
        proposal=state.proposal,
        repository_intelligence_strategy=(
            state.intelligence_strategy or "unknown"
        ),
    )


def record_human_approval(
    proposal: PatchProposal,
    *,
    principal: AuthenticatedPrincipal,
    approval_kind: RepairApprovalKind,
    organization_id: str,
    store: SqlAlchemyRepairStore | None = None,
) -> RepairApproval:
    verify_patch_proposal(proposal)
    active_store = store or get_repair_store()
    try:
        approval = active_store.record_approval(
            proposal,
            principal.subject,
            approval_kind,
            organization_id=organization_id,
            approved_by_issuer=principal.issuer,
            approved_by_subject=principal.subject,
        )
    except RepairApprovalError:
        raise
    logger.info(
        "Repair approval recorded",
        extra={
            "repository": proposal.repository,
            "proposal_digest": proposal.patch_digest,
            "approval_kind": approval_kind.value,
            "approval_id": str(approval.approval_id),
        },
    )
    return approval


def _result_from_existing_application(
    proposal: PatchProposal,
    application: dict[str, Any],
    workspace: RepairWorkspaceManager,
) -> RepairApplicationResult:
    workspace_id = application["workspace_id"]
    path: Path = workspace.worktree_path(workspace_id)
    return RepairApplicationResult(
        proposal_digest=proposal.patch_digest,
        status=application["status"],
        workspace_id=workspace_id,
        workspace_path=str(path) if path.exists() else None,
        changed_paths=[item.file_path for item in proposal.files],
    )


async def load_verified_base_files(
    github: GitHubClient,
    proposal: PatchProposal,
) -> dict[str, str]:
    """Return current file contents, or fail if anything moved."""
    owner, repo = proposal.repository.split("/", 1)
    branch = await github.get_repository_branch(
        owner,
        repo,
        proposal.target_ref,
    )
    if branch["commit_sha"].lower() != proposal.base_commit_sha:
        raise RepairValidationError(
            "Target branch moved after the patch was proposed."
        )

    base_files: dict[str, str] = {}
    for change in proposal.files:
        if not is_repairable_path(change.file_path):
            raise RepairValidationError(
                "Patch includes a restricted repository path."
            )
        content, current_sha = await github.get_file_content_with_sha(
            owner,
            repo,
            change.file_path,
            proposal.target_ref,
            max_bytes=settings.repair_max_file_bytes,
        )
        if current_sha != change.base_file_sha:
            raise RepairValidationError(
                "Repository file changed after the patch was proposed."
            )
        if redact_secrets(content) != content:
            raise RepairValidationError(
                "Patch application is blocked for files containing secrets."
            )
        if redact_secrets(change.proposed_content) != change.proposed_content:
            raise RepairValidationError(
                "Patch contains secret-like content."
            )
        expected_diff = make_unified_diff(
            change.file_path,
            content,
            change.proposed_content,
        )
        if expected_diff != change.unified_diff:
            raise RepairValidationError(
                "Patch diff does not match the current base file."
            )
        base_files[change.file_path] = content
    return base_files


async def apply_approved_repair(
    github: GitHubClient,
    proposal: PatchProposal,
    approval_id: str | uuid.UUID,
    *,
    organization_id: str,
    store: SqlAlchemyRepairStore | None = None,
    workspace: RepairWorkspaceManager | None = None,
) -> RepairApplicationResult:
    verify_patch_proposal(proposal)
    active_store = store or get_repair_store()
    manager = workspace or RepairWorkspaceManager()
    try:
        active_store.require_approval(
            str(approval_id),
            proposal,
            RepairApprovalKind.APPLY_PATCH,
            organization_id=organization_id,
        )
    except RepairApprovalError:
        raise

    workspace_id = proposal.patch_digest[:32]
    try:
        application = active_store.begin_application(
            proposal,
            workspace_id,
            lease_seconds=settings.repair_application_lease_seconds,
            organization_id=organization_id,
        )
    except RepairApplicationInProgress:
        raise

    if application["status"] in {"applied", "cleaned"}:
        return _result_from_existing_application(
            proposal,
            application,
            manager,
        )

    try:
        manager.cleanup(workspace_id)
        base_files = await load_verified_base_files(github, proposal)

        created_workspace_id, worktree_path = manager.prepare(
            proposal,
            base_files,
        )
        if created_workspace_id != workspace_id:
            raise RepairValidationError(
                "Isolated workspace identity mismatch."
            )
        active_store.finish_application(
            proposal,
            status="applied",
            workspace_id=workspace_id,
            event_type="patch_applied_to_workspace",
            organization_id=organization_id,
            details={"paths": [item.file_path for item in proposal.files]},
        )
        logger.info(
            "Approved repair applied to isolated workspace",
            extra={
                "repository": proposal.repository,
                "base_commit_sha": proposal.base_commit_sha,
                "proposal_digest": proposal.patch_digest,
                "workspace_id": workspace_id,
                "file_count": len(proposal.files),
            },
        )
        return RepairApplicationResult(
            proposal_digest=proposal.patch_digest,
            status="applied",
            workspace_id=workspace_id,
            workspace_path=str(worktree_path),
            changed_paths=[item.file_path for item in proposal.files],
        )
    except Exception as exc:
        cleanup_error: Exception | None = None
        try:
            manager.cleanup(workspace_id)
        except Exception as cleanup_exc:
            cleanup_error = cleanup_exc
        status = "cleanup_failed" if cleanup_error is not None else "failed"
        active_store.finish_application(
            proposal,
            status=status,
            workspace_id=workspace_id,
            event_type=(
                "application_cleanup_failed"
                if cleanup_error is not None
                else "application_failed"
            ),
            organization_id=organization_id,
            details={
                "error_category": exc.__class__.__name__,
                "cleanup_error_category": (
                    cleanup_error.__class__.__name__
                    if cleanup_error is not None
                    else None
                ),
            },
        )
        logger.error(
            "Approved repair application failed",
            extra={
                "repository": proposal.repository,
                "proposal_digest": proposal.patch_digest,
                "error_category": exc.__class__.__name__,
                "cleanup_failed": cleanup_error is not None,
            },
        )
        if cleanup_error is not None:
            raise RepairOperationError(
                "Patch application failed and workspace cleanup needs attention."
            ) from None
        raise RepairOperationError(
            "Patch application failed; the isolated workspace was removed."
        ) from None


def cleanup_repair_workspace(
    proposal: PatchProposal,
    *,
    organization_id: str,
    actor_id: str | None = None,
    store: SqlAlchemyRepairStore | None = None,
    workspace: RepairWorkspaceManager | None = None,
) -> RepairApplicationResult:
    verify_patch_proposal(proposal)
    active_store = store or get_repair_store()
    manager = workspace or RepairWorkspaceManager()
    application = active_store.get_application(
        proposal.patch_digest,
        organization_id=organization_id,
    )
    if application is None:
        raise RepairOperationError("No repair application was recorded.")
    if application["status"] == "cleaned":
        return _result_from_existing_application(
            proposal,
            application,
            manager,
        )
    if application["status"] != "applied":
        raise RepairOperationError(
            "Only completed repair workspaces can be cleaned."
        )

    try:
        manager.cleanup(application["workspace_id"])
        active_store.mark_cleaned(
            proposal,
            application["workspace_id"],
            organization_id=organization_id,
            actor_id=actor_id,
        )
    except Exception as exc:
        active_store.record_audit(
            proposal,
            "workspace_cleanup_failed",
            organization_id=organization_id,
            details={"error_category": exc.__class__.__name__},
        )
        logger.error(
            "Repair workspace cleanup failed",
            extra={
                "repository": proposal.repository,
                "proposal_digest": proposal.patch_digest,
                "error_category": exc.__class__.__name__,
            },
        )
        raise RepairOperationError(
            "Repair workspace cleanup failed."
        ) from None

    logger.info(
        "Repair workspace cleaned",
        extra={
            "repository": proposal.repository,
            "proposal_digest": proposal.patch_digest,
            "workspace_id": application["workspace_id"],
        },
    )
    return RepairApplicationResult(
        proposal_digest=proposal.patch_digest,
        status="cleaned",
        workspace_id=application["workspace_id"],
        changed_paths=[item.file_path for item in proposal.files],
    )

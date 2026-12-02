import logging

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import SQLAlchemyError

from app.api.v1.dependencies import (
    current_organization,
    current_principal,
    require_roles,
)
from app.modules.platform_auth.schemas import (
    AuthenticatedPrincipal,
    OrganizationContext,
    OrganizationRole,
)
from app.modules.platform_auth.store import (
    PlatformAuthorizationError,
    get_platform_store,
)
from app.modules.repairs.schemas import (
    PatchProposal,
    RepairApproval,
    RepairApprovalKind,
)
from app.modules.repairs.service import record_human_approval
from app.modules.repairs.store import RepairApprovalError

router = APIRouter()
logger = logging.getLogger(__name__)


class HumanApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal: PatchProposal
    approval_kind: RepairApprovalKind


@router.post(
    "/approvals",
    response_model=RepairApproval,
    status_code=status.HTTP_201_CREATED,
)
def create_human_approval(
    payload: HumanApprovalRequest,
    principal: AuthenticatedPrincipal = Depends(current_principal),
    organization: OrganizationContext = Depends(current_organization),
) -> RepairApproval:
    if payload.approval_kind == RepairApprovalKind.APPLY_PATCH:
        require_roles(
            organization,
            OrganizationRole.OWNER,
            OrganizationRole.ADMIN,
            OrganizationRole.APPROVER,
        )
    else:
        require_roles(
            organization,
            OrganizationRole.OWNER,
            OrganizationRole.ADMIN,
        )
    try:
        get_platform_store().require_repository(
            organization.organization_id,
            payload.proposal.repository,
        )
        return record_human_approval(
            payload.proposal,
            principal=principal,
            approval_kind=payload.approval_kind,
            organization_id=organization.organization_id,
        )
    except PlatformAuthorizationError:
        raise HTTPException(
            status_code=403,
            detail="Repository is not registered to this organization.",
        ) from None
    except RepairApprovalError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except (RuntimeError, SQLAlchemyError) as exc:
        logger.error(
            "Repair approval persistence failed",
            extra={"error_category": exc.__class__.__name__},
        )
        raise HTTPException(
            status_code=503,
            detail="Repair approval storage is unavailable.",
        ) from None

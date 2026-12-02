import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.api.v1.dependencies import (
    current_organization,
    current_principal,
    require_bootstrap_identity,
    require_roles,
)
from app.integrations.github.auth import (
    get_installation_access_token,
    get_installation_metadata,
)
from app.integrations.github.client import GitHubAPIError, GitHubClient
from app.modules.platform_auth.schemas import (
    AddOrganizationMemberRequest,
    AuthenticatedPrincipal,
    CreateOrganizationRequest,
    OrganizationContext,
    OrganizationRole,
    RegisterGitHubInstallationRequest,
    RegisterGitHubRepositoryRequest,
)
from app.modules.platform_auth.store import (
    PlatformAuthorizationError,
    PlatformConflict,
    get_platform_store,
    normalize_repository_identity,
)

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/organizations", response_model=list[OrganizationContext])
def list_organizations(
    principal: AuthenticatedPrincipal = Depends(current_principal),
) -> list[OrganizationContext]:
    try:
        return get_platform_store().list_contexts(principal)
    except (RuntimeError, SQLAlchemyError) as exc:
        logger.error(
            "Organization listing failed",
            extra={"error_category": exc.__class__.__name__},
        )
        raise HTTPException(
            status_code=503,
            detail="Organization storage is unavailable.",
        ) from None


@router.post(
    "/organizations",
    response_model=OrganizationContext,
    status_code=status.HTTP_201_CREATED,
)
def create_organization(
    payload: CreateOrganizationRequest,
    principal: AuthenticatedPrincipal = Depends(current_principal),
) -> OrganizationContext:
    require_bootstrap_identity(principal)
    try:
        return get_platform_store().create_organization(payload, principal)
    except PlatformConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except (RuntimeError, SQLAlchemyError) as exc:
        logger.error(
            "Organization creation failed",
            extra={"error_category": exc.__class__.__name__},
        )
        raise HTTPException(
            status_code=503,
            detail="Organization storage is unavailable.",
        ) from None


@router.post("/organizations/{organization_id}/members", status_code=201)
def add_member(
    organization_id: uuid.UUID,
    payload: AddOrganizationMemberRequest,
    context: OrganizationContext = Depends(current_organization),
) -> dict[str, str]:
    if str(organization_id) != context.organization_id:
        raise HTTPException(status_code=403, detail="Organization mismatch.")
    require_roles(context, OrganizationRole.OWNER, OrganizationRole.ADMIN)
    try:
        get_platform_store().add_member(
            context.organization_id,
            payload.issuer,
            payload.subject,
            payload.role,
        )
    except PlatformConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except (RuntimeError, SQLAlchemyError) as exc:
        logger.error(
            "Organization membership update failed",
            extra={"error_category": exc.__class__.__name__},
        )
        raise HTTPException(
            status_code=503,
            detail="Organization storage is unavailable.",
        ) from None
    return {"status": "created"}


@router.post(
    "/organizations/{organization_id}/github-installations",
    status_code=status.HTTP_201_CREATED,
)
async def register_installation(
    organization_id: uuid.UUID,
    payload: RegisterGitHubInstallationRequest,
    context: OrganizationContext = Depends(current_organization),
) -> dict[str, str | int]:
    if str(organization_id) != context.organization_id:
        raise HTTPException(status_code=403, detail="Organization mismatch.")
    require_roles(context, OrganizationRole.OWNER, OrganizationRole.ADMIN)
    try:
        metadata = await get_installation_metadata(payload.installation_id)
        get_platform_store().register_installation(
            context.organization_id,
            payload.installation_id,
            metadata["account_id"],
            metadata["account_login"],
        )
    except PlatformAuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except PlatformConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except (RuntimeError, SQLAlchemyError) as exc:
        logger.error(
            "GitHub installation registration failed",
            extra={"error_category": exc.__class__.__name__},
        )
        raise HTTPException(
            status_code=502,
            detail="GitHub installation could not be verified or stored.",
        ) from None
    return {
        "status": "registered",
        "installation_id": payload.installation_id,
        "account_login": metadata["account_login"],
    }


@router.post(
    "/organizations/{organization_id}/repositories",
    status_code=status.HTTP_201_CREATED,
)
async def register_repository(
    organization_id: uuid.UUID,
    payload: RegisterGitHubRepositoryRequest,
    context: OrganizationContext = Depends(current_organization),
) -> dict[str, str | int]:
    if str(organization_id) != context.organization_id:
        raise HTTPException(status_code=403, detail="Organization mismatch.")
    require_roles(context, OrganizationRole.OWNER, OrganizationRole.ADMIN)
    try:
        store = get_platform_store()
        account_id, _ = store.require_installation(
            context.organization_id,
            payload.installation_id,
        )
        token_data = await get_installation_access_token(
            payload.installation_id
        )
        async with GitHubClient(access_token=token_data["token"]) as github:
            repository = await github.get_repository(
                payload.owner,
                payload.repository,
            )
        owner = repository.get("owner", {})
        owner_login = owner.get("login") if isinstance(owner, dict) else None
        repository_name = repository.get("name")
        if (
            not isinstance(repository.get("id"), int)
            or not isinstance(owner, dict)
            or owner.get("id") != account_id
            or not isinstance(owner_login, str)
            or owner_login.casefold() != payload.owner.casefold()
            or not isinstance(repository_name, str)
            or repository_name.casefold() != payload.repository.casefold()
        ):
            raise PlatformAuthorizationError(
                "GitHub repository does not belong to the registered installation account."
            )
        identity = normalize_repository_identity(
            payload.owner,
            payload.repository,
        )
        store.register_repository(
            context.organization_id,
            payload.installation_id,
            repository["id"],
            identity,
        )
    except PlatformAuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except PlatformConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except (RuntimeError, GitHubAPIError, SQLAlchemyError) as exc:
        logger.error(
            "GitHub repository registration failed",
            extra={"error_category": exc.__class__.__name__},
        )
        raise HTTPException(
            status_code=502,
            detail="GitHub repository could not be verified or stored.",
        ) from None
    return {
        "status": "registered",
        "repository_id": repository["id"],
        "repository": identity,
    }

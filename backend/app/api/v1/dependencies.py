import logging
import os
import uuid

from fastapi import Depends, Header, HTTPException
from sqlalchemy.exc import SQLAlchemyError

from app.modules.platform_auth.oidc import (
    InvalidOIDCToken,
    OIDCConfigurationError,
    validate_bearer_token,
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

logger = logging.getLogger(__name__)


def current_principal(
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> AuthenticatedPrincipal:
    try:
        return validate_bearer_token(authorization)
    except InvalidOIDCToken:
        raise HTTPException(
            status_code=401,
            detail="Bearer token is invalid or expired.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None
    except OIDCConfigurationError as exc:
        logger.error(
            "OIDC authentication unavailable",
            extra={"error_category": exc.__class__.__name__},
        )
        raise HTTPException(
            status_code=503,
            detail="OIDC authentication is not configured or available.",
        ) from None


def current_organization(
    x_organization_id: str | None = Header(
        default=None,
        alias="X-Organization-ID",
    ),
    principal: AuthenticatedPrincipal = Depends(current_principal),
) -> OrganizationContext:
    if not x_organization_id:
        raise HTTPException(
            status_code=400,
            detail="X-Organization-ID header is required.",
        )
    try:
        canonical_id = str(uuid.UUID(x_organization_id))
        return get_platform_store().get_context(canonical_id, principal)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="X-Organization-ID must be a UUID.",
        ) from None
    except PlatformAuthorizationError:
        raise HTTPException(
            status_code=403,
            detail="Organization membership is required.",
        ) from None
    except (RuntimeError, SQLAlchemyError) as exc:
        logger.error(
            "Tenant authorization unavailable",
            extra={"error_category": exc.__class__.__name__},
        )
        raise HTTPException(
            status_code=503,
            detail="Tenant authorization storage is unavailable.",
        ) from None


def require_roles(
    context: OrganizationContext,
    *roles: OrganizationRole,
) -> None:
    if context.role not in roles:
        raise HTTPException(
            status_code=403,
            detail="Organization role does not permit this operation.",
        )


def require_bootstrap_identity(principal: AuthenticatedPrincipal) -> None:
    issuer = os.getenv("PLATFORM_BOOTSTRAP_ISSUER", "").strip()
    subject = os.getenv("PLATFORM_BOOTSTRAP_SUBJECT", "").strip()
    if not issuer or not subject:
        raise HTTPException(
            status_code=503,
            detail="Platform bootstrap identity is not configured.",
        )
    if principal.issuer != issuer or principal.subject != subject:
        raise HTTPException(
            status_code=403,
            detail="Platform bootstrap identity is required.",
        )

import logging
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from sqlalchemy.exc import SQLAlchemyError

from app.api.v1.dependencies import current_organization, current_principal, require_roles
from app.modules.delivery.schemas import DeliveryJob, DeliveryRequest
from app.modules.delivery.service import (
    DeliveryJobNotFound,
    cancel_delivery_job,
    create_delivery_job,
    get_delivery_job,
)
from app.modules.delivery.store import (
    DeliveryJobConflict,
    DeliveryQuotaExceeded,
)
from app.modules.delivery.store import get_delivery_store
from app.modules.platform_auth.schemas import (
    AuthenticatedPrincipal,
    OrganizationContext,
    OrganizationRole,
)
from app.modules.platform_auth.store import (
    PlatformAuthorizationError,
    get_platform_store,
)

router = APIRouter()
logger = logging.getLogger(__name__)


@router.post("/jobs", response_model=DeliveryJob, status_code=202)
def submit_delivery_job(
    payload: DeliveryRequest,
    response: Response,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
    ),
    principal: AuthenticatedPrincipal = Depends(current_principal),
    organization: OrganizationContext = Depends(current_organization),
):
    if idempotency_key is None:
        raise HTTPException(
            status_code=400,
            detail="Idempotency-Key header is required.",
        )
    try:
        installation_id = get_platform_store().require_repository(
            organization.organization_id,
            payload.repository,
        )
    except PlatformAuthorizationError:
        raise HTTPException(
            status_code=403,
            detail="Repository is not registered to this organization.",
        ) from None
    except (RuntimeError, SQLAlchemyError) as exc:
        logger.error(
            "Delivery repository authorization failed",
            extra={"error_category": exc.__class__.__name__},
        )
        raise HTTPException(
            status_code=503,
            detail="Repository authorization storage is unavailable.",
        ) from None
    if installation_id != payload.installation_id:
        raise HTTPException(
            status_code=403,
            detail="Delivery installation does not match registered repository.",
        )
    if payload.apply_approved_patch:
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
            OrganizationRole.APPROVER,
            OrganizationRole.OPERATOR,
        )
    verification_request = payload.verification_request
    if verification_request is not None:
        verification_request = verification_request.model_copy(update={
            "organization_id": organization.organization_id,
        })
    payload = payload.model_copy(update={
        "organization_id": organization.organization_id,
        "verification_request": verification_request,
    })
    try:
        job, duplicate = create_delivery_job(
            payload,
            idempotency_key=idempotency_key,
            organization_id=organization.organization_id,
            created_by_issuer=principal.issuer,
            created_by_subject=principal.subject,
        )
        response.status_code = 200 if duplicate else 202
        return job
    except DeliveryQuotaExceeded as exc:
        raise HTTPException(
            status_code=429,
            detail="Organization delivery quota has been reached.",
        ) from exc
    except DeliveryJobConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except RuntimeError as exc:
        logger.error(
            "Delivery job creation unavailable",
            extra={"error_category": exc.__class__.__name__},
        )
        raise HTTPException(
            status_code=503,
            detail="Persistent delivery storage is unavailable.",
        ) from None
    except SQLAlchemyError:
        logger.error(
            "Delivery job persistence failed",
            extra={"error_category": "database_error"},
        )
        raise HTTPException(
            status_code=503,
            detail="Persistent delivery storage is unavailable.",
        ) from None


@router.get("/jobs/{job_id}", response_model=DeliveryJob)
def read_delivery_job(
    job_id: UUID,
    organization: OrganizationContext = Depends(current_organization),
):
    try:
        return get_delivery_job(
            job_id,
            organization_id=organization.organization_id,
        )
    except DeliveryJobNotFound:
        raise HTTPException(status_code=404, detail="Delivery job not found.")
    except RuntimeError as exc:
        logger.error(
            "Delivery job lookup unavailable",
            extra={"error_category": exc.__class__.__name__},
        )
        raise HTTPException(
            status_code=503,
            detail="Persistent delivery storage is unavailable.",
        ) from None
    except SQLAlchemyError:
        logger.error(
            "Delivery job lookup failed",
            extra={"error_category": "database_error"},
        )
        raise HTTPException(
            status_code=503,
            detail="Persistent delivery storage is unavailable.",
        ) from None


@router.get("/jobs/{job_id}/events")
def read_delivery_events(
    job_id: UUID,
    organization: OrganizationContext = Depends(current_organization),
):
    try:
        store = get_delivery_store()
        store.get(job_id, organization_id=organization.organization_id)
        return {
            "events": store.list_events(
                job_id,
                organization_id=organization.organization_id,
            )
        }
    except DeliveryJobNotFound:
        raise HTTPException(status_code=404, detail="Delivery job not found.")
    except RuntimeError as exc:
        logger.error(
            "Delivery event lookup unavailable",
            extra={"error_category": exc.__class__.__name__},
        )
        raise HTTPException(
            status_code=503,
            detail="Persistent delivery storage is unavailable.",
        ) from None
    except SQLAlchemyError:
        logger.error(
            "Delivery event lookup failed",
            extra={"error_category": "database_error"},
        )
        raise HTTPException(
            status_code=503,
            detail="Persistent delivery storage is unavailable.",
        ) from None


@router.post("/jobs/{job_id}/cancel", response_model=DeliveryJob)
def request_delivery_cancellation(
    job_id: UUID,
    organization: OrganizationContext = Depends(current_organization),
):
    require_roles(
        organization,
        OrganizationRole.OWNER,
        OrganizationRole.ADMIN,
        OrganizationRole.APPROVER,
        OrganizationRole.OPERATOR,
    )
    try:
        return cancel_delivery_job(
            job_id,
            organization_id=organization.organization_id,
        )
    except DeliveryJobNotFound:
        raise HTTPException(status_code=404, detail="Delivery job not found.")
    except RuntimeError as exc:
        logger.error(
            "Delivery cancellation unavailable",
            extra={"error_category": exc.__class__.__name__},
        )
        raise HTTPException(
            status_code=503,
            detail="Persistent delivery storage is unavailable.",
        ) from None
    except SQLAlchemyError:
        logger.error(
            "Delivery cancellation request failed",
            extra={"error_category": "database_error"},
        )
        raise HTTPException(
            status_code=503,
            detail="Persistent delivery storage is unavailable.",
        ) from None

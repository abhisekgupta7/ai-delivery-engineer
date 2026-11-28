import hmac
import logging
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Response
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.modules.delivery.schemas import DeliveryJob, DeliveryRequest
from app.modules.delivery.service import (
    DeliveryJobNotFound,
    cancel_delivery_job,
    create_delivery_job,
    get_delivery_job,
)
from app.modules.delivery.store import DeliveryJobConflict
from app.modules.delivery.store import get_delivery_store

router = APIRouter()
logger = logging.getLogger(__name__)


def _authorize(token: str | None) -> None:
    expected = settings.delivery_api_token
    if not expected:
        raise HTTPException(
            status_code=503,
            detail="Delivery API token is not configured.",
        )
    if not token or not hmac.compare_digest(token, expected):
        raise HTTPException(status_code=401, detail="Invalid delivery token.")


@router.post("/jobs", response_model=DeliveryJob, status_code=202)
def submit_delivery_job(
    payload: DeliveryRequest,
    response: Response,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
    ),
    x_delivery_token: str | None = Header(
        default=None,
        alias="X-Delivery-Token",
    ),
):
    _authorize(x_delivery_token)
    if idempotency_key is None:
        raise HTTPException(
            status_code=400,
            detail="Idempotency-Key header is required.",
        )
    try:
        job, duplicate = create_delivery_job(
            payload,
            idempotency_key=idempotency_key,
        )
        response.status_code = 200 if duplicate else 202
        return job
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
    x_delivery_token: str | None = Header(
        default=None,
        alias="X-Delivery-Token",
    ),
):
    _authorize(x_delivery_token)
    try:
        return get_delivery_job(job_id)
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
    x_delivery_token: str | None = Header(
        default=None,
        alias="X-Delivery-Token",
    ),
):
    _authorize(x_delivery_token)
    try:
        store = get_delivery_store()
        store.get(job_id)
        return {"events": store.list_events(job_id)}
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
    x_delivery_token: str | None = Header(
        default=None,
        alias="X-Delivery-Token",
    ),
):
    _authorize(x_delivery_token)
    try:
        return cancel_delivery_job(job_id)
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

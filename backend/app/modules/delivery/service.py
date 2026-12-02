import uuid

from app.modules.delivery.schemas import DeliveryJob, DeliveryRequest
from app.modules.delivery.store import (
    DeliveryJobNotFound,
    SqlAlchemyDeliveryStore,
    get_delivery_store,
)


def create_delivery_job(
    request: DeliveryRequest,
    *,
    idempotency_key: str,
    organization_id: str,
    created_by_issuer: str,
    created_by_subject: str,
    store: SqlAlchemyDeliveryStore | None = None,
) -> tuple[DeliveryJob, bool]:
    active_store = store or get_delivery_store()
    return active_store.create(
        request,
        idempotency_key,
        organization_id=organization_id,
        created_by_issuer=created_by_issuer,
        created_by_subject=created_by_subject,
    )


def get_delivery_job(
    job_id: uuid.UUID | str,
    *,
    organization_id: str,
    store: SqlAlchemyDeliveryStore | None = None,
) -> DeliveryJob:
    active_store = store or get_delivery_store()
    return active_store.get(job_id, organization_id=organization_id)


def cancel_delivery_job(
    job_id: uuid.UUID | str,
    *,
    organization_id: str,
    store: SqlAlchemyDeliveryStore | None = None,
) -> DeliveryJob:
    active_store = store or get_delivery_store()
    return active_store.request_cancel(
        job_id,
        organization_id=organization_id,
    )


__all__ = [
    "DeliveryJobNotFound",
    "cancel_delivery_job",
    "create_delivery_job",
    "get_delivery_job",
]

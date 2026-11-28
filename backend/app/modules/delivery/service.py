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
    store: SqlAlchemyDeliveryStore | None = None,
) -> tuple[DeliveryJob, bool]:
    active_store = store or get_delivery_store()
    return active_store.create(request, idempotency_key)


def get_delivery_job(
    job_id: uuid.UUID | str,
    *,
    store: SqlAlchemyDeliveryStore | None = None,
) -> DeliveryJob:
    active_store = store or get_delivery_store()
    return active_store.get(job_id)


def cancel_delivery_job(
    job_id: uuid.UUID | str,
    *,
    store: SqlAlchemyDeliveryStore | None = None,
) -> DeliveryJob:
    active_store = store or get_delivery_store()
    return active_store.request_cancel(job_id)


__all__ = [
    "DeliveryJobNotFound",
    "cancel_delivery_job",
    "create_delivery_job",
    "get_delivery_job",
]

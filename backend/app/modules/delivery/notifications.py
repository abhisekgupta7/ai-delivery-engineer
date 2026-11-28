from typing import Any, Protocol


class DeliveryNotificationSink(Protocol):
    async def send(
        self,
        payload: dict[str, Any],
        *,
        idempotency_key: str,
    ) -> None: ...


class NullDeliveryNotificationSink:
    async def send(
        self,
        payload: dict[str, Any],
        *,
        idempotency_key: str,
    ) -> None:
        del payload, idempotency_key

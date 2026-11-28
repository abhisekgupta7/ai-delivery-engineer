import os
import threading
from datetime import datetime, timedelta, timezone
from typing import Protocol

from sqlalchemy import and_, delete, or_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import GitHubWebhookDeliveryRecord


class WebhookDeliveryStore(Protocol):
    def claim(
        self,
        delivery_id: str,
        event_name: str,
        action: str,
        repository_identity: str,
        head_sha: str,
        lease_seconds: int,
    ) -> bool: ...

    def finish(
        self,
        delivery_id: str,
        status: str,
        error_category: str | None = None,
    ) -> None: ...


class InMemoryWebhookDeliveryStore:
    def __init__(self) -> None:
        self._records: dict[str, tuple[str, datetime]] = {}
        self._lock = threading.Lock()

    def claim(
        self,
        delivery_id: str,
        event_name: str,
        action: str,
        repository_identity: str,
        head_sha: str,
        lease_seconds: int,
    ) -> bool:
        del event_name, action, repository_identity, head_sha
        now = datetime.now(timezone.utc)
        with self._lock:
            existing = self._records.get(delivery_id)
            if existing is None:
                self._records[delivery_id] = ("processing", now)
                return True
            state, updated_at = existing
            stale = (
                state == "processing"
                and updated_at < now - timedelta(seconds=lease_seconds)
            )
            if state == "failed" or stale:
                self._records[delivery_id] = ("processing", now)
                return True
            return False

    def finish(
        self,
        delivery_id: str,
        status: str,
        error_category: str | None = None,
    ) -> None:
        del error_category
        if status not in {"processed", "ignored", "failed"}:
            raise ValueError(f"Invalid webhook delivery status: {status}")
        with self._lock:
            if delivery_id not in self._records:
                raise ValueError("Webhook delivery was not claimed.")
            self._records[delivery_id] = (
                status,
                datetime.now(timezone.utc),
            )


class SqlAlchemyWebhookDeliveryStore:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        *,
        retention_days: int = 30,
    ) -> None:
        self._sessions = sessions
        self._retention_days = retention_days

    def claim(
        self,
        delivery_id: str,
        event_name: str,
        action: str,
        repository_identity: str,
        head_sha: str,
        lease_seconds: int,
    ) -> bool:
        now = datetime.now(timezone.utc)
        try:
            with self._sessions.begin() as session:
                session.add(GitHubWebhookDeliveryRecord(
                    delivery_id=delivery_id,
                    event_name=event_name,
                    action=action,
                    status="processing",
                    attempts=1,
                    repository_identity=repository_identity,
                    head_sha=head_sha,
                    received_at=now,
                    updated_at=now,
                ))
                session.flush()
                session.execute(
                    delete(GitHubWebhookDeliveryRecord).where(
                        GitHubWebhookDeliveryRecord.received_at
                        < now - timedelta(days=self._retention_days),
                        GitHubWebhookDeliveryRecord.status.in_(
                            ("processed", "ignored", "failed")
                        ),
                    )
                )
            return True
        except IntegrityError:
            pass

        stale_before = now - timedelta(seconds=lease_seconds)
        with self._sessions.begin() as session:
            result = session.execute(
                update(GitHubWebhookDeliveryRecord)
                .where(
                    GitHubWebhookDeliveryRecord.delivery_id == delivery_id,
                    or_(
                        GitHubWebhookDeliveryRecord.status == "failed",
                        and_(
                            GitHubWebhookDeliveryRecord.status == "processing",
                            GitHubWebhookDeliveryRecord.updated_at
                            < stale_before,
                        ),
                    ),
                )
                .values(
                    status="processing",
                    attempts=GitHubWebhookDeliveryRecord.attempts + 1,
                    updated_at=now,
                    last_error_category=None,
                )
            )
        return result.rowcount == 1

    def finish(
        self,
        delivery_id: str,
        status: str,
        error_category: str | None = None,
    ) -> None:
        if status not in {"processed", "ignored", "failed"}:
            raise ValueError(f"Invalid webhook delivery status: {status}")
        with self._sessions.begin() as session:
            result = session.execute(
                update(GitHubWebhookDeliveryRecord)
                .where(
                    GitHubWebhookDeliveryRecord.delivery_id == delivery_id,
                    GitHubWebhookDeliveryRecord.status == "processing",
                )
                .values(
                    status=status,
                    updated_at=datetime.now(timezone.utc),
                    last_error_category=error_category,
                )
            )
            if result.rowcount != 1:
                raise ValueError(
                    "Webhook delivery is missing or no longer processing."
                )


_default_store: SqlAlchemyWebhookDeliveryStore | None = None


def get_webhook_delivery_store() -> SqlAlchemyWebhookDeliveryStore:
    global _default_store
    if _default_store is not None:
        return _default_store

    database_url = os.getenv("REPOSITORY_INTELLIGENCE_DATABASE_URL")
    if not database_url:
        raise RuntimeError(
            "CI webhook processing requires "
            "REPOSITORY_INTELLIGENCE_DATABASE_URL."
        )

    from sqlalchemy import create_engine

    engine = create_engine(database_url, pool_pre_ping=True)
    _default_store = SqlAlchemyWebhookDeliveryStore(sessionmaker(engine))
    return _default_store

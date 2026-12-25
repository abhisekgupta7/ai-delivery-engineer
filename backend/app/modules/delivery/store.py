import hashlib
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import (
    DeliveryJobEventRecord,
    DeliveryJobRecord,
    DeliveryNotificationRecord,
    DeliveryWorkerSlotRecord,
    PlatformOrganizationRecord,
)
from app.modules.ci.redaction import redact_secrets
from app.modules.delivery.schemas import (
    DeliveryJob,
    DeliveryJobSummary,
    DeliveryReport,
    DeliveryRequest,
    DeliveryStatus,
    SpecialistOutcome,
    SpecialistStatus,
)


class DeliveryJobConflict(RuntimeError):
    pass


class DeliveryJobNotFound(RuntimeError):
    pass


class DeliveryQuotaExceeded(RuntimeError):
    pass


def _redact_json(value: Any) -> Any:
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, list):
        return [_redact_json(item) for item in value]
    if isinstance(value, dict):
        return {
            redact_secrets(str(key)): _redact_json(item)
            for key, item in value.items()
        }
    return value


def _job_model(record: DeliveryJobRecord) -> DeliveryJob:
    return DeliveryJob(
        job_id=record.job_id,
        idempotency_key=record.idempotency_key,
        request_digest=record.request_digest,
        status=record.status,
        attempts=record.attempts,
        cancel_requested=record.cancel_requested,
        report=(
            DeliveryReport.model_validate(record.report)
            if record.report is not None
            else None
        ),
        last_error_category=record.last_error_category,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _job_summary(record: DeliveryJobRecord) -> DeliveryJobSummary:
    request = record.request
    report = record.report or {}
    return DeliveryJobSummary(
        job_id=record.job_id,
        status=record.status,
        repository=f"{request['owner']}/{request['repo']}",
        pull_number=request.get("pull_number"),
        target_ref=request.get("target_ref"),
        source_commit_sha=record.source_commit_sha,
        trigger="ci_failure" if request.get("ci_event") else "pull_request",
        findings=sum(
            len((report.get(name) or {}).get("findings", []))
            for name in ("review_report", "ci_report")
        ),
        has_proposed_fix=report.get("patch_proposal") is not None,
        created_at=record.created_at,
    )


class SqlAlchemyDeliveryStore:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    @staticmethod
    def request_digest(request: DeliveryRequest) -> str:
        payload = request.model_dump(
            mode="json",
            exclude={"delivery_id"},
        )
        canonical = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    def create(
        self,
        request: DeliveryRequest,
        idempotency_key: str,
        *,
        organization_id: str,
        created_by_issuer: str,
        created_by_subject: str,
    ) -> tuple[DeliveryJob, bool]:
        if not 8 <= len(idempotency_key) <= 200:
            raise ValueError("Idempotency key length must be 8-200 characters.")
        key_digest = hashlib.sha256(
            f"{organization_id}:{idempotency_key}".encode("utf-8")
        ).hexdigest()
        request_digest = self.request_digest(request)
        event_delivery_id = (
            request.ci_event.delivery_id
            if request.ci_event is not None
            else None
        )
        now = datetime.now(timezone.utc)
        job_id = str(request.delivery_id)
        try:
            with self._sessions.begin() as session:
                organization = session.scalar(
                    select(PlatformOrganizationRecord)
                    .where(
                        PlatformOrganizationRecord.organization_id
                        == organization_id
                    )
                    .with_for_update()
                )
                if organization is None:
                    raise DeliveryJobNotFound(
                        "Organization was not found."
                    )
                existing = session.scalar(
                    select(DeliveryJobRecord).where(
                        DeliveryJobRecord.organization_id == organization_id,
                        or_(
                            DeliveryJobRecord.idempotency_key == key_digest,
                            and_(
                                event_delivery_id is not None,
                                DeliveryJobRecord.source_event_delivery_id
                                == event_delivery_id,
                            ),
                        ),
                    )
                )
                if existing is not None:
                    if existing.request_digest != request_digest:
                        raise DeliveryJobConflict(
                            "Idempotency key or source event is bound to another "
                            "delivery request."
                        )
                    return _job_model(existing), True
                day_start = now.replace(
                    hour=0,
                    minute=0,
                    second=0,
                    microsecond=0,
                )
                daily_count = session.scalar(
                    select(func.count(DeliveryJobRecord.job_id)).where(
                        DeliveryJobRecord.organization_id == organization_id,
                        DeliveryJobRecord.created_at >= day_start,
                    )
                ) or 0
                if daily_count >= organization.daily_job_limit:
                    raise DeliveryQuotaExceeded(
                        "Organization daily delivery-job limit has been reached."
                    )
                record = DeliveryJobRecord(
                    job_id=job_id,
                    organization_id=organization_id,
                    created_by_issuer=created_by_issuer,
                    created_by_subject=created_by_subject,
                    idempotency_key=key_digest,
                    source_event_delivery_id=event_delivery_id,
                    request_digest=request_digest,
                    repository_identity=request.repository.casefold(),
                    source_commit_sha=request.source_commit_sha,
                    request=_redact_json(request.model_dump(mode="json")),
                    status=DeliveryStatus.PENDING.value,
                    attempts=0,
                    cancel_requested=False,
                    available_at=now,
                    created_at=now,
                    updated_at=now,
                )
                session.add(record)
                session.flush()
                self._event(
                    session,
                    job_id,
                    "queued",
                    {"source_commit_sha": request.source_commit_sha},
                )
        except IntegrityError:
            with self._sessions() as session:
                record = session.scalar(
                    select(DeliveryJobRecord).where(
                        or_(
                            and_(
                                DeliveryJobRecord.organization_id
                                == organization_id,
                                DeliveryJobRecord.idempotency_key == key_digest,
                            ),
                            and_(
                                event_delivery_id is not None,
                                DeliveryJobRecord.organization_id
                                == organization_id,
                                DeliveryJobRecord.source_event_delivery_id
                                == event_delivery_id,
                            ),
                        )
                    )
                )
                if record is None:
                    raise DeliveryJobConflict(
                        "Delivery job could not be claimed."
                    ) from None
                if record.request_digest != request_digest:
                    raise DeliveryJobConflict(
                        "Idempotency key or source event is bound to another "
                        "delivery request."
                    ) from None
                return _job_model(record), True
        with self._sessions() as session:
            record = session.get(DeliveryJobRecord, job_id)
            if record is None:
                raise DeliveryJobConflict(
                    "Delivery job was not persisted."
                )
            return _job_model(record), False

    def get(
        self,
        job_id: uuid.UUID | str,
        *,
        organization_id: str | None = None,
    ) -> DeliveryJob:
        with self._sessions() as session:
            record = session.scalar(
                select(DeliveryJobRecord).where(
                    DeliveryJobRecord.job_id == str(job_id),
                    *(
                        [DeliveryJobRecord.organization_id == organization_id]
                        if organization_id is not None
                        else []
                    ),
                )
            )
            if record is None:
                raise DeliveryJobNotFound("Delivery job was not found.")
            return _job_model(record)

    def list_recent(
        self,
        *,
        organization_id: str,
        limit: int,
    ) -> list[DeliveryJobSummary]:
        with self._sessions() as session:
            records = session.scalars(
                select(DeliveryJobRecord)
                .where(DeliveryJobRecord.organization_id == organization_id)
                .order_by(DeliveryJobRecord.created_at.desc())
                .limit(limit)
            )
            return [_job_summary(record) for record in records]

    def claim_next(
        self,
        worker_id: str,
        *,
        lease_seconds: int,
        max_attempts: int,
    ) -> dict[str, Any] | None:
        now = datetime.now(timezone.utc)
        expired_lease = and_(
            DeliveryJobRecord.status == DeliveryStatus.RUNNING.value,
            DeliveryJobRecord.lease_expires_at < now,
        )
        expired_cancellation = and_(
            DeliveryJobRecord.status
            == DeliveryStatus.CANCEL_REQUESTED.value,
            DeliveryJobRecord.lease_expires_at < now,
        )
        pending_job = and_(
            DeliveryJobRecord.status == DeliveryStatus.PENDING.value,
            DeliveryJobRecord.attempts < max_attempts,
            DeliveryJobRecord.available_at <= now,
        )
        claimable = and_(
            or_(pending_job, expired_lease, expired_cancellation),
            or_(
                DeliveryJobRecord.cancel_requested.is_(False),
                expired_cancellation,
            ),
        )
        with self._sessions.begin() as session:
            candidates = session.scalars(
                select(DeliveryJobRecord)
                .where(claimable)
                .order_by(
                    DeliveryJobRecord.available_at,
                    DeliveryJobRecord.created_at,
                )
                .limit(100)
                .with_for_update(skip_locked=True)
            ).all()
            for record in candidates:
                organization = session.scalar(
                    select(PlatformOrganizationRecord)
                    .where(
                        PlatformOrganizationRecord.organization_id
                        == record.organization_id,
                    )
                    .with_for_update()
                )
                if organization is None:
                    continue
                active_count = session.scalar(
                    select(func.count(DeliveryJobRecord.job_id)).where(
                        DeliveryJobRecord.organization_id
                        == record.organization_id,
                        DeliveryJobRecord.status.in_([
                            DeliveryStatus.RUNNING.value,
                            DeliveryStatus.CANCEL_REQUESTED.value,
                        ]),
                        DeliveryJobRecord.lease_expires_at >= now,
                    )
                ) or 0
                if active_count >= organization.max_concurrent_jobs:
                    continue
                if record.status == DeliveryStatus.CANCEL_REQUESTED.value:
                    self._mark_cancelled_after_lease_expiry(
                        session,
                        record,
                        now,
                    )
                    continue
                if (
                    record.status == DeliveryStatus.RUNNING.value
                    and record.attempts >= max_attempts
                ):
                    self._mark_lease_exhausted(session, record, now)
                    continue
                prior_status = record.status
                result = session.execute(
                    update(DeliveryJobRecord)
                    .where(
                        DeliveryJobRecord.job_id == record.job_id,
                        DeliveryJobRecord.status == prior_status,
                        claimable,
                    )
                    .values(
                        status=DeliveryStatus.RUNNING.value,
                        attempts=DeliveryJobRecord.attempts + 1,
                        worker_id=worker_id,
                        lease_expires_at=now + timedelta(
                            seconds=lease_seconds
                        ),
                        updated_at=now,
                    )
                    .execution_options(synchronize_session=False)
                )
                if result.rowcount != 1:
                    continue
                record = session.get(DeliveryJobRecord, record.job_id)
                if record is None:
                    continue
                session.refresh(record)
                self._event(
                    session,
                    record.job_id,
                    "recovered" if prior_status == "running" else "started",
                    {"attempt": record.attempts, "worker_id": worker_id},
                )
                return {
                    "job": _job_model(record),
                    "request": DeliveryRequest.model_validate(record.request),
                }
            return None

    def _mark_cancelled_after_lease_expiry(
        self,
        session: Session,
        record: DeliveryJobRecord,
        now: datetime,
    ) -> None:
        request = DeliveryRequest.model_validate(record.request)
        outcome = SpecialistOutcome(
            status=SpecialistStatus.CANCELLED,
            attempts=record.attempts,
            error_category="cancelled",
            message="Delivery orchestration was cancelled.",
        )
        report = DeliveryReport(
            delivery_id=request.delivery_id,
            repository=request.repository,
            source_commit_sha=request.source_commit_sha,
            status=DeliveryStatus.CANCELLED,
            created_at=record.created_at,
            completed_at=now,
            outcomes={"orchestrator": outcome},
        )
        record.status = DeliveryStatus.CANCELLED.value
        record.report = report.model_dump(mode="json")
        record.worker_id = None
        record.lease_expires_at = None
        record.updated_at = now
        self._event(
            session,
            record.job_id,
            "cancelled",
            {
                "reason": "worker_lease_expired_after_cancellation",
                "attempt": record.attempts,
            },
        )
        session.add(DeliveryNotificationRecord(
            notification_id=str(uuid.uuid4()),
            job_id=record.job_id,
            notification_kind=DeliveryStatus.CANCELLED.value,
            status="pending",
            attempts=0,
            payload={
                "job_id": record.job_id,
                "repository": record.repository_identity,
                "source_commit_sha": record.source_commit_sha,
                "status": DeliveryStatus.CANCELLED.value,
                "required_approvals": [],
            },
            available_at=now,
            created_at=now,
            updated_at=now,
        ))

    def acquire_worker_slot(
        self,
        owner: str,
        *,
        concurrency_limit: int,
        lease_seconds: int,
    ) -> int | None:
        if not 1 <= concurrency_limit <= 32:
            raise ValueError("Concurrency limit must be between 1 and 32.")
        now = datetime.now(timezone.utc)
        with self._sessions.begin() as session:
            slot = session.scalar(
                select(DeliveryWorkerSlotRecord)
                .where(
                    DeliveryWorkerSlotRecord.slot_id < concurrency_limit,
                    or_(
                        DeliveryWorkerSlotRecord.lease_owner.is_(None),
                        DeliveryWorkerSlotRecord.lease_expires_at < now,
                    ),
                )
                .order_by(DeliveryWorkerSlotRecord.slot_id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if slot is None:
                return None
            slot.lease_owner = owner
            slot.lease_expires_at = now + timedelta(seconds=lease_seconds)
            slot.updated_at = now
            return slot.slot_id

    def release_worker_slot(self, slot_id: int, owner: str) -> bool:
        now = datetime.now(timezone.utc)
        with self._sessions.begin() as session:
            result = session.execute(
                update(DeliveryWorkerSlotRecord)
                .where(
                    DeliveryWorkerSlotRecord.slot_id == slot_id,
                    DeliveryWorkerSlotRecord.lease_owner == owner,
                )
                .values(
                    lease_owner=None,
                    lease_expires_at=None,
                    updated_at=now,
                )
                .execution_options(synchronize_session=False)
            )
            return result.rowcount == 1

    def _mark_lease_exhausted(
        self,
        session: Session,
        record: DeliveryJobRecord,
        now: datetime,
    ) -> None:
        request = DeliveryRequest.model_validate(record.request)
        failure = SpecialistOutcome(
            status=SpecialistStatus.FAILED,
            attempts=record.attempts,
            error_category="worker_lease_expired",
            message="Worker lease expired after the retry limit.",
        )
        report = DeliveryReport(
            delivery_id=request.delivery_id,
            repository=request.repository,
            source_commit_sha=request.source_commit_sha,
            status=DeliveryStatus.FAILED,
            created_at=record.created_at,
            completed_at=now,
            outcomes={"orchestrator": failure},
            failure_details=[failure],
        )
        record.status = DeliveryStatus.FAILED.value
        record.report = report.model_dump(mode="json")
        record.last_error_category = "worker_lease_expired"
        record.worker_id = None
        record.lease_expires_at = None
        record.updated_at = now
        self._event(
            session,
            record.job_id,
            "failed",
            {
                "error_category": "worker_lease_expired",
                "attempt": record.attempts,
            },
        )
        session.add(DeliveryNotificationRecord(
            notification_id=str(uuid.uuid4()),
            job_id=record.job_id,
            notification_kind=DeliveryStatus.FAILED.value,
            status="pending",
            attempts=0,
            payload={
                "job_id": record.job_id,
                "repository": record.repository_identity,
                "source_commit_sha": record.source_commit_sha,
                "status": DeliveryStatus.FAILED.value,
                "required_approvals": [],
            },
            available_at=now,
            created_at=now,
            updated_at=now,
        ))

    def is_cancel_requested(self, job_id: str) -> bool:
        with self._sessions() as session:
            record = session.get(DeliveryJobRecord, job_id)
            return record is None or record.cancel_requested

    def request_cancel(
        self,
        job_id: uuid.UUID | str,
        *,
        organization_id: str | None = None,
    ) -> DeliveryJob:
        now = datetime.now(timezone.utc)
        identifier = str(job_id)
        with self._sessions.begin() as session:
            record = session.scalar(
                select(DeliveryJobRecord).where(
                    DeliveryJobRecord.job_id == identifier,
                    *(
                        [DeliveryJobRecord.organization_id == organization_id]
                        if organization_id is not None
                        else []
                    ),
                )
            )
            if record is None:
                raise DeliveryJobNotFound("Delivery job was not found.")
            if record.status in {
                DeliveryStatus.COMPLETED.value,
                DeliveryStatus.PARTIAL.value,
                DeliveryStatus.FAILED.value,
                DeliveryStatus.TIMED_OUT.value,
                DeliveryStatus.CANCELLED.value,
            }:
                return _job_model(record)
            if record.status == DeliveryStatus.RUNNING.value:
                record.status = DeliveryStatus.CANCEL_REQUESTED.value
                record.cancel_requested = True
                event_type = "cancellation_requested"
            elif record.status == DeliveryStatus.CANCEL_REQUESTED.value:
                return _job_model(record)
            else:
                record.status = DeliveryStatus.CANCELLED.value
                record.cancel_requested = True
                record.worker_id = None
                record.lease_expires_at = None
                event_type = "cancelled"
                request = DeliveryRequest.model_validate(record.request)
                cancellation = SpecialistOutcome(
                    status=SpecialistStatus.CANCELLED,
                    attempts=record.attempts,
                    error_category="cancelled",
                    message="Delivery orchestration was cancelled.",
                )
                report = DeliveryReport(
                    delivery_id=request.delivery_id,
                    repository=request.repository,
                    source_commit_sha=request.source_commit_sha,
                    status=DeliveryStatus.CANCELLED,
                    created_at=record.created_at,
                    completed_at=now,
                    outcomes={"orchestrator": cancellation},
                )
                record.report = report.model_dump(mode="json")
                session.add(DeliveryNotificationRecord(
                    notification_id=str(uuid.uuid4()),
                    job_id=identifier,
                    notification_kind=DeliveryStatus.CANCELLED.value,
                    status="pending",
                    attempts=0,
                    payload={
                        "job_id": identifier,
                        "repository": record.repository_identity,
                        "source_commit_sha": record.source_commit_sha,
                        "status": DeliveryStatus.CANCELLED.value,
                        "required_approvals": [],
                    },
                    available_at=now,
                    created_at=now,
                    updated_at=now,
                ))
            record.updated_at = now
            self._event(session, identifier, event_type, {})
        return self.get(identifier, organization_id=organization_id)

    def complete(
        self,
        job_id: str,
        report: DeliveryReport,
        *,
        worker_id: str,
    ) -> DeliveryReport:
        now = datetime.now(timezone.utc)
        payload = _redact_json(report.model_dump(mode="json"))
        safe_report = DeliveryReport.model_validate(payload)
        with self._sessions.begin() as session:
            record = session.get(DeliveryJobRecord, job_id)
            if (
                record is None
                or record.worker_id != worker_id
                or record.status
                not in {
                    DeliveryStatus.RUNNING.value,
                    DeliveryStatus.CANCEL_REQUESTED.value,
                }
            ):
                raise DeliveryJobConflict(
                    "Worker does not own the active delivery lease."
                )
            if record.cancel_requested:
                safe_report = safe_report.model_copy(update={
                    "status": DeliveryStatus.CANCELLED,
                    "completed_at": now,
                })
                payload = safe_report.model_dump(mode="json")
                final_status = DeliveryStatus.CANCELLED.value
            else:
                final_status = safe_report.status.value
            record.status = final_status
            record.report = payload
            record.worker_id = None
            record.lease_expires_at = None
            record.updated_at = now
            self._event(
                session,
                job_id,
                "finished",
                {
                    "status": final_status,
                    "source_commit_sha": record.source_commit_sha,
                },
            )
            for specialist, outcome in safe_report.outcomes.items():
                self._event(
                    session,
                    job_id,
                    "specialist_finished",
                    _redact_json({
                        "specialist": specialist,
                        "status": outcome.status.value,
                        "error_category": outcome.error_category,
                        "message": outcome.message,
                    }),
                )
            notification_id = str(uuid.uuid4())
            session.add(DeliveryNotificationRecord(
                notification_id=notification_id,
                job_id=job_id,
                notification_kind=final_status,
                status="pending",
                attempts=0,
                payload={
                    "job_id": job_id,
                    "repository": record.repository_identity,
                    "source_commit_sha": record.source_commit_sha,
                    "status": final_status,
                    "required_approvals": safe_report.required_approvals,
                },
                available_at=now,
                created_at=now,
                updated_at=now,
            ))
        return safe_report

    def retry_or_fail(
        self,
        job_id: str,
        *,
        worker_id: str,
        error_category: str,
        max_attempts: int,
    ) -> DeliveryStatus:
        now = datetime.now(timezone.utc)
        with self._sessions.begin() as session:
            record = session.get(DeliveryJobRecord, job_id)
            if record is None or record.worker_id != worker_id:
                raise DeliveryJobConflict(
                    "Worker does not own the active delivery lease."
                )
            if record.cancel_requested:
                status = DeliveryStatus.CANCELLED
                record.status = status.value
                event_type = "cancelled"
                request = DeliveryRequest.model_validate(record.request)
                cancellation = SpecialistOutcome(
                    status=SpecialistStatus.CANCELLED,
                    attempts=record.attempts,
                    error_category="cancelled",
                    message="Delivery orchestration was cancelled.",
                )
                report = DeliveryReport(
                    delivery_id=request.delivery_id,
                    repository=request.repository,
                    source_commit_sha=request.source_commit_sha,
                    status=status,
                    created_at=record.created_at,
                    completed_at=now,
                    outcomes={"orchestrator": cancellation},
                )
                record.report = report.model_dump(mode="json")
                session.add(DeliveryNotificationRecord(
                    notification_id=str(uuid.uuid4()),
                    job_id=job_id,
                    notification_kind=status.value,
                    status="pending",
                    attempts=0,
                    payload={
                        "job_id": job_id,
                        "repository": record.repository_identity,
                        "source_commit_sha": record.source_commit_sha,
                        "status": status.value,
                        "required_approvals": [],
                    },
                    available_at=now,
                    created_at=now,
                    updated_at=now,
                ))
            elif record.attempts < max_attempts:
                status = DeliveryStatus.PENDING
                record.status = status.value
                record.available_at = now + timedelta(
                    seconds=min(60, 2 ** record.attempts)
                )
                event_type = "retry_scheduled"
            else:
                status = DeliveryStatus.FAILED
                record.status = status.value
                event_type = "failed"
            record.last_error_category = error_category[:120]
            record.worker_id = None
            record.lease_expires_at = None
            record.updated_at = now
            if status == DeliveryStatus.FAILED:
                request = DeliveryRequest.model_validate(record.request)
                failure = SpecialistOutcome(
                    status=SpecialistStatus.FAILED,
                    attempts=record.attempts,
                    error_category=error_category[:120],
                    message="Orchestration could not complete after retries.",
                )
                report = DeliveryReport(
                    delivery_id=request.delivery_id,
                    repository=request.repository,
                    source_commit_sha=request.source_commit_sha,
                    status=DeliveryStatus.FAILED,
                    created_at=record.created_at,
                    completed_at=now,
                    outcomes={"orchestrator": failure},
                    failure_details=[failure],
                )
                record.report = report.model_dump(mode="json")
                session.add(DeliveryNotificationRecord(
                    notification_id=str(uuid.uuid4()),
                    job_id=job_id,
                    notification_kind=status.value,
                    status="pending",
                    attempts=0,
                    payload={
                        "job_id": job_id,
                        "repository": record.repository_identity,
                        "source_commit_sha": record.source_commit_sha,
                        "status": status.value,
                        "required_approvals": [],
                    },
                    available_at=now,
                    created_at=now,
                    updated_at=now,
                ))
            self._event(
                session,
                job_id,
                event_type,
                {
                    "error_category": error_category[:120],
                    "attempt": record.attempts,
                },
            )
        return status

    def claim_notification(
        self,
        *,
        lease_seconds: int,
        max_attempts: int,
    ) -> dict[str, Any] | None:
        now = datetime.now(timezone.utc)
        stale = now - timedelta(seconds=lease_seconds)
        with self._sessions.begin() as session:
            record = session.scalar(
                select(DeliveryNotificationRecord)
                .where(
                    DeliveryNotificationRecord.attempts < max_attempts,
                    DeliveryNotificationRecord.available_at <= now,
                    or_(
                        DeliveryNotificationRecord.status == "pending",
                        and_(
                            DeliveryNotificationRecord.status == "sending",
                            DeliveryNotificationRecord.updated_at < stale,
                        ),
                    ),
                )
                .order_by(DeliveryNotificationRecord.created_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if record is None:
                return None
            record.status = "sending"
            record.attempts += 1
            record.updated_at = now
            return {
                "notification_id": record.notification_id,
                "attempts": record.attempts,
                "payload": record.payload,
            }

    def skip_pending_notifications(self) -> int:
        now = datetime.now(timezone.utc)
        skipped = 0
        with self._sessions.begin() as session:
            records = session.scalars(
                select(DeliveryNotificationRecord).where(
                    DeliveryNotificationRecord.status == "pending",
                )
            ).all()
            for record in records:
                record.status = "skipped"
                record.updated_at = now
                job = session.get(DeliveryJobRecord, record.job_id)
                if job is not None:
                    if job.report is not None:
                        report = dict(job.report)
                        report["notification_status"] = "skipped"
                        job.report = report
                    job.updated_at = now
                    self._event(
                        session,
                        job.job_id,
                        "notifications_skipped",
                        {"reason": "no_notification_provider"},
                    )
                skipped += 1
        return skipped

    def finish_notification(
        self,
        notification_id: str,
        *,
        success: bool,
        error_category: str | None = None,
        max_attempts: int = 5,
    ) -> None:
        now = datetime.now(timezone.utc)
        with self._sessions.begin() as session:
            record = session.get(
                DeliveryNotificationRecord,
                notification_id,
            )
            if record is None or record.status != "sending":
                raise DeliveryJobConflict(
                    "Notification is not claimed by a worker."
                )
            if success:
                record.status = "sent"
                record.last_error_category = None
            elif record.attempts < max_attempts:
                record.status = "pending"
                record.available_at = now + timedelta(
                    seconds=min(300, 2 ** record.attempts)
                )
                record.last_error_category = (
                    error_category[:120] if error_category else "notify_error"
                )
            else:
                record.status = "failed"
                record.last_error_category = (
                    error_category[:120] if error_category else "notify_error"
                )
            record.updated_at = now
            job = session.get(DeliveryJobRecord, record.job_id)
            if job is not None and job.report is not None:
                report = dict(job.report)
                report["notification_status"] = record.status
                job.report = report
                job.updated_at = now

    def list_events(
        self,
        job_id: uuid.UUID | str,
        *,
        organization_id: str | None = None,
    ) -> list[dict[str, Any]]:
        with self._sessions() as session:
            rows = session.scalars(
                select(DeliveryJobEventRecord)
                .join(
                    DeliveryJobRecord,
                    DeliveryJobRecord.job_id == DeliveryJobEventRecord.job_id,
                )
                .where(
                    DeliveryJobEventRecord.job_id == str(job_id),
                    *(
                        [DeliveryJobRecord.organization_id == organization_id]
                        if organization_id is not None
                        else []
                    ),
                )
                .order_by(DeliveryJobEventRecord.event_id)
            ).all()
            return [
                {
                    "event_type": row.event_type,
                    "details": row.details,
                    "created_at": row.created_at.isoformat(),
                }
                for row in rows
            ]

    def operational_metrics(self) -> dict[str, int | float]:
        now = datetime.now(timezone.utc)
        with self._sessions() as session:
            pending = session.scalar(
                select(func.count(DeliveryJobRecord.job_id)).where(
                    DeliveryJobRecord.status == DeliveryStatus.PENDING.value,
                    DeliveryJobRecord.organization_id.is_not(None),
                )
            ) or 0
            active = session.scalar(
                select(func.count(DeliveryJobRecord.job_id)).where(
                    DeliveryJobRecord.status.in_([
                        DeliveryStatus.RUNNING.value,
                        DeliveryStatus.CANCEL_REQUESTED.value,
                    ]),
                    DeliveryJobRecord.lease_expires_at >= now,
                    DeliveryJobRecord.organization_id.is_not(None),
                )
            ) or 0
            failed = session.scalar(
                select(func.count(DeliveryJobRecord.job_id)).where(
                    DeliveryJobRecord.status == DeliveryStatus.FAILED.value,
                    DeliveryJobRecord.updated_at
                    >= now - timedelta(hours=24),
                    DeliveryJobRecord.organization_id.is_not(None),
                )
            ) or 0
            oldest_pending = session.scalar(
                select(func.min(DeliveryJobRecord.created_at)).where(
                    DeliveryJobRecord.status == DeliveryStatus.PENDING.value,
                    DeliveryJobRecord.organization_id.is_not(None),
                )
            )
        if oldest_pending is None:
            oldest_pending_seconds = 0.0
        else:
            if oldest_pending.tzinfo is None:
                oldest_pending = oldest_pending.replace(tzinfo=timezone.utc)
            oldest_pending_seconds = max(
                0.0,
                (now - oldest_pending).total_seconds(),
            )
        return {
            "queue_depth": int(pending),
            "active_leases": int(active),
            "failures_24h": int(failed),
            "oldest_pending_seconds": oldest_pending_seconds,
        }

    @staticmethod
    def _event(
        session: Session,
        job_id: str,
        event_type: str,
        details: dict[str, Any],
    ) -> None:
        session.add(DeliveryJobEventRecord(
            job_id=job_id,
            event_type=event_type,
            details=details,
        ))


_default_store: SqlAlchemyDeliveryStore | None = None


def get_delivery_store() -> SqlAlchemyDeliveryStore:
    global _default_store
    if _default_store is not None:
        return _default_store
    database_url = os.getenv("REPOSITORY_INTELLIGENCE_DATABASE_URL")
    if not database_url:
        raise RuntimeError(
            "Delivery orchestration requires "
            "REPOSITORY_INTELLIGENCE_DATABASE_URL."
        )
    from sqlalchemy import create_engine

    engine = create_engine(database_url, pool_pre_ping=True)
    _default_store = SqlAlchemyDeliveryStore(sessionmaker(engine))
    return _default_store

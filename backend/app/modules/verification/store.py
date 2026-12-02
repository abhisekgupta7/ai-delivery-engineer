import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import RepairApprovalRecord, VerificationRunRecord
from app.modules.ci.redaction import redact_secrets
from app.modules.repairs.schemas import PatchProposal, RepairApprovalKind
from app.modules.verification.schemas import (
    VerificationReport,
    VerificationRequest,
    VerificationStatus,
)


class VerificationRunConflict(RuntimeError):
    pass


class VerificationRunInProgress(RuntimeError):
    pass


class VerificationApprovalError(RuntimeError):
    pass


def _redact_json_values(value: Any) -> Any:
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, list):
        return [_redact_json_values(item) for item in value]
    if isinstance(value, dict):
        return {
            redact_secrets(str(key)): _redact_json_values(item)
            for key, item in value.items()
        }
    return value


class SqlAlchemyVerificationStore:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    @staticmethod
    def request_digest(request: VerificationRequest) -> str:
        payload = request.model_dump(
            mode="json",
            exclude={"verification_id"},
        )
        canonical = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    def begin(
        self,
        request: VerificationRequest,
    ) -> VerificationReport | None:
        if request.organization_id is None:
            raise VerificationApprovalError(
                "Verification requires an authenticated organization."
            )
        request_digest = self.request_digest(request)
        verification_id = str(request.verification_id)
        try:
            with self._sessions.begin() as session:
                record = session.get(VerificationRunRecord, verification_id)
                if record is not None:
                    self._validate_existing(
                        record,
                        request_digest,
                        request.proposal.patch_digest,
                        request.organization_id,
                    )
                    if record.report is not None:
                        return VerificationReport.model_validate(
                            record.report
                        )
                    raise VerificationRunInProgress(
                        "Verification run is already in progress."
                    )
                session.add(VerificationRunRecord(
                    verification_id=verification_id,
                    organization_id=request.organization_id,
                    request_digest=request_digest,
                    proposal_digest=request.proposal.patch_digest,
                    status=VerificationStatus.RUNNING.value,
                    report=None,
                    created_at=datetime.now(timezone.utc),
                    updated_at=datetime.now(timezone.utc),
                ))
                session.flush()
        except IntegrityError:
            with self._sessions() as session:
                record = session.get(VerificationRunRecord, verification_id)
                if record is None:
                    raise VerificationRunConflict(
                        "Verification run could not be claimed."
                    ) from None
                self._validate_existing(
                    record,
                    request_digest,
                    request.proposal.patch_digest,
                    request.organization_id,
                )
                if record.report is not None:
                    return VerificationReport.model_validate(record.report)
                raise VerificationRunInProgress(
                    "Verification run is already in progress."
                ) from None
        return None

    def require_approval(
        self,
        approval_id: str,
        proposal: PatchProposal,
        approval_kind: RepairApprovalKind,
        *,
        organization_id: str,
    ) -> None:
        with self._sessions() as session:
            record = session.get(RepairApprovalRecord, approval_id)
        if (
            record is None
            or record.proposal_digest != proposal.patch_digest
            or record.approval_kind != approval_kind.value
            or record.organization_id != organization_id
            or record.repository_identity
            != proposal.repository.strip().casefold()
            or record.base_commit_sha != proposal.base_commit_sha
        ):
            raise VerificationApprovalError(
                "A matching persisted patch approval is required."
            )

    def complete(
        self,
        report: VerificationReport,
        *,
        organization_id: str,
    ) -> VerificationReport:
        report_data = report.model_dump(mode="json")
        sanitized = _redact_json_values(report_data)
        safe_report = VerificationReport.model_validate(sanitized)
        with self._sessions.begin() as session:
            record = session.get(
                VerificationRunRecord,
                str(report.verification_id),
            )
            if record is None:
                raise VerificationRunConflict(
                    "Verification run was not claimed."
                )
            if record.proposal_digest != report.proposal_digest:
                raise VerificationRunConflict(
                    "Verification report does not match the claimed proposal."
                )
            if record.organization_id != organization_id:
                raise VerificationRunConflict(
                    "Verification run belongs to another organization."
                )
            record.status = safe_report.status.value
            record.report = safe_report.model_dump(mode="json")
            record.updated_at = datetime.now(timezone.utc)
        return safe_report

    def get(
        self,
        verification_id: uuid.UUID | str,
        *,
        organization_id: str,
    ) -> VerificationReport | None:
        with self._sessions() as session:
            record = session.scalar(
                select(VerificationRunRecord).where(
                    VerificationRunRecord.verification_id
                    == str(verification_id),
                    VerificationRunRecord.organization_id == organization_id,
                )
            )
        if record is None or record.report is None:
            return None
        return VerificationReport.model_validate(record.report)

    @staticmethod
    def _validate_existing(
        record: VerificationRunRecord,
        request_digest: str,
        proposal_digest: str,
        organization_id: str,
    ) -> None:
        if (
            record.request_digest != request_digest
            or record.proposal_digest != proposal_digest
            or record.organization_id != organization_id
        ):
            raise VerificationRunConflict(
                "Verification ID is already bound to another request."
            )


_default_store: SqlAlchemyVerificationStore | None = None


def get_verification_store() -> SqlAlchemyVerificationStore:
    global _default_store
    if _default_store is not None:
        return _default_store
    database_url = os.getenv("REPOSITORY_INTELLIGENCE_DATABASE_URL")
    if not database_url:
        raise RuntimeError(
            "Independent verification requires "
            "REPOSITORY_INTELLIGENCE_DATABASE_URL."
        )
    _default_store = SqlAlchemyVerificationStore(sessionmaker(
        create_engine(database_url, pool_pre_ping=True),
    ))
    return _default_store

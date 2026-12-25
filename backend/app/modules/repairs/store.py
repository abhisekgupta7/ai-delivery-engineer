import os
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import (
    RepairApplicationRecord,
    RepairApprovalRecord,
    RepairAuditRecord,
)
from app.modules.ci.redaction import redact_secrets
from app.modules.repairs.schemas import (
    PatchProposal,
    RepairApproval,
    RepairApprovalKind,
)
from app.modules.repairs.validation import verify_patch_proposal


class RepairApprovalError(RuntimeError):
    pass


class RepairApplicationInProgress(RuntimeError):
    pass


class SqlAlchemyRepairStore:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    @staticmethod
    def _repository_identity(proposal: PatchProposal) -> str:
        return proposal.repository.strip().casefold()

    def _add_audit(
        self,
        session: Session,
        proposal: PatchProposal,
        event_type: str,
        *,
        actor_id: str | None = None,
        workspace_id: str | None = None,
        organization_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        audit_details = details or {}
        if redact_secrets(json.dumps(audit_details, sort_keys=True)) != json.dumps(
            audit_details,
            sort_keys=True,
        ):
            raise ValueError("Repair audit details contain secret-like data.")
        session.add(RepairAuditRecord(
            organization_id=organization_id,
            proposal_digest=proposal.patch_digest,
            repository_identity=self._repository_identity(proposal),
            base_commit_sha=proposal.base_commit_sha,
            event_type=event_type,
            actor_id=actor_id,
            workspace_id=workspace_id,
            details=audit_details,
        ))

    def record_audit(
        self,
        proposal: PatchProposal,
        event_type: str,
        *,
        organization_id: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        verify_patch_proposal(proposal)
        if event_type not in {
            "proposal_created",
            "workspace_cleanup_failed",
            "github_pr_published",
        }:
            raise ValueError("Unsupported repair audit event.")
        with self._sessions.begin() as session:
            self._add_audit(
                session,
                proposal,
                event_type,
                organization_id=organization_id,
                details=details,
            )

    def record_approval(
        self,
        proposal: PatchProposal,
        approved_by: str,
        approval_kind: RepairApprovalKind,
        *,
        organization_id: str,
        approved_by_issuer: str,
        approved_by_subject: str,
    ) -> RepairApproval:
        verify_patch_proposal(proposal)
        issuer = approved_by_issuer.strip()
        subject = approved_by_subject.strip()
        actor = approved_by.strip()
        if (
            not issuer
            or len(issuer) > 255
            or not subject
            or len(subject) > 255
            or actor != subject
        ):
            raise RepairApprovalError("An approving human identity is required.")
        if redact_secrets(issuer) != issuer or redact_secrets(subject) != subject:
            raise RepairApprovalError(
                "Approver identity contains secret-like data."
            )
        if approval_kind not in {
            RepairApprovalKind.APPLY_PATCH,
            RepairApprovalKind.PUBLISH_GITHUB_PR,
        }:
            raise RepairApprovalError("Unsupported repair approval scope.")

        identity = self._repository_identity(proposal)
        try:
            with self._sessions.begin() as session:
                created = session.scalar(select(RepairAuditRecord).where(
                    RepairAuditRecord.organization_id == organization_id,
                    RepairAuditRecord.proposal_digest
                    == proposal.patch_digest,
                    RepairAuditRecord.event_type == "proposal_created",
                ))
                if created is None:
                    raise RepairApprovalError(
                        "Only a persisted repair proposal can be approved."
                    )
                existing = session.scalar(select(RepairApprovalRecord).where(
                    RepairApprovalRecord.organization_id == organization_id,
                    RepairApprovalRecord.proposal_digest
                    == proposal.patch_digest,
                    RepairApprovalRecord.approval_kind
                    == approval_kind.value,
                ))
                if existing is not None:
                    return self._approval_schema(existing)
                record = RepairApprovalRecord(
                    approval_id=str(uuid.uuid4()),
                    organization_id=organization_id,
                    proposal_digest=proposal.patch_digest,
                    approval_kind=approval_kind.value,
                    repository_identity=identity,
                    base_commit_sha=proposal.base_commit_sha,
                    approved_by=actor,
                    approved_by_issuer=issuer,
                    approved_by_subject=subject,
                )
                session.add(record)
                session.flush()
                self._add_audit(
                    session,
                    proposal,
                    f"approved_{approval_kind.value}",
                    organization_id=organization_id,
                    actor_id=actor,
                    details={"approval_id": record.approval_id},
                )
                return self._approval_schema(record)
        except IntegrityError:
            with self._sessions() as session:
                existing = session.scalar(select(RepairApprovalRecord).where(
                    RepairApprovalRecord.organization_id == organization_id,
                    RepairApprovalRecord.proposal_digest
                    == proposal.patch_digest,
                    RepairApprovalRecord.approval_kind
                    == approval_kind.value,
                ))
                if existing is None:
                    raise RepairApprovalError(
                        "Could not persist the repair approval."
                    ) from None
                return self._approval_schema(existing)

    @staticmethod
    def _approval_schema(record: RepairApprovalRecord) -> RepairApproval:
        return RepairApproval(
            approval_id=uuid.UUID(record.approval_id),
            proposal_digest=record.proposal_digest,
            approval_kind=RepairApprovalKind(record.approval_kind),
            repository=record.repository_identity,
            base_commit_sha=record.base_commit_sha,
            approved_by=record.approved_by,
        )

    def require_approval(
        self,
        approval_id: str,
        proposal: PatchProposal,
        approval_kind: RepairApprovalKind,
        *,
        organization_id: str,
    ) -> RepairApproval:
        verify_patch_proposal(proposal)
        with self._sessions() as session:
            record = session.scalar(select(RepairApprovalRecord).where(
                RepairApprovalRecord.approval_id == approval_id,
                RepairApprovalRecord.organization_id == organization_id,
            ))
        if (
            record is None
            or record.proposal_digest != proposal.patch_digest
            or record.approval_kind != approval_kind.value
            or record.repository_identity != self._repository_identity(proposal)
            or record.base_commit_sha != proposal.base_commit_sha
        ):
            raise RepairApprovalError(
                "A matching human approval is required for this operation."
            )
        return self._approval_schema(record)

    def begin_application(
        self,
        proposal: PatchProposal,
        workspace_id: str,
        *,
        lease_seconds: int,
        organization_id: str,
    ) -> dict[str, Any]:
        verify_patch_proposal(proposal)
        now = datetime.now(timezone.utc)
        stale_before = now - timedelta(seconds=lease_seconds)
        try:
            with self._sessions.begin() as session:
                record = session.get(
                    RepairApplicationRecord,
                    proposal.patch_digest,
                )
                if record is None:
                    record = RepairApplicationRecord(
                        proposal_digest=proposal.patch_digest,
                        organization_id=organization_id,
                        status="applying",
                        workspace_id=workspace_id,
                        attempts=1,
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(record)
                    session.flush()
                    self._add_audit(
                        session,
                        proposal,
                        "application_started",
                        organization_id=organization_id,
                        workspace_id=workspace_id,
                    )
                    return {"status": "started", "workspace_id": workspace_id}

                if record.organization_id != organization_id:
                    raise RepairApprovalError(
                        "Repair application belongs to another organization."
                    )
                if record.status in {"applied", "cleaned"}:
                    return {
                        "status": record.status,
                        "workspace_id": record.workspace_id,
                    }

                updated_at = record.updated_at
                if updated_at.tzinfo is None:
                    updated_at = updated_at.replace(tzinfo=timezone.utc)
                if (
                    record.status == "applying"
                    and updated_at >= stale_before
                ):
                    raise RepairApplicationInProgress(
                        "Repair application is already in progress."
                    )
                record.status = "applying"
                record.workspace_id = workspace_id
                record.attempts += 1
                record.updated_at = now
                self._add_audit(
                    session,
                    proposal,
                    "application_reclaimed",
                    organization_id=organization_id,
                    workspace_id=workspace_id,
                )
                return {"status": "started", "workspace_id": workspace_id}
        except IntegrityError:
            return self.begin_application(
                proposal,
                workspace_id,
                lease_seconds=lease_seconds,
                organization_id=organization_id,
            )

    def finish_application(
        self,
        proposal: PatchProposal,
        *,
        status: str,
        workspace_id: str,
        event_type: str,
        details: dict[str, Any] | None = None,
        organization_id: str,
    ) -> None:
        if status not in {
            "applied",
            "failed",
            "cleanup_failed",
            "cleaned",
        }:
            raise ValueError(f"Invalid repair application status: {status}")
        with self._sessions.begin() as session:
            record = session.get(
                RepairApplicationRecord,
                proposal.patch_digest,
            )
            if record is None or record.status != "applying":
                raise RuntimeError(
                    "Repair application is not in an applying state."
                )
            if record.organization_id != organization_id:
                raise RepairApprovalError(
                    "Repair application belongs to another organization."
                )
            record.status = status
            record.workspace_id = workspace_id
            record.updated_at = datetime.now(timezone.utc)
            self._add_audit(
                session,
                proposal,
                event_type,
                organization_id=organization_id,
                workspace_id=workspace_id,
                details=details,
            )

    def get_application(
        self,
        proposal_digest: str,
        *,
        organization_id: str,
    ) -> dict[str, Any] | None:
        with self._sessions() as session:
            record = session.get(RepairApplicationRecord, proposal_digest)
            if record is None or record.organization_id != organization_id:
                return None
            return {
                "status": record.status,
                "workspace_id": record.workspace_id,
                "attempts": record.attempts,
            }

    def mark_cleaned(
        self,
        proposal: PatchProposal,
        workspace_id: str,
        *,
        organization_id: str,
        actor_id: str | None = None,
    ) -> None:
        verify_patch_proposal(proposal)
        if actor_id is not None and (
            not actor_id.strip()
            or len(actor_id) > 255
            or redact_secrets(actor_id) != actor_id
        ):
            raise ValueError("Invalid cleanup actor identity.")
        with self._sessions.begin() as session:
            record = session.get(
                RepairApplicationRecord,
                proposal.patch_digest,
            )
            if record is None:
                raise RuntimeError("Repair application does not exist.")
            if record.organization_id != organization_id:
                raise RepairApprovalError(
                    "Repair application belongs to another organization."
                )
            if record.status == "cleaned":
                return
            if record.status != "applied":
                raise RuntimeError(
                    "Only an applied repair workspace can be cleaned."
                )
            record.status = "cleaned"
            record.updated_at = datetime.now(timezone.utc)
            self._add_audit(
                session,
                proposal,
                "workspace_cleaned",
                organization_id=organization_id,
                actor_id=actor_id,
                workspace_id=workspace_id,
            )

    def list_audit(
        self,
        proposal_digest: str,
        *,
        organization_id: str,
    ) -> list[dict[str, Any]]:
        with self._sessions() as session:
            records = session.scalars(
                select(RepairAuditRecord)
                .where(
                    RepairAuditRecord.proposal_digest == proposal_digest,
                    RepairAuditRecord.organization_id == organization_id,
                )
                .order_by(RepairAuditRecord.audit_id)
            ).all()
            return [
                {
                    "event_type": record.event_type,
                    "actor_id": record.actor_id,
                    "workspace_id": record.workspace_id,
                    "details": record.details,
                }
                for record in records
            ]


_default_store: SqlAlchemyRepairStore | None = None


def get_repair_store() -> SqlAlchemyRepairStore:
    global _default_store
    if _default_store is not None:
        return _default_store

    database_url = os.getenv("REPOSITORY_INTELLIGENCE_DATABASE_URL")
    if not database_url:
        raise RuntimeError(
            "Controlled repair requires "
            "REPOSITORY_INTELLIGENCE_DATABASE_URL."
        )

    from sqlalchemy import create_engine

    _default_store = SqlAlchemyRepairStore(sessionmaker(
        create_engine(database_url, pool_pre_ping=True),
    ))
    return _default_store

from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class RepositoryRecord(Base):
    __tablename__ = "repositories"

    identity: Mapped[str] = mapped_column(String(512), primary_key=True)
    owner: Mapped[str] = mapped_column(String(255), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class RepositoryCommitRecord(Base):
    __tablename__ = "repository_commits"

    repository_identity: Mapped[str] = mapped_column(
        String(512),
        ForeignKey("repositories.identity", ondelete="CASCADE"),
        primary_key=True,
    )
    commit_sha: Mapped[str] = mapped_column(String(64), primary_key=True)
    parent_sha: Mapped[str | None] = mapped_column(String(64))
    root_tree_sha: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class RepositoryArtifactRecord(Base):
    __tablename__ = "repository_artifacts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["repository_identity", "commit_sha"],
            [
                "repository_commits.repository_identity",
                "repository_commits.commit_sha",
            ],
            ondelete="CASCADE",
        ),
    )

    repository_identity: Mapped[str] = mapped_column(
        String(512),
        primary_key=True,
    )
    commit_sha: Mapped[str] = mapped_column(String(64), primary_key=True)
    artifact_kind: Mapped[str] = mapped_column(String(32), primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class GitHubWebhookDeliveryRecord(Base):
    __tablename__ = "github_webhook_deliveries"

    delivery_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    event_name: Mapped[str] = mapped_column(String(32), nullable=False)
    action: Mapped[str] = mapped_column(String(50), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    repository_identity: Mapped[str] = mapped_column(
        String(512),
        nullable=False,
    )
    head_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    last_error_category: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class RepairApprovalRecord(Base):
    __tablename__ = "repair_approvals"
    __table_args__ = (
        UniqueConstraint(
            "proposal_digest",
            "approval_kind",
            name="uq_repair_approval_digest_kind",
        ),
    )

    approval_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    proposal_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    approval_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    repository_identity: Mapped[str] = mapped_column(
        String(512),
        nullable=False,
    )
    base_commit_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    approved_by: Mapped[str] = mapped_column(String(255), nullable=False)
    approved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class RepairApplicationRecord(Base):
    __tablename__ = "repair_applications"

    proposal_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(64), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class RepairAuditRecord(Base):
    __tablename__ = "repair_audits"
    __table_args__ = (
        Index("ix_repair_audits_proposal_digest", "proposal_digest"),
    )

    audit_id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        autoincrement=True,
    )
    proposal_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    repository_identity: Mapped[str] = mapped_column(
        String(512),
        nullable=False,
    )
    base_commit_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    actor_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    workspace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    details: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class VerificationRunRecord(Base):
    __tablename__ = "verification_runs"

    verification_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    request_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    proposal_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    report: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

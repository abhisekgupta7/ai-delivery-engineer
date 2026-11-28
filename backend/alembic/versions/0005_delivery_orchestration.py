"""Persist delivery jobs, lifecycle events, and notification outbox."""

from alembic import op
import sqlalchemy as sa

revision = "0005_delivery_orchestration"
down_revision = "0004_independent_verification"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "delivery_jobs",
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("idempotency_key", sa.String(length=64), nullable=False),
        sa.Column(
            "source_event_delivery_id",
            sa.String(length=128),
            nullable=True,
        ),
        sa.Column("request_digest", sa.String(length=64), nullable=False),
        sa.Column("repository_identity", sa.String(length=512), nullable=False),
        sa.Column("source_commit_sha", sa.String(length=64), nullable=False),
        sa.Column("request", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("report", sa.JSON(), nullable=True),
        sa.Column("last_error_category", sa.String(length=120), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("job_id"),
        sa.UniqueConstraint(
            "idempotency_key",
            name="uq_delivery_jobs_idempotency_key",
        ),
        sa.UniqueConstraint(
            "source_event_delivery_id",
            name="uq_delivery_jobs_source_event",
        ),
    )
    op.create_index(
        "ix_delivery_jobs_claim",
        "delivery_jobs",
        ["status", "available_at", "lease_expires_at"],
    )
    op.create_table(
        "delivery_job_events",
        sa.Column("event_id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("event_type", sa.String(length=40), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["delivery_jobs.job_id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("event_id"),
    )
    op.create_index(
        "ix_delivery_job_events_job_created",
        "delivery_job_events",
        ["job_id", "created_at"],
    )
    op.create_table(
        "delivery_notifications",
        sa.Column("notification_id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("notification_kind", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column(
            "last_error_category",
            sa.String(length=120),
            nullable=True,
        ),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["delivery_jobs.job_id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("notification_id"),
        sa.UniqueConstraint(
            "job_id",
            "notification_kind",
            name="uq_delivery_notification_job_kind",
        ),
    )
    op.create_index(
        "ix_delivery_notifications_dispatch",
        "delivery_notifications",
        ["status", "available_at", "updated_at"],
    )
    op.create_table(
        "delivery_worker_slots",
        sa.Column("slot_id", sa.Integer(), nullable=False),
        sa.Column("lease_owner", sa.String(length=160), nullable=True),
        sa.Column(
            "lease_expires_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("slot_id"),
    )
    slot_table = sa.table(
        "delivery_worker_slots",
        sa.column("slot_id", sa.Integer()),
    )
    op.bulk_insert(
        slot_table,
        [{"slot_id": slot_id} for slot_id in range(32)],
    )


def downgrade() -> None:
    op.drop_table("delivery_worker_slots")
    op.drop_index(
        "ix_delivery_notifications_dispatch",
        table_name="delivery_notifications",
    )
    op.drop_table("delivery_notifications")
    op.drop_index(
        "ix_delivery_job_events_job_created",
        table_name="delivery_job_events",
    )
    op.drop_table("delivery_job_events")
    op.drop_index("ix_delivery_jobs_claim", table_name="delivery_jobs")
    op.drop_table("delivery_jobs")

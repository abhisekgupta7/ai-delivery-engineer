"""Persist repair approvals, application state, and audit events."""

from alembic import op
import sqlalchemy as sa

revision = "0003_controlled_repairs"
down_revision = "0002_github_webhook_deliveries"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "repair_approvals",
        sa.Column("approval_id", sa.String(length=36), nullable=False),
        sa.Column("proposal_digest", sa.String(length=64), nullable=False),
        sa.Column("approval_kind", sa.String(length=32), nullable=False),
        sa.Column("repository_identity", sa.String(length=512), nullable=False),
        sa.Column("base_commit_sha", sa.String(length=64), nullable=False),
        sa.Column("approved_by", sa.String(length=255), nullable=False),
        sa.Column(
            "approved_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("approval_id"),
        sa.UniqueConstraint(
            "proposal_digest",
            "approval_kind",
            name="uq_repair_approval_digest_kind",
        ),
    )
    op.create_table(
        "repair_applications",
        sa.Column("proposal_digest", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("workspace_id", sa.String(length=64), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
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
        sa.PrimaryKeyConstraint("proposal_digest"),
    )
    op.create_table(
        "repair_audits",
        sa.Column(
            "audit_id",
            sa.Integer(),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("proposal_digest", sa.String(length=64), nullable=False),
        sa.Column("repository_identity", sa.String(length=512), nullable=False),
        sa.Column("base_commit_sha", sa.String(length=64), nullable=False),
        sa.Column("event_type", sa.String(length=40), nullable=False),
        sa.Column("actor_id", sa.String(length=255), nullable=True),
        sa.Column("workspace_id", sa.String(length=64), nullable=True),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("audit_id"),
    )
    op.create_index(
        "ix_repair_audits_proposal_digest",
        "repair_audits",
        ["proposal_digest"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_repair_audits_proposal_digest",
        table_name="repair_audits",
    )
    op.drop_table("repair_audits")
    op.drop_table("repair_applications")
    op.drop_table("repair_approvals")

"""Persist GitHub webhook delivery deduplication state."""

from alembic import op
import sqlalchemy as sa

revision = "0002_github_webhook_deliveries"
down_revision = "0001_repository_intelligence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "github_webhook_deliveries",
        sa.Column("delivery_id", sa.String(length=128), nullable=False),
        sa.Column("event_name", sa.String(length=32), nullable=False),
        sa.Column("action", sa.String(length=50), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column(
            "repository_identity",
            sa.String(length=512),
            nullable=False,
        ),
        sa.Column("head_sha", sa.String(length=64), nullable=False),
        sa.Column(
            "last_error_category",
            sa.String(length=100),
            nullable=True,
        ),
        sa.Column(
            "received_at",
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
        sa.PrimaryKeyConstraint("delivery_id"),
    )
    op.create_index(
        "ix_github_webhook_deliveries_received_at",
        "github_webhook_deliveries",
        ["received_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_github_webhook_deliveries_received_at",
        table_name="github_webhook_deliveries",
    )
    op.drop_table("github_webhook_deliveries")

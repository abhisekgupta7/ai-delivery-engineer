"""Persist independent verification reports and audit state."""

from alembic import op
import sqlalchemy as sa

revision = "0004_independent_verification"
down_revision = "0003_controlled_repairs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "verification_runs",
        sa.Column("verification_id", sa.String(length=36), nullable=False),
        sa.Column("request_digest", sa.String(length=64), nullable=False),
        sa.Column("proposal_digest", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("report", sa.JSON(), nullable=True),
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
        sa.PrimaryKeyConstraint("verification_id"),
    )
    op.create_index(
        "ix_verification_runs_proposal_digest",
        "verification_runs",
        ["proposal_digest"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_verification_runs_proposal_digest",
        table_name="verification_runs",
    )
    op.drop_table("verification_runs")

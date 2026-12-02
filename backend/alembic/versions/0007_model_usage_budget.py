"""Add per-organization daily model token budgets."""

from alembic import op
import sqlalchemy as sa

revision = "0007_model_usage_budget"
down_revision = "0006_platform_security"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "platform_organizations",
        sa.Column(
            "daily_model_token_limit",
            sa.Integer(),
            server_default="1000000",
            nullable=False,
        ),
    )
    with op.batch_alter_table("platform_organizations") as batch:
        batch.create_check_constraint(
            "ck_platform_org_daily_model_tokens",
            "daily_model_token_limit BETWEEN 1 AND 1000000000",
        )
    op.create_table(
        "platform_model_usage_daily",
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("usage_date", sa.Date(), nullable=False),
        sa.Column(
            "estimated_tokens_used",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.CheckConstraint(
            "estimated_tokens_used >= 0",
            name="ck_platform_model_usage_tokens_nonnegative",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["platform_organizations.organization_id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("organization_id", "usage_date"),
    )


def downgrade() -> None:
    op.drop_table("platform_model_usage_daily")
    with op.batch_alter_table("platform_organizations") as batch:
        batch.drop_constraint(
            "ck_platform_org_daily_model_tokens",
            type_="check",
        )
        batch.drop_column("daily_model_token_limit")

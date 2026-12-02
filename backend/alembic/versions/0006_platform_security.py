"""Add OIDC tenant authorization and scope persisted workflows."""

from alembic import op
import sqlalchemy as sa

revision = "0006_platform_security"
down_revision = "0005_delivery_orchestration"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "platform_organizations",
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("slug", sa.String(length=100), nullable=False),
        sa.Column("github_account_id", sa.BigInteger(), nullable=True),
        sa.Column("github_account_login", sa.String(length=255), nullable=True),
        sa.Column(
            "max_concurrent_jobs",
            sa.Integer(),
            server_default="2",
            nullable=False,
        ),
        sa.Column(
            "daily_job_limit",
            sa.Integer(),
            server_default="100",
            nullable=False,
        ),
        sa.Column("created_by_issuer", sa.String(length=255), nullable=False),
        sa.Column("created_by_subject", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "max_concurrent_jobs BETWEEN 1 AND 32",
            name="ck_platform_org_concurrency",
        ),
        sa.CheckConstraint(
            "daily_job_limit BETWEEN 1 AND 1000000",
            name="ck_platform_org_daily_jobs",
        ),
        sa.PrimaryKeyConstraint("organization_id"),
        sa.UniqueConstraint("slug", name="uq_platform_organizations_slug"),
        sa.UniqueConstraint(
            "github_account_id",
            name="uq_platform_organizations_github_account",
        ),
    )
    op.create_table(
        "platform_memberships",
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("issuer", sa.String(length=255), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=24), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["platform_organizations.organization_id"],
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "role IN ('owner', 'admin', 'approver', 'operator', 'viewer')",
            name="ck_platform_membership_role",
        ),
        sa.PrimaryKeyConstraint("organization_id", "issuer", "subject"),
    )
    op.create_index(
        "ix_platform_memberships_subject",
        "platform_memberships",
        ["issuer", "subject", "organization_id"],
    )
    op.create_table(
        "platform_installations",
        sa.Column("installation_id", sa.BigInteger(), nullable=False),
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("github_account_id", sa.BigInteger(), nullable=False),
        sa.Column("github_account_login", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["platform_organizations.organization_id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("installation_id"),
    )
    op.create_table(
        "platform_repositories",
        sa.Column("repository_id", sa.BigInteger(), nullable=False),
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("installation_id", sa.BigInteger(), nullable=False),
        sa.Column("repository_identity", sa.String(length=512), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["platform_organizations.organization_id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["installation_id"],
            ["platform_installations.installation_id"],
        ),
        sa.PrimaryKeyConstraint("repository_id"),
        sa.UniqueConstraint(
            "repository_identity",
            name="uq_platform_repositories_identity",
        ),
    )
    op.create_index(
        "ix_platform_repositories_org",
        "platform_repositories",
        ["organization_id", "repository_identity"],
    )

    with op.batch_alter_table("delivery_jobs") as batch:
        batch.add_column(sa.Column("organization_id", sa.String(36), nullable=True))
        batch.add_column(sa.Column("created_by_issuer", sa.String(255), nullable=True))
        batch.add_column(sa.Column("created_by_subject", sa.String(255), nullable=True))
        batch.create_foreign_key(
            "fk_delivery_jobs_organization",
            "platform_organizations",
            ["organization_id"],
            ["organization_id"],
        )
    op.create_index(
        "ix_delivery_jobs_org_status_created",
        "delivery_jobs",
        ["organization_id", "status", "created_at"],
    )

    with op.batch_alter_table("repair_approvals") as batch:
        batch.drop_constraint(
            "uq_repair_approval_digest_kind",
            type_="unique",
        )
        batch.add_column(sa.Column("organization_id", sa.String(36), nullable=True))
        batch.add_column(sa.Column("approved_by_issuer", sa.String(255), nullable=True))
        batch.add_column(sa.Column("approved_by_subject", sa.String(255), nullable=True))
        batch.create_foreign_key(
            "fk_repair_approvals_organization",
            "platform_organizations",
            ["organization_id"],
            ["organization_id"],
        )
        batch.create_unique_constraint(
            "uq_repair_approval_org_digest_kind",
            ["organization_id", "proposal_digest", "approval_kind"],
        )

    with op.batch_alter_table("repair_applications") as batch:
        batch.add_column(sa.Column("organization_id", sa.String(36), nullable=True))
        batch.create_foreign_key(
            "fk_repair_applications_organization",
            "platform_organizations",
            ["organization_id"],
            ["organization_id"],
        )

    with op.batch_alter_table("repair_audits") as batch:
        batch.add_column(sa.Column("organization_id", sa.String(36), nullable=True))
        batch.create_foreign_key(
            "fk_repair_audits_organization",
            "platform_organizations",
            ["organization_id"],
            ["organization_id"],
        )
    op.create_index(
        "ix_repair_audits_org_proposal",
        "repair_audits",
        ["organization_id", "proposal_digest"],
    )

    with op.batch_alter_table("verification_runs") as batch:
        batch.add_column(sa.Column("organization_id", sa.String(36), nullable=True))
        batch.create_foreign_key(
            "fk_verification_runs_organization",
            "platform_organizations",
            ["organization_id"],
            ["organization_id"],
        )
    op.create_index(
        "ix_verification_runs_org",
        "verification_runs",
        ["organization_id", "verification_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_verification_runs_org", table_name="verification_runs")
    with op.batch_alter_table("verification_runs") as batch:
        batch.drop_constraint(
            "fk_verification_runs_organization",
            type_="foreignkey",
        )
        batch.drop_column("organization_id")

    op.drop_index("ix_repair_audits_org_proposal", table_name="repair_audits")
    with op.batch_alter_table("repair_audits") as batch:
        batch.drop_constraint(
            "fk_repair_audits_organization",
            type_="foreignkey",
        )
        batch.drop_column("organization_id")

    with op.batch_alter_table("repair_applications") as batch:
        batch.drop_constraint(
            "fk_repair_applications_organization",
            type_="foreignkey",
        )
        batch.drop_column("organization_id")

    with op.batch_alter_table("repair_approvals") as batch:
        batch.drop_constraint(
            "uq_repair_approval_org_digest_kind",
            type_="unique",
        )
        batch.drop_constraint(
            "fk_repair_approvals_organization",
            type_="foreignkey",
        )
        batch.drop_column("approved_by_subject")
        batch.drop_column("approved_by_issuer")
        batch.drop_column("organization_id")
        batch.create_unique_constraint(
            "uq_repair_approval_digest_kind",
            ["proposal_digest", "approval_kind"],
        )

    op.drop_index(
        "ix_delivery_jobs_org_status_created",
        table_name="delivery_jobs",
    )
    with op.batch_alter_table("delivery_jobs") as batch:
        batch.drop_constraint(
            "fk_delivery_jobs_organization",
            type_="foreignkey",
        )
        batch.drop_column("created_by_subject")
        batch.drop_column("created_by_issuer")
        batch.drop_column("organization_id")

    op.drop_index(
        "ix_platform_repositories_org",
        table_name="platform_repositories",
    )
    op.drop_table("platform_repositories")
    op.drop_table("platform_installations")
    op.drop_index(
        "ix_platform_memberships_subject",
        table_name="platform_memberships",
    )
    op.drop_table("platform_memberships")
    op.drop_table("platform_organizations")

"""Add persistent repository intelligence artifacts."""

from alembic import op
import sqlalchemy as sa

revision = "0001_repository_intelligence"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "repositories",
        sa.Column("identity", sa.String(length=512), primary_key=True),
        sa.Column("owner", sa.String(length=255), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_table(
        "repository_commits",
        sa.Column("repository_identity", sa.String(length=512), nullable=False),
        sa.Column("commit_sha", sa.String(length=64), nullable=False),
        sa.Column("parent_sha", sa.String(length=64), nullable=True),
        sa.Column("root_tree_sha", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["repository_identity"],
            ["repositories.identity"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("repository_identity", "commit_sha"),
    )
    op.create_table(
        "repository_artifacts",
        sa.Column("repository_identity", sa.String(length=512), nullable=False),
        sa.Column("commit_sha", sa.String(length=64), nullable=False),
        sa.Column("artifact_kind", sa.String(length=32), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["repository_identity", "commit_sha"],
            [
                "repository_commits.repository_identity",
                "repository_commits.commit_sha",
            ],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "repository_identity",
            "commit_sha",
            "artifact_kind",
        ),
    )


def downgrade() -> None:
    op.drop_table("repository_artifacts")
    op.drop_table("repository_commits")
    op.drop_table("repositories")

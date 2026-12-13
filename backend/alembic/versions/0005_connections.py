"""Connections (Google Drive, Notion) and where each document came from.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "sources",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("created_by_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column(
            "config", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False
        ),
        sa.Column("credentials", sa.Text(), nullable=False),
        sa.Column("sync_interval_minutes", sa.Integer(), nullable=True),
        sa.Column("sync_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sync_locked_by", sa.String(length=64), nullable=True),
        sa.Column("sync_locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"],
            ["users.id"],
            name=op.f("fk_sources_created_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_sources_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sources")),
    )
    op.create_index("ix_sources_tenant_id", "sources", ["tenant_id"], unique=False)
    op.add_column("documents", sa.Column("source_id", sa.Uuid(), nullable=True))
    op.add_column("documents", sa.Column("external_id", sa.String(length=255), nullable=True))
    op.add_column("documents", sa.Column("external_version", sa.String(length=64), nullable=True))
    op.create_index(
        "ix_documents_source_id_external_id",
        "documents",
        ["source_id", "external_id"],
        unique=False,
    )
    op.create_foreign_key(
        op.f("fk_documents_source_id_sources"),
        "documents",
        "sources",
        ["source_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # Connections are tenant-owned, so they get the same row-level policy as the rest.
    op.execute("ALTER TABLE sources ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON sources "
        "USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid) "
        "WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)"
    )


def downgrade() -> None:
    op.drop_constraint(op.f("fk_documents_source_id_sources"), "documents", type_="foreignkey")
    op.drop_index("ix_documents_source_id_external_id", table_name="documents")
    op.drop_column("documents", "external_version")
    op.drop_column("documents", "external_id")
    op.drop_column("documents", "source_id")
    op.drop_index("ix_sources_tenant_id", table_name="sources")
    op.drop_table("sources")

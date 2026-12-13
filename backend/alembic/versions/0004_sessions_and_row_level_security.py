"""Refresh-token sessions, and row-level security on every tenant-owned table.

Row-level security here is a second line of defence. The application already filters
every query by tenant. With these policies, a query that forgets to is still confined
to the caller's tenant by Postgres itself.

How it fits together:

* ``knowledgeos_rls`` is a role that cannot log in, owns nothing, and cannot bypass
  row-level security. It may read and write every table, subject to the policies.
* Each request, once authenticated, switches to that role for the length of each
  transaction and sets ``app.tenant_id`` (see ``app.db.session``).
* The policies only allow rows whose ``tenant_id`` matches that setting.
* Work that legitimately spans tenants (the job queue, sign-in, migrations) runs as
  the connecting role, which owns the tables and is therefore not restricted.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RLS_ROLE = "knowledgeos_rls"
TENANT_TABLES = (
    "documents",
    "chunks",
    "ingestion_jobs",
    "conversations",
    "messages",
    "usage_events",
    "answer_cache",
)
# NULLIF: a custom setting that was once set in a session reads back as '' afterwards,
# not NULL. Either way no tenant is selected, so no row matches.
_MATCHES_TENANT = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "refresh_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("current_jti", sa.String(length=32), nullable=False),
        sa.Column("previous_jti", sa.String(length=32), nullable=True),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_refresh_sessions_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_refresh_sessions_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_refresh_sessions")),
    )
    op.create_index("ix_refresh_sessions_user_id", "refresh_sessions", ["user_id"], unique=False)

    # Roles are shared by every database in the cluster, so this one may already exist.
    op.execute(
        f"""
        DO $$ BEGIN
            CREATE ROLE {RLS_ROLE} NOLOGIN NOSUPERUSER NOBYPASSRLS;
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$
        """
    )
    # Lets the connecting role switch to it, even where that role is not a superuser.
    op.execute(f"GRANT {RLS_ROLE} TO CURRENT_USER")
    op.execute(f"GRANT USAGE ON SCHEMA public TO {RLS_ROLE}")
    privileges = "SELECT, INSERT, UPDATE, DELETE"
    op.execute(f"GRANT {privileges} ON ALL TABLES IN SCHEMA public TO {RLS_ROLE}")
    # Tables added by later migrations get the same grants automatically.
    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT {privileges} ON TABLES TO {RLS_ROLE}"
    )

    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            f"USING ({_MATCHES_TENANT}) WITH CHECK ({_MATCHES_TENANT})"
        )


def downgrade() -> None:
    for table in TENANT_TABLES:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    # The role stays: other databases in the cluster may be using it.
    op.drop_index("ix_refresh_sessions_user_id", table_name="refresh_sessions")
    op.drop_table("refresh_sessions")

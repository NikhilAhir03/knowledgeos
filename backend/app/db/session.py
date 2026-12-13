import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import lru_cache

from sqlalchemy import Connection, event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session

from app.core.config import get_settings


@lru_cache
def get_engine() -> AsyncEngine:
    return create_async_engine(get_settings().database_url, pool_pre_ping=True)


@lru_cache
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


async def get_db() -> AsyncIterator[AsyncSession]:
    async with get_sessionmaker()() as session:
        yield session


# The role request-scoped sessions switch to. It owns nothing and cannot bypass
# row-level security, unlike the role the application connects as. See migration 0004.
RLS_ROLE = "knowledgeos_rls"

_SCOPE = text("SELECT set_config('role', :role, true), set_config('app.tenant_id', :tenant, true)")


@event.listens_for(Session, "after_begin")
def _scope_transaction(session: Session, transaction: object, connection: Connection) -> None:
    """At the start of every transaction, confine a tenant's session to its own rows.

    Both settings are transaction-local, so they vanish at commit or rollback and can
    never leak to whoever gets the pooled connection next.
    """
    tenant_id = session.info.get("tenant_id")
    if tenant_id is not None:
        connection.execute(_SCOPE, {"role": RLS_ROLE, "tenant": str(tenant_id)})


async def set_tenant(session: AsyncSession, tenant_id: uuid.UUID) -> None:
    """From now on, this session can only see and write ``tenant_id``'s rows.

    The application's own ``WHERE tenant_id = ...`` filters remain; this is the
    database refusing to return another tenant's rows even if one is forgotten.
    """
    session.info["tenant_id"] = tenant_id
    if session.in_transaction():  # already begun, so the listener won't fire for it
        await session.execute(_SCOPE, {"role": RLS_ROLE, "tenant": str(tenant_id)})


@asynccontextmanager
async def scoped_session(tenant_id: uuid.UUID) -> AsyncIterator[AsyncSession]:
    """A session for background work done on behalf of one tenant."""
    async with get_sessionmaker()() as session:
        await set_tenant(session, tenant_id)
        yield session

"""Connections: create, list, request a sync, delete. All tenant-scoped, admin-only."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import connectors
from app.core.crypto import encrypt_json
from app.core.errors import ConflictError, NotFoundError
from app.models import Source
from app.services.identity import AuthContext


async def create_source(
    db: AsyncSession,
    *,
    auth: AuthContext,
    kind: str,
    name: str,
    config: dict[str, Any],
    credentials: dict[str, Any],
    sync_interval_minutes: int | None,
) -> Source:
    connectors.validate(kind, config, credentials)
    source = Source(
        tenant_id=auth.tenant.id,
        created_by_id=auth.user.id,
        kind=kind,
        name=name,
        config=config,
        credentials=encrypt_json(credentials),
        sync_interval_minutes=sync_interval_minutes,
        sync_requested_at=func.now(),  # import straight away
    )
    db.add(source)
    await db.commit()
    await db.refresh(source)
    return source


async def list_sources(db: AsyncSession, *, tenant_id: uuid.UUID) -> list[Source]:
    rows = await db.scalars(
        select(Source).where(Source.tenant_id == tenant_id).order_by(Source.created_at, Source.id)
    )
    return list(rows)


async def get_source(db: AsyncSession, *, tenant_id: uuid.UUID, source_id: uuid.UUID) -> Source:
    source = await db.scalar(
        select(Source).where(Source.tenant_id == tenant_id, Source.id == source_id)
    )
    if source is None:
        raise NotFoundError("No such connection.")
    return source


async def request_sync(db: AsyncSession, *, tenant_id: uuid.UUID, source_id: uuid.UUID) -> Source:
    source = await get_source(db, tenant_id=tenant_id, source_id=source_id)
    if source.sync_requested_at is not None:
        raise ConflictError("A sync is already waiting or running.")
    source.sync_requested_at = func.now()
    await db.commit()
    await db.refresh(source)
    return source


async def delete_source(db: AsyncSession, *, tenant_id: uuid.UUID, source_id: uuid.UUID) -> None:
    """Remove the connection. Documents it imported stay, as ordinary documents."""
    source = await get_source(db, tenant_id=tenant_id, source_id=source_id)
    await db.delete(source)
    await db.commit()

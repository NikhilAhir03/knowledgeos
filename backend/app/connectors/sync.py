"""Keep a tenant's documents in step with a connection.

A sync compares what the remote service has now with what was imported before, by
item id and version, and does the minimum: fetch what is new or changed, delete what
is gone, and leave the rest untouched. Unchanged documents are not re-fetched,
re-chunked or re-embedded, which is what makes syncing a large folder cheap.

The sync "queue" is three columns on the source row. ``claim`` leases a due source to
one worker with ``FOR UPDATE SKIP LOCKED``; a worker that dies leaves a lease that
expires, and the sync is picked up again.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import connectors
from app.connectors import Connector, ConnectorError
from app.core.config import get_settings
from app.core.crypto import DecryptionError, decrypt_json
from app.core.errors import DomainError
from app.db.session import get_sessionmaker, scoped_session
from app.ingestion.parsers import UnreadableDocumentError
from app.models import Document, Source
from app.services import documents

logger = logging.getLogger("knowledgeos.sync")


@dataclass(slots=True)
class SyncResult:
    added: int = 0
    updated: int = 0
    removed: int = 0
    unchanged: int = 0
    skipped: list[str] = field(default_factory=list)  # "name: why", shown to an admin


async def sync_source(db: AsyncSession, source: Source, connector: Connector) -> SyncResult:
    """Bring ``source``'s documents up to date. ``db`` must be scoped to its tenant."""
    result = SyncResult()
    known = {
        document.external_id: document
        for document in await db.scalars(select(Document).where(Document.source_id == source.id))
    }
    max_bytes = get_settings().max_upload_mb * 1024 * 1024

    for item in await connector.list_items():
        current = known.pop(item.external_id, None)
        if current is not None and current.external_version == item.version:
            result.unchanged += 1
            continue
        try:
            data = await connector.fetch(item)
            if len(data) > max_bytes:
                raise DomainError(f"larger than {get_settings().max_upload_mb} MB")
            if current is not None:
                await documents.remove_document(db, current)
            _, created = await documents.store_document(
                db,
                tenant_id=source.tenant_id,
                uploaded_by_id=source.created_by_id,
                filename=item.filename,
                data=data,
                source_id=source.id,
                external_id=item.external_id,
                external_version=item.version,
            )
        except (ConnectorError, DomainError, UnreadableDocumentError) as exc:
            # One bad item must not stop the rest of the folder from syncing.
            await db.rollback()
            result.skipped.append(f"{item.filename}: {exc}")
            continue
        if not created:
            result.skipped.append(f"{item.filename}: identical to a document you already have")
        elif current is not None:
            result.updated += 1
        else:
            result.added += 1

    # Whatever is left was imported before and is no longer there.
    for gone in known.values():
        await documents.remove_document(db, gone)
        result.removed += 1
    return result


async def claim(db: AsyncSession, *, worker_id: str) -> Source | None:
    """Lease the next source that is due for a sync, or return ``None``."""
    on_schedule = and_(
        Source.sync_interval_minutes.is_not(None),
        or_(
            Source.last_synced_at.is_(None),
            # make_interval(years, months, weeks, days, hours, mins)
            Source.last_synced_at + func.make_interval(0, 0, 0, 0, 0, Source.sync_interval_minutes)
            <= func.now(),
        ),
    )
    due = and_(
        or_(Source.sync_requested_at.is_not(None), on_schedule),
        # Not already leased, or leased by a worker that has since died.
        or_(Source.sync_locked_until.is_(None), Source.sync_locked_until < func.now()),
    )
    candidate = (
        select(Source.id)
        .where(due)
        .order_by(Source.sync_requested_at.asc().nulls_last(), Source.created_at)
        .limit(1)
        .with_for_update(skip_locked=True)
        .scalar_subquery()
    )
    source = await db.scalar(
        update(Source)
        .where(Source.id == candidate)
        .values(
            sync_locked_by=worker_id,
            sync_locked_until=func.now() + timedelta(seconds=get_settings().sync_lease_seconds),
        )
        .returning(Source)
    )
    await db.commit()
    return source


async def _finish(
    source_id: uuid.UUID, worker_id: str, *, result: SyncResult | None, error: str | None
) -> None:
    async with get_sessionmaker()() as db:
        await db.execute(
            update(Source)
            # Only the lease holder reports; a worker presumed dead must not overwrite.
            .where(Source.id == source_id, Source.sync_locked_by == worker_id)
            .values(
                sync_requested_at=None,
                sync_locked_by=None,
                sync_locked_until=None,
                last_synced_at=func.now(),
                last_error=error,
                last_result=asdict(result) if result is not None else None,
            )
        )
        await db.commit()


async def run_once(worker_id: str, *, build: Any = connectors.build) -> bool:
    """Claim and run one sync. Returns False if no source was due."""
    async with get_sessionmaker()() as db:
        source = await claim(db, worker_id=worker_id)
    if source is None:
        return False

    logger.info("sync %s (%s) starting", source.id, source.kind)
    try:
        connector = build(
            source.kind,
            source.config,
            decrypt_json(source.credentials),
            max_items=get_settings().sync_max_items,
        )
        async with scoped_session(source.tenant_id) as db:
            result = await sync_source(db, source, connector)
    except (ConnectorError, DecryptionError, DomainError) as exc:
        # Wrong token, revoked access, the service is down: say so and wait to be asked
        # again (or for the next scheduled run) instead of retrying in a tight loop.
        logger.warning("sync %s failed: %s", source.id, exc)
        await _finish(source.id, worker_id, result=None, error=str(exc)[:2000])
        return True
    logger.info("sync %s done: %s", source.id, asdict(result))
    await _finish(source.id, worker_id, result=result, error=None)
    return True

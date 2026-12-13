"""Document lifecycle: upload, list, delete, reprocess. All tenant-scoped."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import PurePath

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, DomainError, NotFoundError, PermissionDeniedError
from app.ingestion import queue
from app.ingestion.parsers import detect_kind
from app.ingestion.pipeline import bump_corpus_version
from app.models import Document, DocumentStatus, IngestionJob, JobStatus, Role
from app.services.identity import AuthContext
from app.storage import get_storage


def safe_filename(name: str | None) -> str:
    """Keep only the final path component; a client-supplied path is never trusted."""
    base = PurePath((name or "").replace("\\", "/")).name.strip()
    return (base or "untitled")[:255]


async def _find_by_hash(db: AsyncSession, tenant_id: uuid.UUID, sha256: str) -> Document | None:
    return await db.scalar(
        select(Document).where(Document.tenant_id == tenant_id, Document.sha256 == sha256)
    )


async def create_document(
    db: AsyncSession, *, auth: AuthContext, filename: str | None, data: bytes
) -> tuple[Document, bool]:
    """Store an upload and queue it for ingestion. Returns ``(document, created)``.

    Uploading bytes the tenant already has returns the existing document instead of
    a duplicate, which also makes a retried upload request harmless.
    """
    if not data:
        raise DomainError("The file is empty.")
    filename = safe_filename(filename)
    kind = detect_kind(filename, data)
    sha256 = hashlib.sha256(data).hexdigest()

    existing = await _find_by_hash(db, auth.tenant.id, sha256)
    if existing is not None:
        return existing, False

    # Content-addressed, so the key is derived, never taken from user input.
    storage_key = f"{auth.tenant.id}/{sha256}"
    await get_storage().put(storage_key, data)

    document = Document(
        tenant_id=auth.tenant.id,
        uploaded_by_id=auth.user.id,
        filename=filename,
        kind=kind.value,
        size_bytes=len(data),
        sha256=sha256,
        storage_key=storage_key,
        status=DocumentStatus.PENDING,
    )
    try:
        db.add(document)
        await db.flush()
        # Same transaction as the document: both exist after commit, or neither does.
        queue.enqueue(db, tenant_id=auth.tenant.id, document_id=document.id)
        await db.commit()
    except IntegrityError:  # a concurrent upload of the same bytes won the race
        await db.rollback()
        existing = await _find_by_hash(db, auth.tenant.id, sha256)
        if existing is None:
            raise
        return existing, False
    return document, True


async def list_documents(
    db: AsyncSession, *, tenant_id: uuid.UUID, limit: int, offset: int
) -> list[Document]:
    rows = await db.scalars(
        select(Document)
        .where(Document.tenant_id == tenant_id)
        .order_by(Document.created_at.desc(), Document.id)
        .limit(limit)
        .offset(offset)
    )
    return list(rows)


async def get_document(
    db: AsyncSession, *, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> Document:
    document = await db.scalar(
        select(Document).where(Document.tenant_id == tenant_id, Document.id == document_id)
    )
    if document is None:
        # Also the answer for a document that exists in a different organization.
        raise NotFoundError("No such document.")
    return document


async def delete_document(db: AsyncSession, *, auth: AuthContext, document_id: uuid.UUID) -> None:
    """Delete a document, its chunks and its file. Uploader, admins and owners only."""
    document = await get_document(db, tenant_id=auth.tenant.id, document_id=document_id)
    if auth.role == Role.MEMBER and document.uploaded_by_id != auth.user.id:
        raise PermissionDeniedError("You can only delete documents you uploaded.")
    storage_key = document.storage_key
    await db.delete(document)  # chunks and jobs go with it (ON DELETE CASCADE)
    await bump_corpus_version(db, auth.tenant.id)
    await db.commit()
    await get_storage().delete(storage_key)


async def reprocess_document(
    db: AsyncSession, *, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> Document:
    """Queue a document for ingestion again, e.g. after a failure or a chunking change."""
    document = await get_document(db, tenant_id=tenant_id, document_id=document_id)
    active = await db.scalar(
        select(IngestionJob.id).where(
            IngestionJob.document_id == document.id,
            IngestionJob.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
        )
    )
    if active is not None:
        raise ConflictError("This document is already queued or being processed.")
    document.status = DocumentStatus.PENDING
    document.error = None
    queue.enqueue(db, tenant_id=tenant_id, document_id=document.id)
    await db.commit()
    await db.refresh(document)  # updated_at is set by the database
    return document

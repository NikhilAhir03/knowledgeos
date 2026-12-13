"""The ingestion steps for one document: read, parse, chunk, embed, store."""

from __future__ import annotations

import asyncio
import uuid

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.ingestion.chunker import ChunkPiece, chunk_sections
from app.ingestion.embeddings import Embedder, embed_in_batches
from app.ingestion.parsers import DocumentKind, parse_document
from app.models import Chunk, Document, DocumentStatus, Tenant
from app.storage import Storage


async def bump_corpus_version(db: AsyncSession, tenant_id: uuid.UUID) -> None:
    """Record that this tenant's searchable documents changed. The caller commits."""
    await db.execute(
        update(Tenant)
        .where(Tenant.id == tenant_id)
        .values(corpus_version=Tenant.corpus_version + 1)
    )


def embedding_text(filename: str, piece: ChunkPiece) -> str:
    """What gets embedded: the chunk with its file and heading in front.

    A chunk like "Set it to 30 days." means little alone. Prefixing where it came from
    ("handbook.md > Security > Password rotation") gives the vector that context. The
    stored ``content`` stays clean, so citations quote the document, not the prefix.
    """
    context = " > ".join(part for part in (filename, piece.heading) if part)
    return f"{context}\n\n{piece.text}"


async def ingest_document(
    db: AsyncSession, document_id: uuid.UUID, *, embedder: Embedder, storage: Storage
) -> int:
    """Process one document and return its chunk count.

    Safe to run again on the same document: the old chunks and the new ones swap in a
    single transaction, so a search never sees a half-ingested or doubled document.
    Raises ``UnreadableDocumentError`` for failures that retrying cannot fix.
    """
    document = await db.get(Document, document_id)
    if document is None:  # deleted while it sat in the queue
        return 0
    filename, kind, storage_key, tenant_id = (
        document.filename,
        DocumentKind(document.kind),
        document.storage_key,
        document.tenant_id,
    )
    document.status = DocumentStatus.PROCESSING
    await db.commit()  # release the row before the slow part

    settings = get_settings()
    data = await storage.get(storage_key)
    sections = await asyncio.to_thread(parse_document, data, kind)
    pieces = chunk_sections(
        sections,
        max_tokens=settings.chunk_max_tokens,
        overlap_tokens=settings.chunk_overlap_tokens,
    )
    vectors = await embed_in_batches(
        embedder,
        [embedding_text(filename, piece) for piece in pieces],
        settings.embedding_batch_size,
    )

    # Lock the document row for the swap. A second worker ingesting the same document
    # (possible after a lease expiry) waits here instead of interleaving its chunks.
    document = await db.scalar(
        select(Document)
        .where(Document.id == document_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if document is None:  # deleted while we were working
        await db.rollback()
        return 0
    await db.execute(delete(Chunk).where(Chunk.document_id == document_id))
    db.add_all(
        Chunk(
            tenant_id=tenant_id,
            document_id=document_id,
            ordinal=ordinal,
            content=piece.text,
            page=piece.page,
            heading=piece.heading,
            token_count=piece.token_count,
            embedding=vector,
        )
        for ordinal, (piece, vector) in enumerate(zip(pieces, vectors, strict=True))
    )
    document.status = DocumentStatus.READY
    document.chunk_count = len(pieces)
    document.error = None
    await bump_corpus_version(db, tenant_id)  # cached answers are now out of date
    await db.commit()
    return len(pieces)

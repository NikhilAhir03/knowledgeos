"""Hybrid retrieval: vector search and keyword search, fused by rank.

The two retrievers fail in opposite ways. Vector search finds paraphrases but can miss
an exact identifier ("ERR_4012", a surname, a part number). Keyword search nails exact
terms but misses anything worded differently. Running both and fusing the rankings
covers each one's blind spot.

Fusion is Reciprocal Rank Fusion: a chunk scores ``1 / (k + rank)`` in each list it
appears in, and the scores add. It uses ranks only, so there is nothing to calibrate
between cosine distances and full-text scores, which live on unrelated scales.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Hashable, Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import Text, cast, func, select
from sqlalchemy.dialects.postgresql import TSQUERY
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.ingestion.embeddings import Embedder
from app.models import Chunk, Document

Retriever = Literal["vector", "keyword"]


@dataclass(slots=True)
class RetrievedChunk:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    filename: str
    ordinal: int
    content: str
    page: int | None
    heading: str | None
    score: float
    vector_rank: int | None  # 1 = closest; None = not among the vector candidates
    keyword_rank: int | None


def reciprocal_rank_fusion[T: Hashable](
    rankings: Sequence[Sequence[T]], *, k: int
) -> list[tuple[T, float]]:
    """Fuse ranked lists into one, best first. Ties keep first-seen order."""
    scores: dict[T, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda pair: -pair[1])


def _any_term_query(query: str):
    """A tsquery matching chunks that contain *any* of the query's terms.

    ``plainto_tsquery`` handles stemming and stop words but ANDs the terms together,
    so a natural-language question would only match chunks containing every word.
    Swapping AND for OR lets ``ts_rank_cd`` do the work: more matching terms rank higher.
    """
    all_terms = cast(func.plainto_tsquery("english", query), Text)
    return cast(func.replace(all_terms, "&", "|"), TSQUERY)


async def hybrid_search(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    query: str,
    embedder: Embedder,
    limit: int,
    document_ids: Sequence[uuid.UUID] | None = None,
    retrievers: Collection[Retriever] = ("vector", "keyword"),
    query_vector: Sequence[float] | None = None,
) -> list[RetrievedChunk]:
    """Return the tenant's ``limit`` best chunks for ``query``, best first.

    ``retrievers`` exists for evaluation: running one retriever alone shows what each
    contributes. ``query_vector`` lets a caller that already embedded the query (the
    answer cache does) avoid paying for the embedding twice.
    """
    settings = get_settings()
    candidates = max(settings.retrieval_candidates, limit)

    # Every query below is scoped by this. The tenant filter sits on the chunks table
    # itself (not reached through a join), next to both search indexes.
    scope = [Chunk.tenant_id == tenant_id]
    if document_ids:
        scope.append(Chunk.document_id.in_(document_ids))

    # An HNSW index returns its nearest neighbours first and the tenant filter is
    # applied afterwards, so a small tenant in a big table could get too few rows back.
    # Iterative scanning keeps walking the index until enough rows pass the filter.
    vector_ids: list[uuid.UUID] = []
    if "vector" in retrievers:
        await db.execute(
            select(
                func.set_config("hnsw.iterative_scan", "relaxed_order", True),
                func.set_config("hnsw.ef_search", str(min(max(candidates, 40), 1000)), True),
            )
        )
        if query_vector is None:
            [query_vector] = await embedder.embed([query])
        distance = Chunk.embedding.cosine_distance(query_vector)
        vector_rows = await db.execute(
            select(Chunk.id, distance.label("distance"))
            .where(*scope)
            .order_by(distance, Chunk.created_at, Chunk.ordinal)
            .limit(candidates)
        )
        # relaxed_order may return rows slightly out of order; sort them exactly.
        # (sorted() is stable, so equal distances keep their ingestion order.)
        vector_ids = [row.id for row in sorted(vector_rows, key=lambda row: row.distance)]

    keyword_ids: list[uuid.UUID] = []
    if "keyword" in retrievers:
        tsquery = _any_term_query(query)
        keyword_ids = list(
            await db.scalars(
                select(Chunk.id)
                .where(*scope, Chunk.search.bool_op("@@")(tsquery))
                # Ties are common (short chunks, few matching terms). Break them by
                # ingestion order so the same query always returns the same ranking.
                .order_by(
                    func.ts_rank_cd(Chunk.search, tsquery).desc(),
                    Chunk.created_at,
                    Chunk.ordinal,
                )
                .limit(candidates)
            )
        )

    fused = reciprocal_rank_fusion([vector_ids, keyword_ids], k=settings.rrf_k)[:limit]
    if not fused:
        return []

    vector_rank = {chunk_id: rank for rank, chunk_id in enumerate(vector_ids, start=1)}
    keyword_rank = {chunk_id: rank for rank, chunk_id in enumerate(keyword_ids, start=1)}
    rows = await db.execute(
        select(Chunk, Document.filename)
        .join(Document, Document.id == Chunk.document_id)
        # The ids already came from tenant-scoped queries; filtering again costs
        # nothing and means this query is safe even if someone reuses it elsewhere.
        .where(Chunk.id.in_([chunk_id for chunk_id, _ in fused]), Chunk.tenant_id == tenant_id)
    )
    by_id = {chunk.id: (chunk, filename) for chunk, filename in rows}
    results: list[RetrievedChunk] = []
    for chunk_id, score in fused:
        if chunk_id not in by_id:  # deleted between the two queries
            continue
        chunk, filename = by_id[chunk_id]
        results.append(
            RetrievedChunk(
                chunk_id=chunk.id,
                document_id=chunk.document_id,
                filename=filename,
                ordinal=chunk.ordinal,
                content=chunk.content,
                page=chunk.page,
                heading=chunk.heading,
                score=score,
                vector_rank=vector_rank.get(chunk.id),
                keyword_rank=keyword_rank.get(chunk.id),
            )
        )
    return results

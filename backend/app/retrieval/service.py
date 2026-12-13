"""The retrieval entry point used by search and chat: hybrid search, then rerank."""

from __future__ import annotations

import uuid
from collections.abc import Collection, Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import UpstreamError
from app.core.http import ProviderError
from app.ingestion.embeddings import Embedder, get_embedder
from app.retrieval.rerank import Reranker, get_reranker
from app.retrieval.search import RetrievedChunk, Retriever, hybrid_search


async def retrieve(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    query: str,
    top_k: int | None = None,
    document_ids: Sequence[uuid.UUID] | None = None,
    embedder: Embedder | None = None,
    reranker: Reranker | None = None,
    retrievers: Collection[Retriever] = ("vector", "keyword"),
    query_vector: Sequence[float] | None = None,
) -> list[RetrievedChunk]:
    top_k = top_k or get_settings().retrieval_top_k
    reranker = reranker or get_reranker()
    try:
        shortlist = await hybrid_search(
            db,
            tenant_id=tenant_id,
            query=query,
            embedder=embedder or get_embedder(),
            limit=top_k * reranker.overfetch,
            document_ids=document_ids,
            retrievers=retrievers,
            query_vector=query_vector,
        )
        return await reranker.rerank(query, shortlist, top_k)
    except ProviderError as exc:
        raise UpstreamError() from exc

"""Optional second-stage ranking.

Hybrid search is tuned for recall: get the right chunk somewhere in the top 20. A
reranker (a cross-encoder that reads the query and a chunk together) is slower but far
better at ordering, so it picks the final few from that shortlist.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from functools import lru_cache
from typing import Protocol

import httpx

from app.core.config import get_settings
from app.core.http import ProviderError, post_json
from app.retrieval.search import RetrievedChunk


class Reranker(Protocol):
    #: How many candidates to fetch per result wanted. 1 means "don't over-fetch".
    overfetch: int

    async def rerank(
        self, query: str, chunks: Sequence[RetrievedChunk], top_k: int
    ) -> list[RetrievedChunk]: ...


class NoopReranker:
    """Keep the fused order."""

    overfetch = 1

    async def rerank(
        self, query: str, chunks: Sequence[RetrievedChunk], top_k: int
    ) -> list[RetrievedChunk]:
        return list(chunks[:top_k])


class CohereCompatibleReranker:
    """Any service with Cohere's ``POST /rerank`` request and response shape."""

    overfetch = 4

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        model: str,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._url = f"{base_url.rstrip('/')}/rerank"
        self._api_key = api_key
        self._model = model
        self._client = client or httpx.AsyncClient(timeout=30.0)

    async def rerank(
        self, query: str, chunks: Sequence[RetrievedChunk], top_k: int
    ) -> list[RetrievedChunk]:
        if not chunks:
            return []
        body = await post_json(
            self._client,
            self._url,
            json={
                "model": self._model,
                "query": query,
                "documents": [chunk.content for chunk in chunks],
                "top_n": min(top_k, len(chunks)),
            },
            api_key=self._api_key,
        )
        try:
            return [
                replace(chunks[result["index"]], score=float(result["relevance_score"]))
                for result in body["results"][:top_k]
            ]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ProviderError(f"malformed rerank response: {exc}", retryable=False) from exc


@lru_cache
def get_reranker() -> Reranker:
    settings = get_settings()
    if settings.reranker_provider == "cohere":
        assert settings.reranker_model  # noqa: S101  (enforced by Settings validation)
        return CohereCompatibleReranker(
            base_url=settings.reranker_api_base,
            api_key=settings.reranker_api_key,
            model=settings.reranker_model,
        )
    return NoopReranker()

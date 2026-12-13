"""Text -> vectors. One interface, two providers."""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Sequence
from functools import lru_cache
from itertools import pairwise
from typing import Protocol

import httpx

from app.core.config import get_settings
from app.core.http import ProviderError, post_json
from app.models import EMBEDDING_DIM

_WORD = re.compile(r"[a-z0-9]+")


class Embedder(Protocol):
    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one unit-length vector of ``EMBEDDING_DIM`` floats per input text."""
        ...


class HashEmbedder:
    """Feature hashing over words and word pairs. No model, no network, deterministic.

    Texts that share vocabulary land near each other, which is enough to develop and
    test the whole pipeline offline. It has no notion of meaning (synonyms are
    unrelated), so use a real model for anything a person will judge.
    """

    def __init__(self, dimensions: int = EMBEDDING_DIM) -> None:
        self._dimensions = dimensions

    def _vector(self, text: str) -> list[float]:
        words = _WORD.findall(text.lower())
        features = words + [f"{a} {b}" for a, b in pairwise(words)]
        vector = [0.0] * self._dimensions
        for feature in features:
            digest = hashlib.blake2b(feature.encode(), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "big") % self._dimensions
            vector[index] += 1.0 if digest[4] & 1 else -1.0
        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0.0:
            # Cosine distance is undefined for the zero vector, and pgvector won't index it.
            vector[0] = 1.0
            return vector
        return [value / norm for value in vector]

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]


class OpenAICompatibleEmbedder:
    """Any service that implements OpenAI's ``POST /embeddings``."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        model: str,
        send_dimensions: bool = True,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._url = f"{base_url.rstrip('/')}/embeddings"
        self._api_key = api_key
        self._model = model
        self._send_dimensions = send_dimensions
        self._client = client or httpx.AsyncClient(timeout=60.0)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        payload: dict[str, object] = {
            "model": self._model,
            "input": list(texts),
            "encoding_format": "float",
        }
        if self._send_dimensions:
            payload["dimensions"] = EMBEDDING_DIM
        body = await post_json(self._client, self._url, json=payload, api_key=self._api_key)

        try:
            rows = sorted(body["data"], key=lambda row: row["index"])
            vectors = [[float(value) for value in row["embedding"]] for row in rows]
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError(f"malformed embeddings response: {exc}", retryable=False) from exc
        if len(vectors) != len(texts):
            raise ProviderError(
                f"asked for {len(texts)} embeddings, got {len(vectors)}", retryable=False
            )
        wrong = next((len(v) for v in vectors if len(v) != EMBEDDING_DIM), None)
        if wrong is not None:
            raise ProviderError(
                f"model returned {wrong}-dimensional vectors but the database column is "
                f"{EMBEDDING_DIM}; pick a model that supports {EMBEDDING_DIM} dimensions",
                retryable=False,
            )
        return vectors


@lru_cache
def get_embedder() -> Embedder:
    settings = get_settings()
    if settings.embedding_provider == "openai":
        assert settings.embedding_model  # noqa: S101  (enforced by Settings validation)
        return OpenAICompatibleEmbedder(
            base_url=settings.embedding_api_base,
            api_key=settings.embedding_api_key,
            model=settings.embedding_model,
            send_dimensions=settings.embedding_send_dimensions,
        )
    return HashEmbedder()


async def embed_in_batches(
    embedder: Embedder, texts: Sequence[str], batch_size: int
) -> list[list[float]]:
    vectors: list[list[float]] = []
    for start in range(0, len(texts), batch_size):
        vectors.extend(await embedder.embed(texts[start : start + batch_size]))
    return vectors

"""Map the ``[n]`` markers in an answer back to the chunks they point at."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from app.retrieval.search import RetrievedChunk

# [1], [12], and the grouped form [1, 3].
_MARKER = re.compile(r"\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\]")
SNIPPET_CHARS = 240


def cited_numbers(answer: str, source_count: int) -> list[int]:
    """Source numbers the answer cites, in first-use order, without duplicates.

    Numbers outside ``1..source_count`` are dropped: the model invented them.
    """
    seen: dict[int, None] = {}
    for match in _MARKER.finditer(answer):
        for part in match.group(1).split(","):
            number = int(part)
            if 1 <= number <= source_count:
                seen.setdefault(number, None)
    return list(seen)


def source_payload(number: int, source: RetrievedChunk) -> dict[str, Any]:
    snippet = source.content[:SNIPPET_CHARS]
    if len(source.content) > SNIPPET_CHARS:
        snippet = snippet.rsplit(" ", 1)[0] + "…"
    return {
        "number": number,
        "chunk_id": str(source.chunk_id),
        "document_id": str(source.document_id),
        "filename": source.filename,
        "page": source.page,
        "heading": source.heading,
        "snippet": snippet,
    }


def extract_citations(answer: str, sources: Sequence[RetrievedChunk]) -> list[dict[str, Any]]:
    return [
        source_payload(number, sources[number - 1])
        for number in cited_numbers(answer, len(sources))
    ]

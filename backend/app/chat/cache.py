"""Reuse answers to questions that have, in effect, been asked before.

Scope is deliberately narrow, because a wrong cache hit is worse than a slow answer:

* Only first questions of a conversation, over all documents. A follow-up depends on
  its history, and a filtered question on its filter.
* Only within one organization. Entries are keyed by tenant and never shared.
* Only while the documents are unchanged. Each entry records the tenant's
  ``corpus_version``; any upload or delete bumps it, and older entries stop matching.
* Only grounded answers are stored. "I couldn't find that" is never cached, so adding
  the missing document is not masked by a remembered shrug.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models import AnswerCache


async def lookup(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    corpus_version: int,
    query_vector: Sequence[float],
) -> AnswerCache | None:
    """The closest saved question, if it is close enough to count as the same one."""
    distance = AnswerCache.embedding.cosine_distance(query_vector)
    # No approximate index here on purpose: the candidates are one tenant's entries
    # for one corpus version, a small set, and an exact scan can't miss a match.
    row = (
        await db.execute(
            select(AnswerCache, distance.label("distance"))
            .where(
                AnswerCache.tenant_id == tenant_id,
                AnswerCache.corpus_version == corpus_version,
            )
            .order_by(distance)
            .limit(1)
        )
    ).first()
    if row is None or 1.0 - row.distance < get_settings().semantic_cache_threshold:
        return None
    await db.execute(
        update(AnswerCache)
        .where(AnswerCache.id == row.AnswerCache.id)
        .values(hits=AnswerCache.hits + 1)
    )
    return row.AnswerCache


async def store(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    corpus_version: int,
    question: str,
    query_vector: Sequence[float],
    answer: str,
    citations: list[dict[str, Any]],
    model: str,
) -> None:
    """Save an answer and drop entries from older corpus versions. The caller commits."""
    await db.execute(
        delete(AnswerCache).where(
            AnswerCache.tenant_id == tenant_id, AnswerCache.corpus_version < corpus_version
        )
    )
    db.add(
        AnswerCache(
            tenant_id=tenant_id,
            corpus_version=corpus_version,
            question=question,
            embedding=list(query_vector),
            answer=answer,
            citations=citations,
            model=model,
        )
    )

"""Conversations, and the event stream for one answer."""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat import cache
from app.chat.citations import extract_citations, source_payload
from app.chat.generator import AnswerGenerator, GenerationStats
from app.chat.prompt import build_messages
from app.core.errors import NotFoundError, UpstreamError
from app.core.http import ProviderError
from app.core.observability import ANSWER_TTFT, ANSWERS
from app.db.session import scoped_session
from app.ingestion.chunker import estimate_tokens
from app.models import Conversation, Message, MessageRole
from app.retrieval.search import RetrievedChunk
from app.services import usage
from app.services.identity import AuthContext

logger = logging.getLogger("knowledgeos.chat")


def _owned_by(auth: AuthContext) -> tuple:
    """Conversations are private: same organization *and* same user."""
    return (Conversation.tenant_id == auth.tenant.id, Conversation.user_id == auth.user.id)


async def get_conversation(
    db: AsyncSession, *, auth: AuthContext, conversation_id: uuid.UUID
) -> Conversation:
    conversation = await db.scalar(
        select(Conversation).where(Conversation.id == conversation_id, *_owned_by(auth))
    )
    if conversation is None:
        raise NotFoundError("No such conversation.")
    return conversation


async def get_or_create_conversation(
    db: AsyncSession, *, auth: AuthContext, conversation_id: uuid.UUID | None, question: str
) -> Conversation:
    if conversation_id is not None:
        return await get_conversation(db, auth=auth, conversation_id=conversation_id)
    title = " ".join(question.split())
    conversation = Conversation(
        tenant_id=auth.tenant.id,
        user_id=auth.user.id,
        title=title if len(title) <= 80 else title[:79].rstrip() + "…",
    )
    db.add(conversation)
    await db.flush()
    return conversation


async def list_conversations(db: AsyncSession, *, auth: AuthContext) -> list[Conversation]:
    rows = await db.scalars(
        select(Conversation)
        .where(*_owned_by(auth))
        .order_by(Conversation.updated_at.desc(), Conversation.id)
        .limit(100)
    )
    return list(rows)


async def list_messages(db: AsyncSession, *, conversation_id: uuid.UUID) -> list[Message]:
    rows = await db.scalars(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at, Message.id)
    )
    return list(rows)


async def recent_history(
    db: AsyncSession, *, conversation_id: uuid.UUID, limit: int
) -> list[tuple[str, str]]:
    """The last ``limit`` messages as ``(role, content)``, oldest first."""
    if limit == 0:
        return []
    rows = await db.execute(
        select(Message.role, Message.content)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(limit)
    )
    return [(role.value, content) for role, content in reversed(rows.all())]


def add_user_message(db: AsyncSession, conversation: Conversation, question: str) -> None:
    db.add(
        Message(
            conversation_id=conversation.id,
            tenant_id=conversation.tenant_id,
            role=MessageRole.USER,
            content=question,
        )
    )


def sse(event: str, data: dict[str, Any]) -> str:
    """One server-sent event frame."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@dataclass(frozen=True, slots=True)
class AnswerContext:
    """Everything about one question that the answer stream needs besides the sources."""

    tenant_id: uuid.UUID
    user_id: uuid.UUID
    conversation_id: uuid.UUID
    question: str
    search_query: str  # what was searched for; differs from the question on follow-ups
    retrieval_ms: int
    # Set when this answer may be saved for reuse (see app.chat.cache).
    cache_vector: Sequence[float] | None = None
    corpus_version: int = 0


def _milliseconds(since: float) -> int:
    return round((time.perf_counter() - since) * 1000)


async def _save_answer(
    db: AsyncSession, ctx: AnswerContext, answer: str, citations: list[dict[str, Any]]
) -> Message:
    message = Message(
        conversation_id=ctx.conversation_id,
        tenant_id=ctx.tenant_id,
        role=MessageRole.ASSISTANT,
        content=answer,
        citations=citations,
    )
    db.add(message)
    await db.execute(
        update(Conversation)
        .where(Conversation.id == ctx.conversation_id)
        .values(updated_at=func.now())
    )
    return message


def _done(
    ctx: AnswerContext, message: Message, citations: list[dict[str, Any]], **extra: Any
) -> str:
    return sse(
        "done",
        {
            "conversation_id": str(ctx.conversation_id),
            "message_id": str(message.id),
            "citations": citations,
            # False means the answer cites nothing: show it as unverified.
            "grounded": bool(citations),
            **extra,
        },
    )


async def stream_answer(
    ctx: AnswerContext,
    *,
    sources: Sequence[RetrievedChunk],
    history: Sequence[tuple[str, str]],
    generator: AnswerGenerator,
) -> AsyncIterator[str]:
    """Yield SSE frames: ``sources``, then ``token`` repeatedly, then ``done`` or ``error``.

    Sources go first so the UI can show what was found while the answer is still
    being written. The answer is saved only once it is complete.
    """
    started = time.perf_counter()
    yield sse(
        "sources",
        {
            "conversation_id": str(ctx.conversation_id),
            "search_query": ctx.search_query,
            "sources": [source_payload(n, source) for n, source in enumerate(sources, start=1)],
        },
    )

    stats = GenerationStats(model=generator.name)
    fragments: list[str] = []
    ttft_ms: int | None = None
    try:
        async for fragment in generator.stream(
            question=ctx.question, sources=sources, history=history, stats=stats
        ):
            if ttft_ms is None:
                ttft_ms = _milliseconds(started)
            fragments.append(fragment)
            yield sse("token", {"text": fragment})
    except ProviderError as exc:
        logger.warning("answer generation failed: %s", exc)
        ANSWERS.labels("error").inc()
        yield sse("error", {"detail": UpstreamError.detail})
        return

    answer = "".join(fragments).strip()
    citations = extract_citations(answer, sources)

    # Prefer the provider's own token counts. Without them, estimate from the text
    # that was sent and received, and say so in the record.
    estimated = stats.prompt_tokens is None or stats.completion_tokens is None
    if estimated:
        prompt = " ".join(m["content"] for m in build_messages(ctx.question, sources, history))
        prompt_tokens, completion_tokens = estimate_tokens(prompt), estimate_tokens(answer)
    else:
        prompt_tokens, completion_tokens = stats.prompt_tokens, stats.completion_tokens

    # A fresh session: the request's session belongs to the route and may already be
    # closed by the time a streaming response gets here.
    async with scoped_session(ctx.tenant_id) as db:
        message = await _save_answer(db, ctx, answer, citations)
        usage.record(
            db,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            conversation_id=ctx.conversation_id,
            route=stats.route,
            model=stats.model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            tokens_estimated=estimated,
            cost_usd=usage.cost_usd(stats.model, prompt_tokens, completion_tokens),
            retrieval_ms=ctx.retrieval_ms,
            ttft_ms=ttft_ms,
            total_ms=ctx.retrieval_ms + _milliseconds(started),
        )
        if ctx.cache_vector is not None and citations:
            await cache.store(
                db,
                tenant_id=ctx.tenant_id,
                corpus_version=ctx.corpus_version,
                question=ctx.question,
                query_vector=ctx.cache_vector,
                answer=answer,
                citations=citations,
                model=stats.model,
            )
        await db.commit()

    ANSWERS.labels(stats.route).inc()
    if ttft_ms is not None:
        ANSWER_TTFT.observe(ttft_ms / 1000)
    yield _done(ctx, message, citations, model=stats.model, route=stats.route, cached=False)


async def stream_cached(
    ctx: AnswerContext, *, answer: str, citations: list[dict[str, Any]], model: str
) -> AsyncIterator[str]:
    """Replay a saved answer through the same event sequence as a fresh one."""
    started = time.perf_counter()
    yield sse(
        "sources",
        {
            "conversation_id": str(ctx.conversation_id),
            "search_query": ctx.search_query,
            "sources": citations,
        },
    )
    for fragment in re.findall(r"\S+\s*", answer):
        yield sse("token", {"text": fragment})

    async with scoped_session(ctx.tenant_id) as db:
        message = await _save_answer(db, ctx, answer, citations)
        usage.record(
            db,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            conversation_id=ctx.conversation_id,
            route="cache",
            model=model,
            prompt_tokens=0,
            completion_tokens=0,
            tokens_estimated=False,
            cost_usd=Decimal(0),
            retrieval_ms=ctx.retrieval_ms,
            ttft_ms=0,
            total_ms=ctx.retrieval_ms + _milliseconds(started),
        )
        await db.commit()

    ANSWERS.labels("cache").inc()
    yield _done(ctx, message, citations, model=model, route="cache", cached=True)

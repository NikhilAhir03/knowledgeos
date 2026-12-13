import time
import uuid
from collections.abc import AsyncIterator, Sequence

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from app.api.deps import CurrentAuth, DbSession
from app.chat import cache
from app.chat import service as chat
from app.chat.generator import get_generator
from app.chat.rewrite import get_rewriter
from app.chat.service import AnswerContext
from app.core import ratelimit
from app.core.config import get_settings
from app.core.errors import UpstreamError
from app.core.http import ProviderError
from app.ingestion.embeddings import get_embedder
from app.retrieval.service import retrieve
from app.schemas import (
    ChatRequest,
    ConversationDetail,
    ConversationOut,
    MessageOut,
    SearchHit,
    SearchRequest,
)

router = APIRouter(tags=["chat"])


@router.post("/search", response_model=list[SearchHit])
async def search(body: SearchRequest, auth: CurrentAuth, db: DbSession) -> list[SearchHit]:
    """Retrieval only, with ranks from each retriever. For debugging and evaluation."""
    hits = await retrieve(
        db,
        tenant_id=auth.tenant.id,
        query=body.query,
        top_k=body.top_k,
        document_ids=body.document_ids,
    )
    return [SearchHit.model_validate(hit, from_attributes=True) for hit in hits]


@router.post(
    "/chat",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def ask(body: ChatRequest, auth: CurrentAuth, db: DbSession) -> StreamingResponse:
    """Ask a question. The reply is a server-sent event stream:

    - `sources`: the passages retrieved for this question
    - `token`: a fragment of the answer (many of these)
    - `done`: the saved message id and the citations the answer used
    - `error`: generation failed part-way

    Anything that can fail before the first byte (auth, an unknown conversation,
    retrieval) is a normal HTTP error instead.
    """
    settings = get_settings()
    await ratelimit.enforce(
        "chat", str(auth.user.id), limit=settings.rate_limit_chat_per_minute, window_seconds=60
    )
    conversation = await chat.get_or_create_conversation(
        db, auth=auth, conversation_id=body.conversation_id, question=body.question
    )
    history = await chat.recent_history(
        db, conversation_id=conversation.id, limit=settings.chat_history_messages
    )
    started = time.perf_counter()

    def context(search_query: str, cache_vector: Sequence[float] | None = None) -> AnswerContext:
        return AnswerContext(
            tenant_id=auth.tenant.id,
            user_id=auth.user.id,
            conversation_id=conversation.id,
            question=body.question,
            search_query=search_query,
            retrieval_ms=round((time.perf_counter() - started) * 1000),
            cache_vector=cache_vector,
            corpus_version=auth.tenant.corpus_version,
        )

    # A first question over all documents may already have been answered.
    query_vector: list[float] | None = None
    if settings.semantic_cache_enabled and not history and not body.document_ids:
        try:
            [query_vector] = await get_embedder().embed([body.question])
        except ProviderError as exc:
            raise UpstreamError() from exc
        saved = await cache.lookup(
            db,
            tenant_id=auth.tenant.id,
            corpus_version=auth.tenant.corpus_version,
            query_vector=query_vector,
        )
        if saved is not None:
            replay = chat.stream_cached(
                context(body.question),
                answer=saved.answer,
                citations=saved.citations,
                model=saved.model,
            )
            chat.add_user_message(db, conversation, body.question)
            await db.commit()
            return _event_stream(replay)

    # A follow-up ("and for contractors?") is searched as a standalone query.
    search_query = await get_rewriter().rewrite(body.question, history)
    sources = await retrieve(
        db,
        tenant_id=auth.tenant.id,
        query=search_query,
        document_ids=body.document_ids,
        query_vector=query_vector if search_query == body.question else None,
    )
    chat.add_user_message(db, conversation, body.question)
    await db.commit()

    return _event_stream(
        chat.stream_answer(
            context(search_query, cache_vector=query_vector),
            sources=sources,
            history=history,
            generator=get_generator(),
        )
    )


def _event_stream(frames: AsyncIterator[str]) -> StreamingResponse:
    return StreamingResponse(
        frames,
        media_type="text/event-stream",
        # Tell proxies not to cache or buffer, or tokens arrive in one lump at the end.
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/conversations", response_model=list[ConversationOut])
async def list_conversations(auth: CurrentAuth, db: DbSession) -> list[ConversationOut]:
    rows = await chat.list_conversations(db, auth=auth)
    return [ConversationOut.model_validate(row) for row in rows]


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
async def get_conversation(
    conversation_id: uuid.UUID, auth: CurrentAuth, db: DbSession
) -> ConversationDetail:
    conversation = await chat.get_conversation(db, auth=auth, conversation_id=conversation_id)
    messages = await chat.list_messages(db, conversation_id=conversation.id)
    return ConversationDetail(
        **ConversationOut.model_validate(conversation).model_dump(),
        messages=[MessageOut.model_validate(message) for message in messages],
    )

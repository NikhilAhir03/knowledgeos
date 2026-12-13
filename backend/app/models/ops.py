"""Operational records: what each answer cost, and answers saved for reuse."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.knowledge import EMBEDDING_DIM


class UsageEvent(Base):
    """One row per answered question: which model, how many tokens, how long, how much."""

    __tablename__ = "usage_events"
    __table_args__ = (Index("ix_usage_events_tenant_id_created_at", "tenant_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL")
    )
    # How the answer was produced: "single" (one model), "fast" / "strong" (routed),
    # or "cache" (reused, no model call).
    route: Mapped[str] = mapped_column(String(16))
    model: Mapped[str] = mapped_column(String(120))
    prompt_tokens: Mapped[int] = mapped_column(Integer)
    completion_tokens: Mapped[int] = mapped_column(Integer)
    # True when the provider didn't report usage and the counts are our estimate.
    tokens_estimated: Mapped[bool] = mapped_column(Boolean)
    # Null when no price is configured for the model: unknown, which is not zero.
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    retrieval_ms: Mapped[int] = mapped_column(Integer)
    ttft_ms: Mapped[int | None] = mapped_column(Integer)  # time to first token
    total_ms: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AnswerCache(Base):
    """A grounded answer to a first question, reusable until the corpus changes."""

    __tablename__ = "answer_cache"
    __table_args__ = (
        Index("ix_answer_cache_tenant_id_corpus_version", "tenant_id", "corpus_version"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"))
    # The tenant's corpus_version when this was written. Any document becoming ready or
    # being deleted bumps the tenant's counter, which orphans every older entry.
    corpus_version: Mapped[int] = mapped_column(Integer)
    question: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM))
    answer: Mapped[str] = mapped_column(Text)
    citations: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    model: Mapped[str] = mapped_column(String(120))
    hits: Mapped[int] = mapped_column(Integer, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

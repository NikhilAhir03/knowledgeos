"""Import every model here so ``Base.metadata`` is complete for Alembic."""

from app.models.chat import Conversation, Message, MessageRole
from app.models.identity import Invite, Membership, RefreshSession, Role, Tenant, User
from app.models.knowledge import (
    EMBEDDING_DIM,
    Chunk,
    Document,
    DocumentStatus,
    IngestionJob,
    JobStatus,
    Source,
)
from app.models.ops import AnswerCache, UsageEvent

__all__ = [
    "EMBEDDING_DIM",
    "AnswerCache",
    "Chunk",
    "Conversation",
    "Document",
    "DocumentStatus",
    "IngestionJob",
    "Invite",
    "JobStatus",
    "Membership",
    "Message",
    "MessageRole",
    "RefreshSession",
    "Role",
    "Source",
    "Tenant",
    "UsageEvent",
    "User",
]

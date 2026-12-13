import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints

from app.models import DocumentStatus, MessageRole, Role

Password = Annotated[str, StringConstraints(min_length=10, max_length=128)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
OrgName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)]


class SignupRequest(BaseModel):
    email: EmailStr
    password: Password
    full_name: Name
    organization_name: OrgName


class LoginRequest(BaseModel):
    email: EmailStr
    password: str
    # Only needed when the user belongs to more than one organization.
    tenant_slug: str | None = None


class RefreshRequest(BaseModel):
    refresh_token: str


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int  # seconds until the access token expires


class TenantOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    created_at: datetime


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    full_name: str


class MembershipOut(BaseModel):
    tenant: TenantOut
    role: Role


class MeResponse(BaseModel):
    user: UserOut
    tenant: TenantOut
    role: Role
    memberships: list[MembershipOut]


class MemberOut(BaseModel):
    user_id: uuid.UUID
    email: EmailStr
    full_name: str
    role: Role
    joined_at: datetime


class InviteCreate(BaseModel):
    email: EmailStr
    # Ownership is never granted by invite.
    role: Literal[Role.ADMIN, Role.MEMBER] = Role.MEMBER


class InviteOut(BaseModel):
    id: uuid.UUID
    email: EmailStr
    role: Role
    expires_at: datetime
    # Returned once, at creation. In production this goes out by email instead.
    invite_token: str


class AcceptInviteRequest(BaseModel):
    token: str
    # New account: sets the password. Existing account: must match the current one.
    password: Password
    # Required only when the invite creates a new account.
    full_name: Name | None = None


# --- Documents ----------------------------------------------------------------


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    filename: str
    kind: str
    size_bytes: int
    status: DocumentStatus
    error: str | None
    chunk_count: int
    created_at: datetime
    updated_at: datetime


# --- Search and chat ----------------------------------------------------------

Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
DocumentFilter = Annotated[list[uuid.UUID] | None, Field(default=None, max_length=50)]


class SearchRequest(BaseModel):
    query: Question
    top_k: int | None = Field(default=None, ge=1, le=50)
    # Restrict the search to these documents. Ids from other organizations match nothing.
    document_ids: DocumentFilter


class SearchHit(BaseModel):
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    filename: str
    ordinal: int
    content: str
    page: int | None
    heading: str | None
    score: float
    vector_rank: int | None
    keyword_rank: int | None


class ChatRequest(BaseModel):
    question: Question
    # Omit to start a new conversation; its id comes back in the first event.
    conversation_id: uuid.UUID | None = None
    document_ids: DocumentFilter


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    created_at: datetime
    updated_at: datetime


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    role: MessageRole
    content: str
    citations: list[dict[str, Any]]
    created_at: datetime


class ConversationDetail(ConversationOut):
    messages: list[MessageOut]


# --- Usage --------------------------------------------------------------------


class UsageTotals(BaseModel):
    requests: int
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    # Answers produced by a model with no configured price. If non-zero, cost_usd is a floor.
    unpriced_requests: int
    cache_hit_rate: float
    p50_ms: float | None
    p95_ms: float | None
    p50_ttft_ms: float | None


class UsageByDay(BaseModel):
    day: datetime
    requests: int
    cache_hits: int
    cost_usd: float


class UsageByModel(BaseModel):
    model: str
    route: str
    requests: int
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float


class UsageSummary(BaseModel):
    days: int
    totals: UsageTotals
    by_day: list[UsageByDay]
    by_model: list[UsageByModel]


# --- Connections --------------------------------------------------------------


class SourceCreate(BaseModel):
    kind: Literal["google_drive", "notion"]
    name: Name
    # google_drive: {"folder_id": "..."}. notion: {} (it reads every page shared with it).
    config: dict[str, Any] = Field(default_factory=dict)
    # google_drive: {"service_account": {...the key file...}}. notion: {"token": "..."}.
    credentials: dict[str, Any]
    # Sync automatically this often (15 minutes to a week). Omit for manual only.
    sync_interval_minutes: int | None = Field(default=None, ge=15, le=10080)


class SourceOut(BaseModel):
    """A connection as the API shows it. There is deliberately no credentials field."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    name: str
    config: dict[str, Any]
    sync_interval_minutes: int | None
    sync_requested_at: datetime | None
    last_synced_at: datetime | None
    last_error: str | None
    last_result: dict[str, Any] | None
    created_at: datetime

from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration, read from environment variables (and .env in development)."""

    # Works from the repo root or from backend/; real environment variables always win.
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), extra="ignore")

    app_name: str = "KnowledgeOS"
    environment: str = "development"

    database_url: str = "postgresql+asyncpg://knowledgeos:knowledgeos@localhost:5432/knowledgeos"
    redis_url: str = "redis://localhost:6379/0"

    # --- Auth -------------------------------------------------------------------
    # No default on purpose: the app refuses to start without a real secret.
    jwt_secret: str = Field(min_length=32)
    jwt_algorithm: str = "HS256"
    access_token_ttl_minutes: int = 15
    refresh_token_ttl_days: int = 14
    invite_ttl_hours: int = 72

    cors_origins: list[str] = ["http://localhost:3000"]

    # --- Uploads ----------------------------------------------------------------
    storage_dir: str = "./data/uploads"
    max_upload_mb: int = 25

    # --- Chunking ---------------------------------------------------------------
    chunk_max_tokens: int = Field(default=400, ge=50)
    chunk_overlap_tokens: int = Field(default=60, ge=0)

    # --- Embeddings -------------------------------------------------------------
    # "hash" needs no API key and is deterministic: good for development and tests,
    # not for real retrieval quality. "openai" is any OpenAI-compatible /embeddings API.
    embedding_provider: Literal["hash", "openai"] = "hash"
    embedding_model: str | None = None
    embedding_api_base: str = "https://api.openai.com/v1"
    embedding_api_key: str | None = None
    # Ask the API to return vectors of the column's size. Turn off for servers that
    # reject the "dimensions" field; the size is validated either way.
    embedding_send_dimensions: bool = True
    embedding_batch_size: int = Field(default=64, ge=1)

    # --- Ingestion queue --------------------------------------------------------
    job_max_attempts: int = Field(default=4, ge=1)
    job_lease_seconds: int = Field(default=300, ge=1)
    job_backoff_base_seconds: int = Field(default=5, ge=0)
    worker_concurrency: int = Field(default=2, ge=1)
    worker_poll_seconds: float = Field(default=1.0, gt=0)

    # --- Retrieval --------------------------------------------------------------
    retrieval_candidates: int = Field(default=30, ge=1)  # per retriever, before fusion
    retrieval_top_k: int = Field(default=6, ge=1)
    rrf_k: int = Field(default=60, ge=1)
    # "cohere" is any API with Cohere's /rerank request and response shape.
    reranker_provider: Literal["none", "cohere"] = "none"
    reranker_model: str | None = None
    reranker_api_base: str = "https://api.cohere.com/v2"
    reranker_api_key: str | None = None

    # --- Answer generation ------------------------------------------------------
    # "extractive" quotes the best-matching sentences and needs no API key.
    # "openai" is any OpenAI-compatible /chat/completions API.
    llm_provider: Literal["extractive", "openai"] = "extractive"
    llm_model: str | None = None
    llm_api_base: str = "https://api.openai.com/v1"
    llm_api_key: str | None = None
    llm_temperature: float | None = None  # omitted from the request when unset
    chat_history_messages: int = Field(default=6, ge=0)
    # A cheaper model for easy questions and for query rewriting. Setting it turns on
    # routing: simple questions go here, harder ones to LLM_MODEL.
    llm_fast_model: str | None = None
    # Ask the API to report token usage at the end of a stream.
    llm_stream_usage: bool = True
    # How follow-up questions become standalone search queries.
    # "llm" uses LLM_FAST_MODEL (or LLM_MODEL) and needs LLM_PROVIDER=openai.
    query_rewriter: Literal["none", "heuristic", "llm"] = "heuristic"

    # --- Answer cache -----------------------------------------------------------
    # Reuse a saved answer when a new first question is this similar (cosine) to an
    # earlier one and the organization's documents haven't changed since.
    semantic_cache_enabled: bool = True
    semantic_cache_threshold: float = Field(default=0.97, gt=0, le=1)

    # --- Usage and cost ---------------------------------------------------------
    # USD per million tokens, per model, as JSON. Prices change, so none are built in:
    # {"some-model": {"input": 0.15, "output": 0.60}}. Unlisted models record no cost.
    model_prices: dict[str, dict[str, float]] = {}

    # --- Rate limiting ----------------------------------------------------------
    # "redis" shares limits across API processes. "memory" is per process (fine for
    # one process, and for tests). "off" disables limits.
    rate_limit_backend: Literal["redis", "memory", "off"] = "memory"
    rate_limit_login_per_minute: int = Field(default=10, ge=1)
    rate_limit_signup_per_hour: int = Field(default=20, ge=1)
    rate_limit_chat_per_minute: int = Field(default=30, ge=1)
    rate_limit_upload_per_minute: int = Field(default=60, ge=1)
    # Only behind a proxy you control that sets X-Forwarded-For (the bundled web app does).
    trust_forwarded_for: bool = False

    # --- Sessions ---------------------------------------------------------------
    # How long the previous refresh token stays usable after a rotation. Two requests
    # racing to refresh at the same moment would otherwise look like token theft.
    refresh_reuse_grace_seconds: int = Field(default=10, ge=0)

    # --- Connections (Google Drive, Notion) --------------------------------------
    # Encrypts stored connection credentials. A Fernet key:
    #   python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    # If unset, a key is derived from JWT_SECRET, which means rotating JWT_SECRET would
    # make saved credentials unreadable. Set this in production.
    connector_encryption_key: str | None = None
    sync_lease_seconds: int = Field(default=900, ge=1)
    sync_max_items: int = Field(default=500, ge=1)

    # --- Observability ----------------------------------------------------------
    log_format: Literal["text", "json"] = "text"
    # If set, GET /metrics requires "Authorization: Bearer <token>".
    metrics_token: str | None = None

    @model_validator(mode="after")
    def _check_providers(self) -> Self:
        if self.query_rewriter == "llm" and self.llm_provider != "openai":
            raise ValueError("QUERY_REWRITER=llm needs LLM_PROVIDER=openai")
        if self.chunk_overlap_tokens >= self.chunk_max_tokens:
            raise ValueError("CHUNK_OVERLAP_TOKENS must be smaller than CHUNK_MAX_TOKENS")
        required = {
            "embedding": (self.embedding_provider == "openai", "EMBEDDING"),
            "reranker": (self.reranker_provider == "cohere", "RERANKER"),
            "llm": (self.llm_provider == "openai", "LLM"),
        }
        for name, (enabled, prefix) in required.items():
            if enabled and not (
                getattr(self, f"{name}_model") and getattr(self, f"{name}_api_key")
            ):
                raise ValueError(
                    f"{prefix}_MODEL and {prefix}_API_KEY are required when "
                    f"{prefix}_PROVIDER is not the built-in default"
                )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()

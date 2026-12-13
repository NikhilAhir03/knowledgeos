"""Domain errors. Services raise these; ``app.main`` turns them into HTTP responses."""


class DomainError(Exception):
    status_code = 400
    detail = "Request could not be processed."
    headers: dict[str, str] | None = None

    def __init__(self, detail: str | None = None) -> None:
        super().__init__(detail or self.detail)
        if detail:
            self.detail = detail


class AuthError(DomainError):
    status_code = 401
    detail = "Not authenticated."


class PermissionDeniedError(DomainError):
    status_code = 403
    detail = "You don't have permission to do that."


class NotFoundError(DomainError):
    status_code = 404
    detail = "Not found."


class ConflictError(DomainError):
    status_code = 409
    detail = "Conflict."


class InvalidInviteError(DomainError):
    status_code = 400
    detail = "This invite is invalid or has expired."


class PayloadTooLargeError(DomainError):
    status_code = 413
    detail = "The file is too large."


class UnsupportedDocumentError(DomainError):
    status_code = 415
    detail = "Unsupported file type. Upload a .pdf, .docx, .md or .txt file."


class UpstreamError(DomainError):
    """A model provider (embeddings, reranker, LLM) failed or returned nonsense."""

    status_code = 502
    detail = "A model provider is unavailable. Try again shortly."


class RateLimitedError(DomainError):
    status_code = 429

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__(f"Too many requests. Try again in {retry_after_seconds} seconds.")
        self.headers = {"Retry-After": str(retry_after_seconds)}

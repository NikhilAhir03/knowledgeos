import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.routes import auth, chat, documents, health, sources, tenants, usage
from app.core.config import get_settings
from app.core.errors import AuthError, DomainError
from app.core.observability import HTTP_DURATION, HTTP_REQUESTS, configure_logging
from app.db.session import get_engine

configure_logging()
logger = logging.getLogger("knowledgeos.api")


def _route_template(scope: Scope) -> str:
    """The matched route with its parameters put back as placeholders."""
    if scope.get("route") is None:
        return "unmatched"  # 404s share one label instead of one per probed URL
    path = scope["path"]
    for name, value in scope.get("path_params", {}).items():
        path = path.replace(str(value), "{" + name + "}")
    return path


class RequestContextMiddleware:
    """Tag every request with an ID and log one line per request.

    Written as plain ASGI (not ``BaseHTTPMiddleware``) so streamed responses pass
    through untouched, one chunk at a time.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = Headers(scope=scope).get("x-request-id") or uuid.uuid4().hex
        started = time.perf_counter()
        status_code = 500

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            elapsed = time.perf_counter() - started
            # The route template ("/documents/{document_id}"), never the raw path:
            # one label value per endpoint, not one per document.
            route = _route_template(scope)
            HTTP_REQUESTS.labels(scope["method"], route, status_code).inc()
            HTTP_DURATION.labels(scope["method"], route).observe(elapsed)
            logger.info(
                "%s %s -> %s in %.1fms",
                scope["method"],
                scope["path"],
                status_code,
                elapsed * 1000,
                extra={
                    "request_id": request_id,
                    "method": scope["method"],
                    "path": scope["path"],
                    "status": status_code,
                    "duration_ms": round(elapsed * 1000, 1),
                },
            )


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    yield
    await get_engine().dispose()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(RequestContextMiddleware)

    @app.exception_handler(DomainError)
    async def domain_error_handler(_: Request, exc: DomainError) -> JSONResponse:
        headers = {"WWW-Authenticate": "Bearer"} if isinstance(exc, AuthError) else exc.headers
        return JSONResponse(
            status_code=exc.status_code, content={"detail": exc.detail}, headers=headers
        )

    app.include_router(health.router)
    for router in (
        auth.router,
        tenants.router,
        documents.router,
        sources.router,
        chat.router,
        usage.router,
    ):
        app.include_router(router, prefix="/api/v1")
    return app


app = create_app()

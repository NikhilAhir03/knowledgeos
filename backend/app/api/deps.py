"""Shared FastAPI dependencies: database session, current caller, role checks."""

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AuthError, PermissionDeniedError
from app.core.security import TokenError, decode_token
from app.db.session import get_db, set_tenant
from app.models import Role
from app.services import identity
from app.services.identity import AuthContext

_bearer = HTTPBearer(auto_error=False)

DbSession = Annotated[AsyncSession, Depends(get_db)]


async def get_auth_context(
    db: DbSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> AuthContext:
    if credentials is None:
        raise AuthError()
    try:
        payload = decode_token(credentials.credentials, expected_type="access")
    except TokenError as exc:
        raise AuthError("Invalid or expired token.") from exc

    context = await identity.load_auth_context(
        db, user_id=payload.user_id, tenant_id=payload.tenant_id
    )
    if context is None:
        raise AuthError("Invalid or expired token.")
    # Everything this request does from here on is confined to its tenant by Postgres.
    await set_tenant(db, context.tenant.id)
    return context


CurrentAuth = Annotated[AuthContext, Depends(get_auth_context)]


def require_role(*allowed: Role) -> Callable[[AuthContext], Awaitable[AuthContext]]:
    """Dependency factory: ``Depends(require_role(Role.OWNER, Role.ADMIN))``."""

    async def check(context: CurrentAuth) -> AuthContext:
        if context.role not in allowed:
            raise PermissionDeniedError()
        return context

    return check


AdminAuth = Annotated[AuthContext, Depends(require_role(Role.OWNER, Role.ADMIN))]

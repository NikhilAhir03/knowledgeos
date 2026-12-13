"""Password hashing, JWT issue/verify, and invite-token helpers."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.core.config import get_settings

TokenType = Literal["access", "refresh"]

_hasher = PasswordHasher()
# Verified against when the account doesn't exist, so a login attempt takes the
# same time whether or not the email is registered.
_DUMMY_HASH = _hasher.hash("knowledgeos-timing-equaliser")


class TokenError(Exception):
    """The token is missing claims, expired, tampered with, or of the wrong type."""


@dataclass(frozen=True, slots=True)
class TokenPayload:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    token_type: TokenType
    jti: str
    session_id: uuid.UUID | None = None  # refresh tokens only


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    """Check a password. Pass ``None`` as the hash for an unknown account."""
    try:
        _hasher.verify(password_hash or _DUMMY_HASH, password)
    except (VerificationError, InvalidHashError):
        return False
    return password_hash is not None


def token_ttl(token_type: TokenType) -> timedelta:
    settings = get_settings()
    if token_type == "access":
        return timedelta(minutes=settings.access_token_ttl_minutes)
    return timedelta(days=settings.refresh_token_ttl_days)


def new_jti() -> str:
    return uuid.uuid4().hex


def create_token(
    *,
    user_id: uuid.UUID,
    tenant_id: uuid.UUID,
    token_type: TokenType,
    session_id: uuid.UUID | None = None,
    jti: str | None = None,
) -> str:
    settings = get_settings()
    now = datetime.now(UTC)
    claims = {
        "sub": str(user_id),
        "tid": str(tenant_id),
        "typ": token_type,
        "iat": now,
        "exp": now + token_ttl(token_type),
        "jti": jti or new_jti(),
    }
    if session_id is not None:
        claims["sid"] = str(session_id)
    return jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_token(token: str, *, expected_type: TokenType) -> TokenPayload:
    settings = get_settings()
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "tid", "typ", "exp", "jti"]},
        )
        payload = TokenPayload(
            user_id=uuid.UUID(claims["sub"]),
            tenant_id=uuid.UUID(claims["tid"]),
            token_type=claims["typ"],
            jti=str(claims["jti"]),
            session_id=uuid.UUID(claims["sid"]) if "sid" in claims else None,
        )
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise TokenError(str(exc)) from exc
    if payload.token_type != expected_type:
        raise TokenError(f"expected a {expected_type} token")
    if expected_type == "refresh" and payload.session_id is None:
        raise TokenError("refresh token has no session")
    return payload


def new_invite_token() -> tuple[str, str]:
    """Return ``(raw_token, token_hash)``. Only the hash is stored."""
    raw = secrets.token_urlsafe(32)
    return raw, hash_invite_token(raw)


def hash_invite_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()

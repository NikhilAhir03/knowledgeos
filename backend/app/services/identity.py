"""Accounts, organizations, memberships, and invites.

Every function that touches tenant-owned data takes a ``tenant_id`` and filters on it.
Routes never query the database directly, so this module is the single place to audit
for tenant isolation.
"""

from __future__ import annotations

import asyncio
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import (
    AuthError,
    ConflictError,
    DomainError,
    InvalidInviteError,
    NotFoundError,
    PermissionDeniedError,
)
from app.core.security import (
    TokenError,
    create_token,
    decode_token,
    hash_invite_token,
    hash_password,
    new_invite_token,
    new_jti,
    token_ttl,
    verify_password,
)
from app.models import Invite, Membership, RefreshSession, Role, Tenant, User
from app.schemas import TokenPair

_INVALID_LOGIN = "Invalid email or password."


@dataclass(frozen=True, slots=True)
class AuthContext:
    """Who is calling, and on behalf of which organization."""

    user: User
    tenant: Tenant
    role: Role


def normalize_email(email: str) -> str:
    return email.strip().lower()


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48] or "org"


async def _unique_slug(db: AsyncSession, name: str) -> str:
    base = slugify(name)
    slug = base
    for _ in range(5):
        taken = await db.scalar(select(Tenant.id).where(Tenant.slug == slug))
        if not taken:
            return slug
        slug = f"{base}-{secrets.token_hex(3)}"
    return f"{base}-{secrets.token_hex(8)}"


def _token_pair(session: RefreshSession) -> TokenPair:
    return TokenPair(
        access_token=create_token(
            user_id=session.user_id, tenant_id=session.tenant_id, token_type="access"
        ),
        refresh_token=create_token(
            user_id=session.user_id,
            tenant_id=session.tenant_id,
            token_type="refresh",
            session_id=session.id,
            jti=session.current_jti,
        ),
        expires_in=int(token_ttl("access").total_seconds()),
    )


async def start_session(db: AsyncSession, *, user_id: uuid.UUID, tenant_id: uuid.UUID) -> TokenPair:
    """Begin a signed-in session and return its first token pair."""
    session = RefreshSession(
        id=uuid.uuid4(),
        user_id=user_id,
        tenant_id=tenant_id,
        current_jti=new_jti(),
        expires_at=datetime.now(UTC) + token_ttl("refresh"),
    )
    db.add(session)
    await db.commit()
    return _token_pair(session)


async def rotate_session(db: AsyncSession, *, refresh_token: str) -> TokenPair:
    """Trade a refresh token for a new pair. The old refresh token stops working.

    Presenting a token that was already rotated away means two parties hold tokens
    from the same session, so the session is revoked for both. The one exception is
    the token replaced moments ago: parallel requests refreshing together is ordinary,
    and they all receive the same current token instead of racing each other.
    """
    invalid = AuthError("Invalid or expired token.")
    try:
        payload = decode_token(refresh_token, expected_type="refresh")
    except TokenError as exc:
        raise invalid from exc

    session = await db.scalar(
        select(RefreshSession).where(RefreshSession.id == payload.session_id).with_for_update()
    )
    now = datetime.now(UTC)
    if session is None or session.revoked_at is not None or session.expires_at <= now:
        await db.rollback()
        raise invalid
    # The membership may have been removed since the session began.
    if await load_auth_context(db, user_id=session.user_id, tenant_id=session.tenant_id) is None:
        session.revoked_at = now
        await db.commit()
        raise invalid

    grace = timedelta(seconds=get_settings().refresh_reuse_grace_seconds)
    if payload.jti == session.current_jti:
        session.previous_jti, session.current_jti = session.current_jti, new_jti()
        session.rotated_at = now
        session.expires_at = now + token_ttl("refresh")
    elif (
        payload.jti == session.previous_jti
        and session.rotated_at is not None
        and now - session.rotated_at <= grace
    ):
        pass  # a concurrent refresh already rotated; hand out the same current token
    else:
        session.revoked_at = now
        await db.commit()
        raise AuthError("This session was ended because its token was used twice. Sign in again.")
    await db.commit()
    return _token_pair(session)


async def end_session(db: AsyncSession, *, refresh_token: str) -> None:
    """Sign out: revoke the session the token belongs to. Never fails."""
    try:
        payload = decode_token(refresh_token, expected_type="refresh")
    except TokenError:
        return
    await db.execute(
        update(RefreshSession)
        .where(RefreshSession.id == payload.session_id, RefreshSession.revoked_at.is_(None))
        .values(revoked_at=func.now())
    )
    await db.commit()


async def signup(
    db: AsyncSession, *, email: str, password: str, full_name: str, organization_name: str
) -> tuple[User, Tenant]:
    """Create a user, their organization, and an owner membership in one transaction."""
    email = normalize_email(email)
    if await db.scalar(select(User.id).where(User.email == email)):
        raise ConflictError("An account with this email already exists.")

    # Argon2 is deliberately slow; keep it off the event loop.
    password_hash = await asyncio.to_thread(hash_password, password)
    user = User(email=email, full_name=full_name, password_hash=password_hash)
    tenant = Tenant(name=organization_name, slug=await _unique_slug(db, organization_name))
    try:
        db.add_all([user, tenant])
        await db.flush()
        db.add(Membership(user_id=user.id, tenant_id=tenant.id, role=Role.OWNER))
        await db.commit()
    except IntegrityError as exc:  # lost a race on email or slug
        await db.rollback()
        raise ConflictError("An account with this email already exists.") from exc
    return user, tenant


async def authenticate(
    db: AsyncSession, *, email: str, password: str, tenant_slug: str | None = None
) -> Membership:
    """Check credentials and pick the organization the session is scoped to."""
    user = await db.scalar(select(User).where(User.email == normalize_email(email)))
    password_ok = await asyncio.to_thread(
        verify_password, password, user.password_hash if user else None
    )
    if user is None or not password_ok or not user.is_active:
        raise AuthError(_INVALID_LOGIN)

    stmt = select(Membership).where(Membership.user_id == user.id)
    if tenant_slug:
        stmt = stmt.join(Tenant, Tenant.id == Membership.tenant_id).where(
            Tenant.slug == tenant_slug
        )
    membership = await db.scalar(stmt.order_by(Membership.created_at, Membership.id).limit(1))
    if membership is None:
        # Same message as a bad password: don't reveal which organizations exist.
        raise AuthError(_INVALID_LOGIN)
    return membership


async def load_auth_context(
    db: AsyncSession, *, user_id: uuid.UUID, tenant_id: uuid.UUID
) -> AuthContext | None:
    """Resolve a token's claims against the database.

    The role comes from the membership row, not the token, so a role change or a
    removal takes effect on the very next request rather than at token expiry.
    """
    row = (
        await db.execute(
            select(User, Tenant, Membership.role)
            .join(Membership, Membership.user_id == User.id)
            .join(Tenant, Tenant.id == Membership.tenant_id)
            .where(User.id == user_id, Tenant.id == tenant_id, User.is_active)
        )
    ).one_or_none()
    if row is None:
        return None
    user, tenant, role = row
    return AuthContext(user=user, tenant=tenant, role=role)


async def list_memberships(db: AsyncSession, *, user_id: uuid.UUID) -> list[tuple[Tenant, Role]]:
    rows = await db.execute(
        select(Tenant, Membership.role)
        .join(Membership, Membership.tenant_id == Tenant.id)
        .where(Membership.user_id == user_id)
        .order_by(Membership.created_at, Membership.id)
    )
    return [(tenant, role) for tenant, role in rows]


async def list_members(db: AsyncSession, *, tenant_id: uuid.UUID) -> list[tuple[User, Membership]]:
    rows = await db.execute(
        select(User, Membership)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.tenant_id == tenant_id)
        .order_by(Membership.created_at, Membership.id)
    )
    return [(user, membership) for user, membership in rows]


async def create_invite(
    db: AsyncSession, *, tenant_id: uuid.UUID, invited_by: User, email: str, role: Role
) -> tuple[Invite, str]:
    """Create an invite and return it with the raw token (shown once)."""
    email = normalize_email(email)
    already_member = await db.scalar(
        select(Membership.id)
        .join(User, User.id == Membership.user_id)
        .where(Membership.tenant_id == tenant_id, User.email == email)
    )
    if already_member:
        raise ConflictError("This person is already a member of the organization.")

    raw_token, token_hash = new_invite_token()
    invite = Invite(
        tenant_id=tenant_id,
        email=email,
        role=role,
        token_hash=token_hash,
        invited_by_id=invited_by.id,
        expires_at=datetime.now(UTC) + timedelta(hours=get_settings().invite_ttl_hours),
    )
    db.add(invite)
    await db.commit()
    return invite, raw_token


async def accept_invite(
    db: AsyncSession, *, token: str, password: str, full_name: str | None
) -> Membership:
    """Redeem an invite: create the account if needed, then add the membership."""
    invite = await db.scalar(
        select(Invite).where(Invite.token_hash == hash_invite_token(token)).with_for_update()
    )
    now = datetime.now(UTC)
    if invite is None or invite.accepted_at is not None or invite.expires_at <= now:
        raise InvalidInviteError()

    user = await db.scalar(select(User).where(User.email == invite.email))
    if user is None:
        if not full_name:
            raise DomainError("full_name is required to create a new account.")
        password_hash = await asyncio.to_thread(hash_password, password)
        user = User(email=invite.email, full_name=full_name, password_hash=password_hash)
        db.add(user)
    else:
        # An existing account proves ownership with its current password.
        password_ok = await asyncio.to_thread(verify_password, password, user.password_hash)
        if not password_ok or not user.is_active:
            raise AuthError(_INVALID_LOGIN)

    try:
        await db.flush()
        membership = Membership(user_id=user.id, tenant_id=invite.tenant_id, role=invite.role)
        db.add(membership)
        invite.accepted_at = now
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise ConflictError("This person is already a member of the organization.") from exc
    return membership


async def remove_member(db: AsyncSession, *, actor: AuthContext, user_id: uuid.UUID) -> None:
    """Remove someone from the actor's organization.

    Owners can remove admins and members. Admins can remove members. Nobody removes
    an owner here (ownership transfer is a separate, deliberate flow).
    """
    target = await db.scalar(
        select(Membership).where(
            Membership.tenant_id == actor.tenant.id, Membership.user_id == user_id
        )
    )
    if target is None:
        # Also the answer for a user who exists in a *different* organization.
        raise NotFoundError("No such member in this organization.")
    if target.role == Role.OWNER:
        raise PermissionDeniedError("The owner can't be removed.")
    if actor.role == Role.ADMIN and target.role != Role.MEMBER:
        raise PermissionDeniedError("Admins can only remove members.")

    await db.execute(delete(Membership).where(Membership.id == target.id))
    await db.commit()

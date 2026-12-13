from fastapi import APIRouter, Request, Response, status

from app.api.deps import CurrentAuth, DbSession
from app.core import ratelimit
from app.core.config import get_settings
from app.schemas import (
    AcceptInviteRequest,
    LoginRequest,
    MembershipOut,
    MeResponse,
    RefreshRequest,
    SignupRequest,
    TenantOut,
    TokenPair,
    UserOut,
)
from app.services import identity

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/signup", response_model=TokenPair, status_code=status.HTTP_201_CREATED)
async def signup(body: SignupRequest, request: Request, db: DbSession) -> TokenPair:
    """Create an account and a new organization owned by it."""
    await ratelimit.enforce(
        "signup",
        ratelimit.client_ip(request),
        limit=get_settings().rate_limit_signup_per_hour,
        window_seconds=3600,
    )
    user, tenant = await identity.signup(
        db,
        email=body.email,
        password=body.password,
        full_name=body.full_name,
        organization_name=body.organization_name,
    )
    return await identity.start_session(db, user_id=user.id, tenant_id=tenant.id)


async def _limit_password_attempts(request: Request, subject: str) -> None:
    # Per address *and* account: one address can't hammer an account, and a spray
    # across many accounts from one address gets a separate budget for each.
    await ratelimit.enforce(
        "login",
        f"{ratelimit.client_ip(request)}:{subject}",
        limit=get_settings().rate_limit_login_per_minute,
        window_seconds=60,
    )


@router.post("/login", response_model=TokenPair)
async def login(body: LoginRequest, request: Request, db: DbSession) -> TokenPair:
    await _limit_password_attempts(request, identity.normalize_email(body.email))
    membership = await identity.authenticate(
        db, email=body.email, password=body.password, tenant_slug=body.tenant_slug
    )
    return await identity.start_session(
        db, user_id=membership.user_id, tenant_id=membership.tenant_id
    )


@router.post("/refresh", response_model=TokenPair)
async def refresh(body: RefreshRequest, db: DbSession) -> TokenPair:
    """Trade a refresh token for a new pair. The token just used stops working."""
    return await identity.rotate_session(db, refresh_token=body.refresh_token)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(body: RefreshRequest, db: DbSession) -> Response:
    """End the session this refresh token belongs to. Always succeeds."""
    await identity.end_session(db, refresh_token=body.refresh_token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/accept-invite", response_model=TokenPair)
async def accept_invite(body: AcceptInviteRequest, request: Request, db: DbSession) -> TokenPair:
    """Join an organization with an invite token, creating the account if it's new."""
    await _limit_password_attempts(request, "invite")
    membership = await identity.accept_invite(
        db, token=body.token, password=body.password, full_name=body.full_name
    )
    return await identity.start_session(
        db, user_id=membership.user_id, tenant_id=membership.tenant_id
    )


@router.get("/me", response_model=MeResponse)
async def me(auth: CurrentAuth, db: DbSession) -> MeResponse:
    memberships = await identity.list_memberships(db, user_id=auth.user.id)
    return MeResponse(
        user=UserOut.model_validate(auth.user),
        tenant=TenantOut.model_validate(auth.tenant),
        role=auth.role,
        memberships=[
            MembershipOut(tenant=TenantOut.model_validate(tenant), role=role)
            for tenant, role in memberships
        ],
    )

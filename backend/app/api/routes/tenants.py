import uuid

from fastapi import APIRouter, status

from app.api.deps import AdminAuth, CurrentAuth, DbSession
from app.models import Role
from app.schemas import InviteCreate, InviteOut, MemberOut, TenantOut
from app.services import identity

# Everything here is scoped to the organization in the caller's token. There is
# deliberately no ``/tenants/{id}`` route: a caller can't even name another tenant.
router = APIRouter(prefix="/tenants/current", tags=["tenants"])


@router.get("", response_model=TenantOut)
async def current_tenant(auth: CurrentAuth) -> TenantOut:
    return TenantOut.model_validate(auth.tenant)


@router.get("/members", response_model=list[MemberOut])
async def list_members(auth: CurrentAuth, db: DbSession) -> list[MemberOut]:
    members = await identity.list_members(db, tenant_id=auth.tenant.id)
    return [
        MemberOut(
            user_id=user.id,
            email=user.email,
            full_name=user.full_name,
            role=membership.role,
            joined_at=membership.created_at,
        )
        for user, membership in members
    ]


@router.post("/invites", response_model=InviteOut, status_code=status.HTTP_201_CREATED)
async def create_invite(body: InviteCreate, auth: AdminAuth, db: DbSession) -> InviteOut:
    invite, raw_token = await identity.create_invite(
        db,
        tenant_id=auth.tenant.id,
        invited_by=auth.user,
        email=body.email,
        role=Role(body.role),
    )
    return InviteOut(
        id=invite.id,
        email=invite.email,
        role=invite.role,
        expires_at=invite.expires_at,
        invite_token=raw_token,
    )


@router.delete("/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(user_id: uuid.UUID, auth: AdminAuth, db: DbSession) -> None:
    await identity.remove_member(db, actor=auth, user_id=user_id)

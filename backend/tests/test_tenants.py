from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import update

from app.db.session import get_sessionmaker
from app.models import Invite
from tests.helpers import PASSWORD, bearer, invite, join, signup

BASE = "/api/v1/tenants/current"


async def test_current_tenant(client: AsyncClient) -> None:
    tokens = await signup(client, organization_name="Acme")
    response = await client.get(BASE, headers=bearer(tokens["access_token"]))
    assert response.status_code == 200
    assert response.json()["slug"] == "acme"


async def test_invite_creates_a_new_account_in_the_org(client: AsyncClient) -> None:
    owner = await signup(client, email="owner@acme.test")
    token = await invite(client, owner["access_token"], "dev@acme.test", role="admin")

    joined = await join(client, token, full_name="Dev Patel")

    me = (await client.get("/api/v1/auth/me", headers=bearer(joined["access_token"]))).json()
    assert me["user"]["email"] == "dev@acme.test"
    assert me["role"] == "admin"

    members = (await client.get(f"{BASE}/members", headers=bearer(owner["access_token"]))).json()
    assert [(m["email"], m["role"]) for m in members] == [
        ("owner@acme.test", "owner"),
        ("dev@acme.test", "admin"),
    ]


async def test_new_account_invite_requires_a_name(client: AsyncClient) -> None:
    owner = await signup(client)
    token = await invite(client, owner["access_token"], "dev@acme.test")
    response = await client.post(
        "/api/v1/auth/accept-invite", json={"token": token, "password": PASSWORD}
    )
    assert response.status_code == 400


async def test_existing_user_can_join_a_second_org_and_choose_it_at_login(
    client: AsyncClient,
) -> None:
    acme = await signup(client, email="owner@acme.test", organization_name="Acme")
    await signup(client, email="sam@globex.test", organization_name="Globex")

    token = await invite(client, acme["access_token"], "sam@globex.test")
    await join(client, token, full_name=None)  # existing account: password only

    default = await client.post(
        "/api/v1/auth/login", json={"email": "sam@globex.test", "password": PASSWORD}
    )
    chosen = await client.post(
        "/api/v1/auth/login",
        json={"email": "sam@globex.test", "password": PASSWORD, "tenant_slug": "acme"},
    )
    me_default = (
        await client.get("/api/v1/auth/me", headers=bearer(default.json()["access_token"]))
    ).json()
    me_chosen = (
        await client.get("/api/v1/auth/me", headers=bearer(chosen.json()["access_token"]))
    ).json()

    assert (me_default["tenant"]["slug"], me_default["role"]) == ("globex", "owner")
    assert (me_chosen["tenant"]["slug"], me_chosen["role"]) == ("acme", "member")
    assert {m["tenant"]["slug"] for m in me_chosen["memberships"]} == {"acme", "globex"}


async def test_existing_user_must_prove_their_password_to_accept(client: AsyncClient) -> None:
    acme = await signup(client, email="owner@acme.test", organization_name="Acme")
    await signup(client, email="sam@globex.test", organization_name="Globex")
    token = await invite(client, acme["access_token"], "sam@globex.test")

    response = await client.post(
        "/api/v1/auth/accept-invite", json={"token": token, "password": "someone-elses-guess"}
    )
    assert response.status_code == 401


async def test_invite_is_single_use(client: AsyncClient) -> None:
    owner = await signup(client)
    token = await invite(client, owner["access_token"], "dev@acme.test")
    await join(client, token)

    again = await client.post(
        "/api/v1/auth/accept-invite",
        json={"token": token, "password": PASSWORD, "full_name": "Dev"},
    )
    assert again.status_code == 400


async def test_expired_invite_is_rejected(client: AsyncClient) -> None:
    owner = await signup(client)
    token = await invite(client, owner["access_token"], "dev@acme.test")
    async with get_sessionmaker()() as session:
        await session.execute(
            update(Invite).values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
        )
        await session.commit()

    response = await client.post(
        "/api/v1/auth/accept-invite",
        json={"token": token, "password": PASSWORD, "full_name": "Dev"},
    )
    assert response.status_code == 400


async def test_unknown_invite_token_is_rejected(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/accept-invite",
        json={"token": "not-a-real-token", "password": PASSWORD, "full_name": "Dev"},
    )
    assert response.status_code == 400


async def test_members_cannot_invite(client: AsyncClient) -> None:
    owner = await signup(client)
    member = await join(client, await invite(client, owner["access_token"], "dev@acme.test"))
    response = await client.post(
        f"{BASE}/invites",
        json={"email": "friend@acme.test"},
        headers=bearer(member["access_token"]),
    )
    assert response.status_code == 403


async def test_ownership_cannot_be_granted_by_invite(client: AsyncClient) -> None:
    owner = await signup(client)
    response = await client.post(
        f"{BASE}/invites",
        json={"email": "dev@acme.test", "role": "owner"},
        headers=bearer(owner["access_token"]),
    )
    assert response.status_code == 422


async def test_cannot_invite_an_existing_member(client: AsyncClient) -> None:
    owner = await signup(client, email="owner@acme.test")
    response = await client.post(
        f"{BASE}/invites",
        json={"email": "owner@acme.test"},
        headers=bearer(owner["access_token"]),
    )
    assert response.status_code == 409


async def test_removal_rules(client: AsyncClient) -> None:
    owner = await signup(client, email="owner@acme.test")
    admin = await join(
        client, await invite(client, owner["access_token"], "admin@acme.test", role="admin")
    )
    await join(client, await invite(client, owner["access_token"], "member@acme.test"))

    members = (await client.get(f"{BASE}/members", headers=bearer(owner["access_token"]))).json()
    ids = {m["email"]: m["user_id"] for m in members}

    async def remove(actor: dict, email: str) -> int:
        response = await client.delete(
            f"{BASE}/members/{ids[email]}", headers=bearer(actor["access_token"])
        )
        return response.status_code

    assert await remove(admin, "owner@acme.test") == 403  # nobody removes the owner
    assert await remove(admin, "admin@acme.test") == 403  # admins only remove members
    assert await remove(admin, "member@acme.test") == 204
    assert await remove(owner, "admin@acme.test") == 204
    assert await remove(owner, "member@acme.test") == 404  # already gone

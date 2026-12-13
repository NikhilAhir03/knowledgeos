"""Tenant isolation: the tests that matter most in a multi-tenant system.

Each one sets up two organizations and checks that a caller from one cannot read,
change, or even confirm the existence of anything in the other.
"""

import uuid

from httpx import AsyncClient

from app.core.security import create_token
from tests.helpers import bearer, invite, join, signup

BASE = "/api/v1/tenants/current"


async def _two_orgs(client: AsyncClient) -> tuple[dict, dict]:
    acme = await signup(client, email="owner@acme.test", organization_name="Acme")
    globex = await signup(client, email="owner@globex.test", organization_name="Globex")
    return acme, globex


async def _members(client: AsyncClient, tokens: dict) -> list[dict]:
    response = await client.get(f"{BASE}/members", headers=bearer(tokens["access_token"]))
    assert response.status_code == 200
    return response.json()


async def test_member_lists_never_cross_tenants(client: AsyncClient) -> None:
    acme, globex = await _two_orgs(client)
    await join(client, await invite(client, acme["access_token"], "dev@acme.test"))

    assert {m["email"] for m in await _members(client, acme)} == {
        "owner@acme.test",
        "dev@acme.test",
    }
    assert {m["email"] for m in await _members(client, globex)} == {"owner@globex.test"}


async def test_cannot_remove_a_user_from_another_tenant(client: AsyncClient) -> None:
    acme, globex = await _two_orgs(client)
    dev = await join(client, await invite(client, globex["access_token"], "dev@globex.test"))
    dev_id = next(
        m["user_id"] for m in await _members(client, globex) if m["email"] == "dev@globex.test"
    )

    response = await client.delete(f"{BASE}/members/{dev_id}", headers=bearer(acme["access_token"]))

    # 404, not 403: Acme's owner learns nothing about whether that user exists.
    assert response.status_code == 404
    still_works = await client.get(BASE, headers=bearer(dev["access_token"]))
    assert still_works.status_code == 200


async def test_valid_signature_is_not_enough_without_a_membership(client: AsyncClient) -> None:
    """A correctly signed token naming a tenant the user isn't in must be refused."""
    acme, globex = await _two_orgs(client)
    acme_owner_id = (await _members(client, acme))[0]["user_id"]
    globex_tenant = (await client.get(BASE, headers=bearer(globex["access_token"]))).json()

    crossed = create_token(
        user_id=uuid.UUID(acme_owner_id),
        tenant_id=uuid.UUID(globex_tenant["id"]),
        token_type="access",
    )

    response = await client.get(f"{BASE}/members", headers=bearer(crossed))
    assert response.status_code == 401


async def test_removed_member_loses_access_immediately(client: AsyncClient) -> None:
    owner = await signup(client, email="owner@acme.test")
    dev = await join(client, await invite(client, owner["access_token"], "dev@acme.test"))
    dev_id = next(
        m["user_id"] for m in await _members(client, owner) if m["email"] == "dev@acme.test"
    )
    assert (await client.get(BASE, headers=bearer(dev["access_token"]))).status_code == 200

    removed = await client.delete(f"{BASE}/members/{dev_id}", headers=bearer(owner["access_token"]))
    assert removed.status_code == 204

    # The access token hasn't expired, but the membership behind it is gone.
    assert (await client.get(BASE, headers=bearer(dev["access_token"]))).status_code == 401
    refresh = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": dev["refresh_token"]}
    )
    assert refresh.status_code == 401


async def test_invite_only_grants_access_to_the_inviting_tenant(client: AsyncClient) -> None:
    acme, globex = await _two_orgs(client)
    dev = await join(client, await invite(client, acme["access_token"], "dev@acme.test"))

    me = (await client.get("/api/v1/auth/me", headers=bearer(dev["access_token"]))).json()
    assert [m["tenant"]["slug"] for m in me["memberships"]] == ["acme"]
    assert "dev@acme.test" not in {m["email"] for m in await _members(client, globex)}


async def test_login_to_an_org_you_are_not_in_fails_like_a_bad_password(
    client: AsyncClient,
) -> None:
    await _two_orgs(client)
    response = await client.post(
        "/api/v1/auth/login",
        json={
            "email": "owner@acme.test",
            "password": "correct-horse-battery",
            "tenant_slug": "globex",
        },
    )
    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid email or password."}

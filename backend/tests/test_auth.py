from datetime import UTC, datetime, timedelta

import jwt
from httpx import AsyncClient

from app.core.config import get_settings
from tests.helpers import PASSWORD, bearer, signup

ME = "/api/v1/auth/me"


async def test_signup_creates_user_org_and_owner_membership(client: AsyncClient) -> None:
    tokens = await signup(client, email="Asha@Acme.test", organization_name="Acme Corp")
    assert tokens["token_type"] == "bearer"
    assert tokens["expires_in"] == get_settings().access_token_ttl_minutes * 60

    me = (await client.get(ME, headers=bearer(tokens["access_token"]))).json()
    assert me["user"]["email"] == "asha@acme.test"  # normalised to lowercase
    assert me["tenant"]["name"] == "Acme Corp"
    assert me["tenant"]["slug"] == "acme-corp"
    assert me["role"] == "owner"
    assert [m["tenant"]["slug"] for m in me["memberships"]] == ["acme-corp"]


async def test_signup_rejects_duplicate_email_case_insensitively(client: AsyncClient) -> None:
    await signup(client, email="asha@acme.test")
    response = await client.post(
        "/api/v1/auth/signup",
        json={
            "email": "ASHA@acme.test",
            "password": PASSWORD,
            "full_name": "Asha",
            "organization_name": "Other",
        },
    )
    assert response.status_code == 409


async def test_signup_rejects_short_password(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/signup",
        json={
            "email": "asha@acme.test",
            "password": "short",
            "full_name": "Asha",
            "organization_name": "Acme",
        },
    )
    assert response.status_code == 422


async def test_same_org_name_gets_a_distinct_slug(client: AsyncClient) -> None:
    first = await signup(client, email="a@one.test", organization_name="Acme")
    second = await signup(client, email="b@two.test", organization_name="Acme")
    slug_one = (await client.get(ME, headers=bearer(first["access_token"]))).json()["tenant"]
    slug_two = (await client.get(ME, headers=bearer(second["access_token"]))).json()["tenant"]
    assert slug_one["slug"] == "acme"
    assert slug_two["slug"].startswith("acme-")
    assert slug_one["id"] != slug_two["id"]


async def test_login_with_correct_password(client: AsyncClient) -> None:
    await signup(client, email="asha@acme.test")
    response = await client.post(
        "/api/v1/auth/login", json={"email": "asha@acme.test", "password": PASSWORD}
    )
    assert response.status_code == 200
    me = await client.get(ME, headers=bearer(response.json()["access_token"]))
    assert me.status_code == 200


async def test_login_failures_are_indistinguishable(client: AsyncClient) -> None:
    await signup(client, email="asha@acme.test")
    wrong_password = await client.post(
        "/api/v1/auth/login", json={"email": "asha@acme.test", "password": "not-the-password"}
    )
    unknown_email = await client.post(
        "/api/v1/auth/login", json={"email": "nobody@acme.test", "password": PASSWORD}
    )
    assert wrong_password.status_code == unknown_email.status_code == 401
    assert wrong_password.json() == unknown_email.json()


async def test_refresh_issues_a_working_token_pair(client: AsyncClient) -> None:
    tokens = await signup(client)
    response = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )
    assert response.status_code == 200
    me = await client.get(ME, headers=bearer(response.json()["access_token"]))
    assert me.status_code == 200


async def test_token_types_are_not_interchangeable(client: AsyncClient) -> None:
    tokens = await signup(client)
    refresh_as_access = await client.get(ME, headers=bearer(tokens["refresh_token"]))
    access_as_refresh = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": tokens["access_token"]}
    )
    assert refresh_as_access.status_code == 401
    assert access_as_refresh.status_code == 401


async def test_missing_token_is_rejected(client: AsyncClient) -> None:
    response = await client.get(ME)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


async def test_tampered_token_is_rejected(client: AsyncClient) -> None:
    tokens = await signup(client)
    header, payload, signature = tokens["access_token"].split(".")
    flipped = ("A" if signature[0] != "A" else "B") + signature[1:]
    response = await client.get(ME, headers=bearer(f"{header}.{payload}.{flipped}"))
    assert response.status_code == 401


async def test_token_signed_with_another_secret_is_rejected(client: AsyncClient) -> None:
    tokens = await signup(client)
    claims = jwt.decode(tokens["access_token"], options={"verify_signature": False})
    forged = jwt.encode(claims, "an-attacker-chosen-secret-of-enough-length", algorithm="HS256")
    response = await client.get(ME, headers=bearer(forged))
    assert response.status_code == 401


async def test_expired_token_is_rejected(client: AsyncClient) -> None:
    tokens = await signup(client)
    settings = get_settings()
    claims = jwt.decode(tokens["access_token"], options={"verify_signature": False})
    claims["exp"] = datetime.now(UTC) - timedelta(minutes=1)
    expired = jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    response = await client.get(ME, headers=bearer(expired))
    assert response.status_code == 401

"""Row-level security, refresh-token rotation, and rate limiting."""

import asyncio
import uuid

import jwt
import pytest
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError

from app.core import ratelimit
from app.core.config import get_settings
from app.core.ratelimit import MemoryLimiter, RedisLimiter
from app.core.security import create_token
from app.db.session import RLS_ROLE, get_sessionmaker, scoped_session
from app.models import Document, RefreshSession, Tenant
from tests.helpers import PASSWORD, bearer, signup, upload_and_ingest

REFRESH = "/api/v1/auth/refresh"


async def _tenant_id(client: AsyncClient, tokens: dict) -> uuid.UUID:
    response = await client.get("/api/v1/tenants/current", headers=bearer(tokens["access_token"]))
    return uuid.UUID(response.json()["id"])


async def _two_tenants_with_documents(client: AsyncClient) -> tuple[uuid.UUID, uuid.UUID]:
    acme = await signup(client, email="owner@acme.test", organization_name="Acme")
    globex = await signup(client, email="owner@globex.test", organization_name="Globex")
    await upload_and_ingest(client, acme["access_token"])
    await upload_and_ingest(client, globex["access_token"], "globex.txt", "Globex notes.")
    return await _tenant_id(client, acme), await _tenant_id(client, globex)


# --- Row-level security -----------------------------------------------------------


async def test_a_query_with_no_tenant_filter_still_only_sees_its_own_tenant(
    client: AsyncClient,
) -> None:
    acme, _ = await _two_tenants_with_documents(client)

    async with scoped_session(acme) as db:
        assert await db.scalar(text("SELECT current_user")) == RLS_ROLE
        # Deliberately unfiltered: the kind of query a bug would produce.
        filenames = set(await db.scalars(select(Document.filename)))
        chunk_tenants = set(await db.scalars(text("SELECT DISTINCT tenant_id FROM chunks")))
        jobs = await db.scalar(text("SELECT count(*) FROM ingestion_jobs"))
    assert filenames == {"handbook.md"}
    assert chunk_tenants == {acme}
    assert jobs == 1

    async with get_sessionmaker()() as db:  # the unscoped, system view sees everything
        assert set(await db.scalars(select(Document.filename))) == {"handbook.md", "globex.txt"}


async def test_writes_cannot_cross_tenants(client: AsyncClient) -> None:
    acme, globex = await _two_tenants_with_documents(client)

    async with scoped_session(acme) as db:
        renamed = await db.execute(update(Document).values(filename="hijacked"))
        deleted = await db.execute(text("DELETE FROM chunks WHERE tenant_id = :t"), {"t": globex})
        await db.commit()
        assert (renamed.rowcount, deleted.rowcount) == (1, 0)  # only Acme's own document

        with pytest.raises(DBAPIError, match="row-level security"):
            db.add(
                Document(
                    tenant_id=globex,  # planting a row in someone else's tenant
                    filename="planted.txt",
                    kind="text",
                    size_bytes=1,
                    sha256=uuid.uuid4().hex,
                    storage_key="x",
                )
            )
            await db.flush()

    async with get_sessionmaker()() as db:
        assert set(await db.scalars(select(Document.filename))) == {"hijacked", "globex.txt"}


async def test_scope_survives_commits_and_never_leaks_to_the_next_connection_user(
    client: AsyncClient,
) -> None:
    acme, _ = await _two_tenants_with_documents(client)

    async with scoped_session(acme) as db:
        assert await db.scalar(select(func.count()).select_from(Document)) == 1
        await db.commit()  # a new transaction begins on the next statement
        assert await db.scalar(select(func.count()).select_from(Document)) == 1
        await db.rollback()
        assert await db.scalar(text("SELECT current_user")) == RLS_ROLE

    # Exhaust the pool's connections: none may still be acting as the restricted role.
    async def unscoped_count() -> tuple[str, int]:
        async with get_sessionmaker()() as db:
            return (
                await db.scalar(text("SELECT current_user")),
                await db.scalar(select(func.count()).select_from(Document)),
            )

    for user, count in await asyncio.gather(*(unscoped_count() for _ in range(8))):
        assert user != RLS_ROLE and count == 2


async def test_a_session_scoped_to_no_real_tenant_sees_nothing(client: AsyncClient) -> None:
    await _two_tenants_with_documents(client)
    async with scoped_session(uuid.uuid4()) as db:
        assert await db.scalar(select(func.count()).select_from(Document)) == 0
        # Tables that are not tenant-owned stay readable (sign-in needs them).
        assert await db.scalar(select(func.count()).select_from(Tenant)) == 2


# --- Refresh-token rotation ---------------------------------------------------------


async def _refresh(client: AsyncClient, token: str) -> tuple[int, dict]:
    response = await client.post(REFRESH, json={"refresh_token": token})
    return response.status_code, response.json()


def _jti(token: str) -> str:
    return jwt.decode(token, options={"verify_signature": False})["jti"]


async def test_refresh_rotates_the_token(client: AsyncClient) -> None:
    first = await signup(client)
    status, second = await _refresh(client, first["refresh_token"])
    assert status == 200
    assert _jti(second["refresh_token"]) != _jti(first["refresh_token"])
    status, third = await _refresh(client, second["refresh_token"])
    assert status == 200 and _jti(third["refresh_token"]) != _jti(second["refresh_token"])


async def test_reusing_a_rotated_token_revokes_the_whole_session(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "refresh_reuse_grace_seconds", 0)
    stolen = (await signup(client))["refresh_token"]
    _, legitimate = await _refresh(client, stolen)  # the real owner refreshes first

    status, body = await _refresh(client, stolen)  # the thief tries the old token
    assert status == 401 and "used twice" in body["detail"]

    # Neither party can continue: the owner signs in again, the thief is locked out.
    assert (await _refresh(client, legitimate["refresh_token"]))[0] == 401
    assert (await _refresh(client, stolen))[0] == 401
    login = await client.post(
        "/api/v1/auth/login", json={"email": "asha@acme.test", "password": PASSWORD}
    )
    assert login.status_code == 200  # a fresh session is unaffected


async def test_simultaneous_refreshes_are_not_mistaken_for_theft(client: AsyncClient) -> None:
    token = (await signup(client))["refresh_token"]
    results = await asyncio.gather(*(_refresh(client, token) for _ in range(5)))

    assert [status for status, _ in results] == [200] * 5
    # Everyone got the same new refresh token, so whichever response the browser
    # keeps, it holds the one the server expects next.
    assert len({_jti(body["refresh_token"]) for _, body in results}) == 1
    assert (await _refresh(client, results[0][1]["refresh_token"]))[0] == 200


async def test_the_grace_period_ends(client: AsyncClient) -> None:
    old = (await signup(client))["refresh_token"]
    await _refresh(client, old)
    async with get_sessionmaker()() as db:  # the rotation happened a minute ago
        await db.execute(
            update(RefreshSession).values(rotated_at=func.now() - text("interval '60 seconds'"))
        )
        await db.commit()
    assert (await _refresh(client, old))[0] == 401


async def test_logout_revokes_the_session(client: AsyncClient) -> None:
    tokens = await signup(client)
    response = await client.post(
        "/api/v1/auth/logout", json={"refresh_token": tokens["refresh_token"]}
    )
    assert response.status_code == 204
    assert (await _refresh(client, tokens["refresh_token"]))[0] == 401
    # Signing out with a token that means nothing is not an error.
    garbage = await client.post("/api/v1/auth/logout", json={"refresh_token": "not-a-token"})
    assert garbage.status_code == 204


async def test_a_refresh_token_without_a_session_is_rejected(client: AsyncClient) -> None:
    tokens = await signup(client)
    claims = jwt.decode(tokens["access_token"], options={"verify_signature": False})
    bare = create_token(
        user_id=uuid.UUID(claims["sub"]), tenant_id=uuid.UUID(claims["tid"]), token_type="refresh"
    )
    assert (await _refresh(client, bare))[0] == 401


# --- Rate limiting -----------------------------------------------------------------


async def test_login_attempts_are_limited_per_account(client: AsyncClient) -> None:
    await signup(client, email="asha@acme.test")
    limit = get_settings().rate_limit_login_per_minute

    async def attempt(email: str) -> int:
        response = await client.post(
            "/api/v1/auth/login", json={"email": email, "password": "wrong-password-1"}
        )
        return response.status_code

    assert [await attempt("asha@acme.test") for _ in range(limit)] == [401] * limit
    blocked = await client.post(
        "/api/v1/auth/login", json={"email": "ASHA@acme.test", "password": PASSWORD}
    )
    assert blocked.status_code == 429  # even the right password, and any letter case
    assert 1 <= int(blocked.headers["retry-after"]) <= 60
    assert "Try again in" in blocked.json()["detail"]
    assert await attempt("someone-else@acme.test") == 401  # other accounts are unaffected


async def test_chat_is_limited_per_user(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "rate_limit_chat_per_minute", 2)
    asha = await signup(client, email="asha@acme.test")
    ben = await signup(client, email="ben@globex.test", organization_name="Globex")

    async def ask(tokens: dict) -> int:
        response = await client.post(
            "/api/v1/chat", json={"question": "hello"}, headers=bearer(tokens["access_token"])
        )
        return response.status_code

    assert [await ask(asha) for _ in range(3)] == [200, 200, 429]
    assert await ask(ben) == 200


async def test_memory_limiter_resets_each_window(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [1_000_000.0]
    monkeypatch.setattr(ratelimit.time, "time", lambda: clock[0])
    limiter = MemoryLimiter()

    results = [await limiter.hit("k", limit=2, window_seconds=60) for _ in range(3)]
    assert results[:2] == [None, None] and 1 <= results[2] <= 60
    clock[0] += 61
    assert await limiter.hit("k", limit=2, window_seconds=60) is None


async def test_redis_limiter_against_a_real_redis() -> None:
    client = Redis.from_url(get_settings().redis_url, socket_timeout=0.5)
    try:
        await client.ping()
    except Exception:
        pytest.skip("no Redis reachable at REDIS_URL")
    limiter, key = RedisLimiter(client), f"test-{uuid.uuid4().hex}"

    # Fired together: the atomic script must count every one exactly once.
    results = await asyncio.gather(
        *(limiter.hit(key, limit=5, window_seconds=30) for _ in range(12))
    )
    assert sum(result is None for result in results) == 5
    assert all(1 <= result <= 30 for result in results if result is not None)
    assert 0 < await client.ttl(f"ratelimit:{key}") <= 30  # the counter will expire
    await client.delete(f"ratelimit:{key}")
    await client.aclose()


async def test_redis_limiter_fails_open_when_redis_is_down() -> None:
    limiter = RedisLimiter(Redis.from_url("redis://127.0.0.1:1", socket_connect_timeout=0.2))
    assert await limiter.hit("anything", limit=1, window_seconds=60) is None


def test_forwarded_address_is_believed_only_when_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeRequest:
        headers = {"x-forwarded-for": "203.0.113.9, 10.0.0.1"}  # noqa: RUF012

        class client:
            host = "10.0.0.1"

    assert ratelimit.client_ip(FakeRequest()) == "10.0.0.1"
    monkeypatch.setattr(get_settings(), "trust_forwarded_for", True)
    assert ratelimit.client_ip(FakeRequest()) == "203.0.113.9"

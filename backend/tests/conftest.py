"""Test setup: a real Postgres database, migrated with Alembic, truncated between tests.

The test database is ``TEST_DATABASE_URL`` if set, otherwise ``DATABASE_URL`` with
``_test`` appended to the database name. It is created on first run.
"""

import asyncio
import os
import shutil
import tempfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

from sqlalchemy.engine import make_url

_DEFAULT_URL = "postgresql+asyncpg://knowledgeos:knowledgeos@localhost:5432/knowledgeos"


def _test_database_url() -> str:
    explicit = os.environ.get("TEST_DATABASE_URL")
    if explicit:
        return explicit
    base = make_url(os.environ.get("DATABASE_URL", _DEFAULT_URL))
    return base.set(database=f"{base.database}_test").render_as_string(hide_password=False)


# Must be set before anything from ``app`` is imported: settings are read once.
os.environ["DATABASE_URL"] = _test_database_url()
os.environ["JWT_SECRET"] = "test-only-secret-not-used-anywhere-else-0123456789"
os.environ["ENVIRONMENT"] = "test"
os.environ["STORAGE_DIR"] = tempfile.mkdtemp(prefix="knowledgeos-test-uploads-")
# Tests never call a model provider: the built-in offline ones are deterministic.
os.environ["EMBEDDING_PROVIDER"] = "hash"
os.environ["RERANKER_PROVIDER"] = "none"
os.environ["LLM_PROVIDER"] = "extractive"
os.environ["JOB_BACKOFF_BASE_SECONDS"] = "30"
os.environ["RATE_LIMIT_BACKEND"] = "memory"

import asyncpg
import email_validator
import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.core.ratelimit import get_limiter
from app.db.session import get_engine
from app.main import app

BACKEND_DIR = Path(__file__).resolve().parent.parent

# Let tests use the reserved ``.test`` TLD, which can never be a real mailbox.
email_validator.TEST_ENVIRONMENT = True


async def _ensure_database_exists() -> None:
    url = make_url(os.environ["DATABASE_URL"])
    connection = await asyncpg.connect(
        user=url.username,
        password=url.password,
        host=url.host,
        port=url.port,
        database="postgres",
    )
    try:
        exists = await connection.fetchval(
            "SELECT 1 FROM pg_database WHERE datname = $1", url.database
        )
        if not exists:
            await connection.execute(f'CREATE DATABASE "{url.database}"')
    finally:
        await connection.close()


def alembic_config() -> Config:
    return Config(str(BACKEND_DIR / "alembic.ini"))


@pytest.fixture(scope="session", autouse=True)
def _migrated_database() -> Iterator[None]:
    """Create the test database if needed and bring it to the latest migration."""
    asyncio.run(_ensure_database_exists())
    command.upgrade(alembic_config(), "head")
    yield
    shutil.rmtree(os.environ["STORAGE_DIR"], ignore_errors=True)


@pytest.fixture(scope="session", autouse=True)
async def _dispose_engine(_migrated_database: None) -> AsyncIterator[None]:
    yield
    await get_engine().dispose()


@pytest.fixture(autouse=True)
async def _clean_tables() -> AsyncIterator[None]:
    yield
    async with get_engine().begin() as connection:
        await connection.execute(
            # Every other table hangs off these two, so CASCADE clears them all.
            text("TRUNCATE tenants, users CASCADE")
        )
    get_limiter().reset()
    for entry in os.scandir(os.environ["STORAGE_DIR"]):
        shutil.rmtree(entry.path, ignore_errors=True)


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c

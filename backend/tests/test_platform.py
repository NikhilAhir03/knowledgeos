import json
import logging

import pytest
from alembic import command
from httpx import AsyncClient

from app.core.config import get_settings
from app.core.observability import JsonFormatter
from tests.conftest import alembic_config
from tests.helpers import bearer, signup, upload


async def test_liveness(client: AsyncClient) -> None:
    response = await client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_readiness_checks_the_database(client: AsyncClient) -> None:
    response = await client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "up"}


async def test_responses_carry_a_request_id(client: AsyncClient) -> None:
    generated = await client.get("/healthz")
    echoed = await client.get("/healthz", headers={"X-Request-ID": "trace-123"})
    assert len(generated.headers["x-request-id"]) == 32
    assert echoed.headers["x-request-id"] == "trace-123"


def test_models_match_migrations() -> None:
    """Fails if a model changed without a migration (``alembic check``)."""
    command.check(alembic_config())


async def test_metrics_count_requests_by_route_template(client: AsyncClient) -> None:
    owner = await signup(client)
    document = await upload(client, owner["access_token"])
    for _ in range(2):
        await client.get(
            f"/api/v1/documents/{document['id']}", headers=bearer(owner["access_token"])
        )
    await client.post(
        "/api/v1/chat", json={"question": "hello"}, headers=bearer(owner["access_token"])
    )

    body = (await client.get("/metrics")).text
    assert (
        'knowledgeos_http_requests_total{method="GET",'
        'route="/api/v1/documents/{document_id}",status="200"}'
    ) in body  # (counters are process-wide, so the exact value depends on test order)
    await client.get("/api/v1/no-such-thing/123")
    assert 'route="unmatched",status="404"' in (await client.get("/metrics")).text
    assert document["id"] not in body  # ids must never become label values
    assert 'knowledgeos_ingestion_jobs{status="queued"} 1.0' in body
    assert 'knowledgeos_answers_total{route="single"}' in body
    assert "knowledgeos_http_request_duration_seconds_bucket" in body


async def test_metrics_can_require_a_token(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "metrics_token", "scrape-secret")
    assert (await client.get("/metrics")).status_code == 401
    wrong = await client.get("/metrics", headers={"Authorization": "Bearer nope"})
    right = await client.get("/metrics", headers={"Authorization": "Bearer scrape-secret"})
    assert (wrong.status_code, right.status_code) == (401, 200)


def test_json_log_lines_carry_structured_fields() -> None:
    record = logging.LogRecord(
        "knowledgeos.api", logging.INFO, __file__, 1, "GET %s", ("/x",), None
    )
    record.request_id = "abc123"
    record.status = 200
    entry = json.loads(JsonFormatter().format(record))
    assert entry["message"] == "GET /x"
    assert (entry["level"], entry["logger"]) == ("INFO", "knowledgeos.api")
    assert (entry["request_id"], entry["status"]) == ("abc123", 200)
    assert entry["time"].endswith("+00:00")

"""Connections: the two connectors against fake servers, and the sync that uses them."""

import asyncio
import json
import uuid
from urllib.parse import parse_qs

import httpx
import jwt
import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from httpx import AsyncClient
from sqlalchemy import func, select, text, update

from app.connectors import ConnectorError, RemoteItem, sync
from app.connectors.google_drive import GoogleDriveConnector
from app.connectors.notion import NOTION_VERSION, NotionConnector
from app.core import crypto
from app.core.config import get_settings
from app.core.crypto import DecryptionError, decrypt_json, encrypt_json
from app.db.session import get_sessionmaker, scoped_session
from app.models import Chunk, Document, Source
from tests.helpers import bearer, drain, invite, join, signup

SOURCES = "/api/v1/sources"
NOTION = {"kind": "notion", "name": "Team wiki", "credentials": {"token": "ntn_secret_value"}}


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


# --- Notion -------------------------------------------------------------------------


def _notion_page(page_id: str, title: str, edited: str, **extra: object) -> dict:
    return {
        "object": "page",
        "id": page_id,
        "last_edited_time": edited,
        "in_trash": False,
        # The title property's key is whatever the workspace called it.
        "properties": {"Doc name": {"type": "title", "title": [{"plain_text": title}]}},
        **extra,
    }


async def test_notion_lists_every_shared_page_across_result_pages() -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append((request.headers, body))
        if "start_cursor" not in body:
            return httpx.Response(
                200,
                json={
                    "results": [
                        _notion_page("p1", "Leave / holiday policy", "2026-12-01T10:00:00.000Z"),
                        {"object": "page", "id": "stub"},  # a partial object: skipped
                        _notion_page("p2", "Old plan", "2026-11-01T10:00:00.000Z", in_trash=True),
                    ],
                    "has_more": True,
                    "next_cursor": "cursor-2",
                },
            )
        return httpx.Response(
            200,
            json={
                "results": [_notion_page("p3", "", "2026-12-02T09:00:00.000Z")],
                "has_more": False,
                "next_cursor": None,
            },
        )

    connector = NotionConnector(token="ntn_secret_value", max_items=50, client=_client(handler))
    items = await connector.list_items()

    assert items == [
        RemoteItem("p1", "Leave holiday policy.md", "2026-12-01T10:00:00.000Z"),
        RemoteItem("p3", "Untitled p3.md", "2026-12-02T09:00:00.000Z"),
    ]
    headers, first = requests[0]
    assert headers["authorization"] == "Bearer ntn_secret_value"
    assert headers["notion-version"] == NOTION_VERSION
    assert first["filter"] == {"property": "object", "value": "page"}
    assert requests[1][1]["start_cursor"] == "cursor-2"


async def test_notion_fetches_a_page_as_markdown_under_its_title() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/pages/p1/markdown"
        return httpx.Response(
            200,
            json={
                "object": "page_markdown",
                "id": "p1",
                "markdown": "## Annual leave\n\nEveryone gets 24 days.",
                "truncated": False,
                "unknown_block_ids": [],
            },
        )

    connector = NotionConnector(token="t", max_items=50, client=_client(handler))
    data = await connector.fetch(RemoteItem("p1", "Leave policy.md", "v1"))
    assert data.decode() == "# Leave policy\n\n## Annual leave\n\nEveryone gets 24 days.\n"


async def test_notion_reports_a_rejected_token_plainly() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401, json={"code": "unauthorized", "message": "API token is invalid."}
        )

    connector = NotionConnector(token="wrong", max_items=50, client=_client(handler))
    with pytest.raises(ConnectorError, match="Notion: HTTP 401"):
        await connector.list_items()


# --- Google Drive --------------------------------------------------------------------


@pytest.fixture(scope="module")
def service_account() -> dict:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return {
        "client_email": "sync@project.iam.gserviceaccount.com",
        "private_key": key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode(),
        "public_key": key.public_key(),
    }


def _drive(service_account: dict, calls: list) -> GoogleDriveConnector:
    tree = {
        "root": [
            {
                "id": "doc1",
                "name": "Handbook",
                "mimeType": "application/vnd.google-apps.document",
                "modifiedTime": "t1",
            },
            {
                "id": "pdf1",
                "name": "Policy.PDF",
                "mimeType": "application/pdf",
                "modifiedTime": "t2",
            },
            {
                "id": "sheet",
                "name": "Budget",
                "mimeType": "application/vnd.google-apps.spreadsheet",
                "modifiedTime": "t3",
            },
            {
                "id": "sub",
                "name": "Engineering",
                "mimeType": "application/vnd.google-apps.folder",
                "modifiedTime": "t4",
            },
        ],
        "sub": [
            {"id": "md1", "name": "oncall.md", "mimeType": "text/markdown", "modifiedTime": "t5"}
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path = request.url.path
        if request.url.host == "oauth2.googleapis.com":
            form = parse_qs(request.content.decode())
            claims = jwt.decode(
                form["assertion"][0],
                service_account["public_key"],
                algorithms=["RS256"],
                audience="https://oauth2.googleapis.com/token",
            )
            assert claims["iss"] == "sync@project.iam.gserviceaccount.com"
            assert claims["scope"].endswith("/auth/drive.readonly")
            assert form["grant_type"] == ["urn:ietf:params:oauth:grant-type:jwt-bearer"]
            return httpx.Response(200, json={"access_token": "ya29.token", "expires_in": 3600})
        assert request.headers["authorization"] == "Bearer ya29.token"
        if path == "/drive/v3/files":
            folder = request.url.params["q"].split("'")[1]
            assert request.url.params["includeItemsFromAllDrives"] == "true"
            return httpx.Response(200, json={"files": tree[folder]})
        if path.endswith("/export"):
            assert request.url.params["mimeType"] == "text/markdown"
            return httpx.Response(200, content=b"# Handbook\n\nExported text.")
        assert request.url.params["alt"] == "media"
        return httpx.Response(200, content=b"%PDF-1.4 raw bytes")

    account = {k: v for k, v in service_account.items() if k != "public_key"}
    return GoogleDriveConnector(
        service_account=account, folder_id="root", max_items=50, client=_client(handler)
    )


async def test_drive_lists_supported_files_including_subfolders(service_account: dict) -> None:
    calls: list = []
    items = await _drive(service_account, calls).list_items()
    assert items == [
        RemoteItem("doc1", "Handbook.md", "t1"),  # a Google Doc, to be exported
        RemoteItem("pdf1", "Policy.PDF", "t2"),
        RemoteItem("md1", "oncall.md", "t5"),  # from the subfolder; the spreadsheet is ignored
    ]
    # One sign-in, however many API calls follow.
    assert sum(call.url.host == "oauth2.googleapis.com" for call in calls) == 1


async def test_drive_exports_google_docs_and_downloads_files(service_account: dict) -> None:
    calls: list = []
    connector = _drive(service_account, calls)
    doc, pdf, _ = await connector.list_items()
    assert await connector.fetch(doc) == b"# Handbook\n\nExported text."
    assert await connector.fetch(pdf) == b"%PDF-1.4 raw bytes"
    assert [c.url.path for c in calls[-2:]] == [
        "/drive/v3/files/doc1/export",
        "/drive/v3/files/pdf1",
    ]


async def test_drive_rejects_a_key_that_is_not_a_private_key() -> None:
    connector = GoogleDriveConnector(
        service_account={"client_email": "a@b.c", "private_key": "not a key"},
        folder_id="root",
        max_items=5,
        client=_client(lambda request: httpx.Response(500)),
    )
    with pytest.raises(ConnectorError, match="isn't a valid private key"):
        await connector.list_items()


# --- Sync ----------------------------------------------------------------------------


class FakeConnector:
    """An in-memory remote: ``{external_id: (filename, version, content)}``."""

    def __init__(self, items: dict[str, tuple[str, str, str]]) -> None:
        self.items = items
        self.fetched: list[str] = []
        self.broken: set[str] = set()

    async def list_items(self) -> list[RemoteItem]:
        return [RemoteItem(key, name, version) for key, (name, version, _) in self.items.items()]

    async def fetch(self, item: RemoteItem) -> bytes:
        if item.external_id in self.broken:
            raise ConnectorError("Notion: HTTP 403: not shared with the integration")
        self.fetched.append(item.external_id)
        return self.items[item.external_id][2].encode()


async def _connect(client: AsyncClient, tokens: dict, **overrides: object) -> dict:
    response = await client.post(
        SOURCES, json={**NOTION, **overrides}, headers=bearer(tokens["access_token"])
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _sync(remote: FakeConnector) -> dict:
    """Run the worker's sync step with ``remote`` standing in for the real service."""
    assert await sync.run_once("test-worker", build=lambda *args, **kwargs: remote) is True
    await drain()
    async with get_sessionmaker()() as db:
        source = (await db.scalars(select(Source))).one()
        return {"error": source.last_error, **(source.last_result or {})}


async def _filenames(client: AsyncClient, tokens: dict) -> dict[str, str]:
    rows = (await client.get("/api/v1/documents", headers=bearer(tokens["access_token"]))).json()
    return {row["filename"]: row["status"] for row in rows}


async def _search(client: AsyncClient, tokens: dict, query: str) -> str:
    hits = (
        await client.post(
            "/api/v1/search", json={"query": query}, headers=bearer(tokens["access_token"])
        )
    ).json()
    return hits[0]["content"] if hits else ""


async def test_sync_imports_then_only_touches_what_changed(client: AsyncClient) -> None:
    owner = await signup(client)
    await _connect(client, owner)
    remote = FakeConnector(
        {
            "a": ("Leave.md", "v1", "# Leave\n\nEmployees receive 24 days of annual leave."),
            "b": ("Expenses.md", "v1", "# Expenses\n\nClaims are due within 30 days."),
            "c": ("Security.md", "v1", "# Security\n\nPasswords rotate every 90 days."),
        }
    )

    first = await _sync(remote)
    assert (first["added"], first["updated"], first["removed"], first["unchanged"]) == (3, 0, 0, 0)
    assert await _filenames(client, owner) == {
        "Leave.md": "ready",
        "Expenses.md": "ready",
        "Security.md": "ready",
    }
    assert "24 days" in await _search(client, owner, "annual leave days")

    # Nothing changed remotely: nothing is fetched, re-chunked or re-embedded.
    async with get_sessionmaker()() as db:
        chunk_ids = set(await db.scalars(select(Chunk.id)))
    remote.fetched.clear()
    await client.post(
        f"{SOURCES}/{(await _list(client, owner))[0]['id']}/sync",
        headers=bearer(owner["access_token"]),
    )
    second = await _sync(remote)
    assert (second["added"], second["updated"], second["unchanged"]) == (0, 0, 3)
    assert remote.fetched == []
    async with get_sessionmaker()() as db:
        assert set(await db.scalars(select(Chunk.id))) == chunk_ids

    # One page edited, one deleted, one added.
    remote.items["a"] = ("Leave.md", "v2", "# Leave\n\nEmployees receive 30 days of annual leave.")
    del remote.items["b"]
    remote.items["d"] = ("Travel.md", "v1", "# Travel\n\nBook flights 14 days ahead.")
    await _request_sync(client, owner)
    third = await _sync(remote)
    assert (third["added"], third["updated"], third["removed"], third["unchanged"]) == (1, 1, 1, 1)
    assert sorted(remote.fetched) == ["a", "d"]
    assert set(await _filenames(client, owner)) == {"Leave.md", "Security.md", "Travel.md"}
    answer = await _search(client, owner, "annual leave days")
    assert "30 days" in answer and "24 days" not in answer  # the old version is gone


async def _list(client: AsyncClient, tokens: dict) -> list[dict]:
    response = await client.get(SOURCES, headers=bearer(tokens["access_token"]))
    assert response.status_code == 200, response.text
    return response.json()


async def _request_sync(client: AsyncClient, tokens: dict) -> None:
    source_id = (await _list(client, tokens))[0]["id"]
    response = await client.post(
        f"{SOURCES}/{source_id}/sync", headers=bearer(tokens["access_token"])
    )
    assert response.status_code == 202, response.text


async def test_one_unreadable_item_does_not_stop_the_rest(client: AsyncClient) -> None:
    owner = await signup(client)
    await _connect(client, owner)
    remote = FakeConnector(
        {
            "a": ("Leave.md", "v1", "Employees receive 24 days."),
            "b": ("Private.md", "v1", "never fetched"),
            "c": ("Copy.md", "v1", "Employees receive 24 days."),  # same bytes as "a"
            "d": ("Scan.pdf", "v1", "not really a pdf"),
        }
    )
    remote.broken.add("b")

    result = await _sync(remote)
    assert (result["added"], result["error"]) == (1, None)
    assert result["skipped"] == [
        "Private.md: Notion: HTTP 403: not shared with the integration",
        "Copy.md: identical to a document you already have",
        "Scan.pdf: This file isn't a valid PDF document.",
    ]
    assert await _filenames(client, owner) == {"Leave.md": "ready"}

    # The skipped items are retried next time, because they were never recorded as synced.
    remote.broken.clear()
    await _request_sync(client, owner)
    assert (await _sync(remote))["added"] == 1


async def test_a_failed_sync_is_reported_and_does_not_loop(client: AsyncClient) -> None:
    owner = await signup(client)
    await _connect(client, owner)

    class Rejected:
        async def list_items(self) -> list[RemoteItem]:
            raise ConnectorError("Notion: HTTP 401: API token is invalid.")

    assert await sync.run_once("w", build=lambda *a, **k: Rejected()) is True
    [source] = await _list(client, owner)
    assert source["last_error"] == "Notion: HTTP 401: API token is invalid."
    assert source["sync_requested_at"] is None
    assert await sync.run_once("w", build=lambda *a, **k: Rejected()) is False  # waits to be asked


async def test_only_one_worker_runs_a_sync_and_a_dead_one_is_replaced(client: AsyncClient) -> None:
    owner = await signup(client)
    await _connect(client, owner)

    async def claim(worker: str) -> Source | None:
        async with get_sessionmaker()() as db:
            return await sync.claim(db, worker_id=worker)

    claimed = await asyncio.gather(*(claim(f"worker-{n}") for n in range(6)))
    assert sum(source is not None for source in claimed) == 1

    async with get_sessionmaker()() as db:  # that worker died: its lease has run out
        await db.execute(
            update(Source).values(sync_locked_until=func.now() - text("interval '1 second'"))
        )
        await db.commit()
    assert await claim("replacement") is not None


async def test_scheduled_sync_becomes_due_on_its_own(client: AsyncClient) -> None:
    owner = await signup(client)
    await _connect(client, owner, sync_interval_minutes=60)
    remote = FakeConnector({"a": ("Leave.md", "v1", "Employees receive 24 days.")})
    await _sync(remote)
    assert await sync.run_once("w", build=lambda *a, **k: remote) is False  # synced a moment ago

    async with get_sessionmaker()() as db:
        await db.execute(
            update(Source).values(last_synced_at=func.now() - text("interval '61 minutes'"))
        )
        await db.commit()
    assert (
        await sync.run_once("w", build=lambda *a, **k: remote) is True
    )  # nobody asked; it was time


# --- API: permissions, secrets, isolation ----------------------------------------------


async def test_credentials_are_encrypted_at_rest_and_never_returned(client: AsyncClient) -> None:
    owner = await signup(client)
    created = await _connect(client, owner)
    assert "credentials" not in created and "ntn_secret_value" not in json.dumps(created)
    assert "ntn_secret_value" not in json.dumps(await _list(client, owner))

    async with get_sessionmaker()() as db:
        stored = await db.scalar(select(Source.credentials))
    assert "ntn_secret_value" not in stored
    assert decrypt_json(stored) == {"token": "ntn_secret_value"}


def test_credentials_cannot_be_read_with_a_different_key(monkeypatch: pytest.MonkeyPatch) -> None:
    sealed = encrypt_json({"token": "secret"})
    monkeypatch.setattr(get_settings(), "connector_encryption_key", Fernet.generate_key().decode())
    crypto._fernet.cache_clear()
    try:
        with pytest.raises(DecryptionError):
            decrypt_json(sealed)
        assert decrypt_json(encrypt_json({"a": 1})) == {"a": 1}  # the configured key works
    finally:
        monkeypatch.undo()
        crypto._fernet.cache_clear()


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"kind": "notion", "credentials": {}}, "integration token"),
        (
            {"kind": "google_drive", "credentials": {"service_account": {"client_email": "x"}}},
            "service account key",
        ),
        (
            {
                "kind": "google_drive",
                "credentials": {"service_account": {"client_email": "x", "private_key": "y"}},
            },
            "folder's ID",
        ),
    ],
)
async def test_incomplete_connections_are_rejected(
    client: AsyncClient, body: dict, message: str
) -> None:
    owner = await signup(client)
    response = await client.post(
        SOURCES, json={"name": "X", **body}, headers=bearer(owner["access_token"])
    )
    assert response.status_code == 400 and message in response.json()["detail"]


async def test_connections_are_admin_only_and_invisible_across_tenants(client: AsyncClient) -> None:
    acme = await signup(client, email="owner@acme.test", organization_name="Acme")
    member = await join(client, await invite(client, acme["access_token"], "dev@acme.test"))
    globex = await signup(client, email="owner@globex.test", organization_name="Globex")
    source = await _connect(client, acme)

    as_member, as_globex = bearer(member["access_token"]), bearer(globex["access_token"])
    assert (await client.get(SOURCES, headers=as_member)).status_code == 403
    assert (await client.post(SOURCES, json=NOTION, headers=as_member)).status_code == 403
    assert (await client.get(SOURCES, headers=as_globex)).json() == []
    assert (
        await client.post(f"{SOURCES}/{source['id']}/sync", headers=as_globex)
    ).status_code == 404
    assert (await client.delete(f"{SOURCES}/{source['id']}", headers=as_globex)).status_code == 404

    # And underneath the API, the database itself hides the row from another tenant.
    globex_id = uuid.UUID(
        (await client.get("/api/v1/tenants/current", headers=as_globex)).json()["id"]
    )
    async with scoped_session(globex_id) as db:
        assert await db.scalar(select(func.count()).select_from(Source)) == 0


async def test_sync_requests_do_not_pile_up_and_deleting_keeps_documents(
    client: AsyncClient,
) -> None:
    owner = await signup(client)
    source = await _connect(client, owner)  # the first sync is requested on creation
    headers = bearer(owner["access_token"])
    assert (await client.post(f"{SOURCES}/{source['id']}/sync", headers=headers)).status_code == 409

    await _sync(FakeConnector({"a": ("Leave.md", "v1", "Employees receive 24 days.")}))
    assert (await client.delete(f"{SOURCES}/{source['id']}", headers=headers)).status_code == 204
    assert await _list(client, owner) == []
    assert await _filenames(client, owner) == {"Leave.md": "ready"}  # now an ordinary document
    async with get_sessionmaker()() as db:
        assert await db.scalar(select(Document.source_id)) is None

import hashlib
import io
import os
from pathlib import Path

import pytest
from docx import Document as DocxDocument
from httpx import AsyncClient
from sqlalchemy import func, select, update

from app.core.config import get_settings
from app.core.http import ProviderError
from app.db.session import get_sessionmaker
from app.ingestion.embeddings import HashEmbedder
from app.models import EMBEDDING_DIM, Chunk, IngestionJob, JobStatus
from tests.helpers import (
    HANDBOOK,
    bearer,
    drain,
    invite,
    join,
    make_pdf,
    signup,
    upload,
    upload_and_ingest,
)

DOCS = "/api/v1/documents"


async def _get(client: AsyncClient, tokens: dict, document_id: str) -> dict:
    response = await client.get(f"{DOCS}/{document_id}", headers=bearer(tokens["access_token"]))
    assert response.status_code == 200, response.text
    return response.json()


async def _chunks(document_id: str) -> list[Chunk]:
    async with get_sessionmaker()() as db:
        rows = await db.scalars(
            select(Chunk).where(Chunk.document_id == document_id).order_by(Chunk.ordinal)
        )
        return list(rows)


async def _jobs() -> list[IngestionJob]:
    async with get_sessionmaker()() as db:
        return list(await db.scalars(select(IngestionJob).order_by(IngestionJob.created_at)))


async def _make_jobs_due() -> None:
    async with get_sessionmaker()() as db:
        await db.execute(update(IngestionJob).values(run_after=func.now()))
        await db.commit()


def _stored_files() -> list[Path]:
    return [path for path in Path(os.environ["STORAGE_DIR"]).rglob("*") if path.is_file()]


class FlakyEmbedder:
    """Fails the first ``failures`` calls the way an overloaded API would."""

    def __init__(self, failures: int) -> None:
        self.failures = failures
        self._inner = HashEmbedder()

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if self.failures > 0:
            self.failures -= 1
            raise ProviderError("embedding service unavailable", retryable=True)
        return await self._inner.embed(texts)


# --- Upload --------------------------------------------------------------------


async def test_upload_is_stored_pending_and_queued(client: AsyncClient) -> None:
    owner = await signup(client)
    document = await upload(client, owner["access_token"])

    assert document["filename"] == "handbook.md"
    assert (document["kind"], document["status"], document["chunk_count"]) == (
        "markdown",
        "pending",
        0,
    )
    assert document["size_bytes"] == len(HANDBOOK.encode())
    [job] = await _jobs()
    assert (str(job.document_id), job.status) == (document["id"], JobStatus.QUEUED)
    assert len(_stored_files()) >= 1


async def test_uploading_the_same_bytes_again_returns_the_same_document(
    client: AsyncClient,
) -> None:
    owner = await signup(client)
    first = await upload(client, owner["access_token"])
    again = await upload(client, owner["access_token"], "renamed-copy.md", expected_status=200)

    assert again["id"] == first["id"]
    assert again["filename"] == "handbook.md"
    assert len(await _jobs()) == 1  # not queued twice


async def test_the_same_file_in_two_tenants_is_two_documents(client: AsyncClient) -> None:
    acme = await signup(client, email="a@acme.test", organization_name="Acme")
    globex = await signup(client, email="g@globex.test", organization_name="Globex")
    first = await upload(client, acme["access_token"])
    second = await upload(client, globex["access_token"])  # 201, not a dedupe hit
    assert first["id"] != second["id"]


@pytest.mark.parametrize(
    ("filename", "content", "status"),
    [
        ("virus.exe", b"MZ\x90\x00", 415),
        ("fake.pdf", b"just text pretending", 415),
        ("empty.txt", b"", 400),
    ],
)
async def test_bad_uploads_are_rejected(
    client: AsyncClient, filename: str, content: bytes, status: int
) -> None:
    owner = await signup(client)
    await upload(client, owner["access_token"], filename, content, expected_status=status)
    assert await _jobs() == []


async def test_oversized_upload_is_rejected(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "max_upload_mb", 1)
    owner = await signup(client)
    await upload(
        client, owner["access_token"], "big.txt", b"x" * (1024 * 1024 + 1), expected_status=413
    )
    await upload(client, owner["access_token"], "ok.txt", b"x" * (1024 * 1024), expected_status=201)


async def test_client_supplied_paths_are_stripped_from_filenames(client: AsyncClient) -> None:
    owner = await signup(client)
    document = await upload(client, owner["access_token"], "../../etc/passwd.txt", "hello world")
    assert document["filename"] == "passwd.txt"
    # Stored under the content hash, so the name never touches the filesystem.
    assert [path.name for path in _stored_files()] == [hashlib.sha256(b"hello world").hexdigest()]


async def test_upload_requires_auth(client: AsyncClient) -> None:
    response = await client.post(DOCS, files={"file": ("a.txt", b"hello")})
    assert response.status_code == 401


# --- Ingestion -----------------------------------------------------------------


async def test_markdown_is_ingested_into_searchable_chunks(client: AsyncClient) -> None:
    owner = await signup(client)
    document = await upload_and_ingest(client, owner["access_token"])

    chunks = await _chunks(document["id"])
    assert document["chunk_count"] == len(chunks) == 3
    assert [chunk.heading for chunk in chunks] == [
        "Acme Handbook > Leave policy",
        "Acme Handbook > Expenses",
        "Acme Handbook > Security",
    ]
    assert [chunk.ordinal for chunk in chunks] == [0, 1, 2]
    assert all(len(chunk.embedding) == EMBEDDING_DIM for chunk in chunks)
    assert all(chunk.token_count > 0 for chunk in chunks)
    assert "leav" in chunks[0].search  # Postgres built the stemmed full-text vector
    assert chunks[0].content.startswith("Employees receive 24 days")  # no heading prefix stored
    [job] = await _jobs()
    assert (job.status, job.attempts, job.locked_by) == (JobStatus.SUCCEEDED, 1, None)


async def test_pdf_chunks_keep_their_page_numbers(client: AsyncClient) -> None:
    owner = await signup(client)
    pdf = make_pdf(["Leave policy: 24 days per year.", "Expense claims are due within 30 days."])
    document = await upload_and_ingest(client, owner["access_token"], "policy.pdf", pdf)

    chunks = await _chunks(document["id"])
    assert [(chunk.page, chunk.content) for chunk in chunks] == [
        (1, "Leave policy: 24 days per year."),
        (2, "Expense claims are due within 30 days."),
    ]


async def test_docx_is_ingested(client: AsyncClient) -> None:
    word = DocxDocument()
    word.add_heading("Onboarding", level=1)
    word.add_paragraph("New joiners get a laptop on day one.")
    buffer = io.BytesIO()
    word.save(buffer)

    owner = await signup(client)
    document = await upload_and_ingest(
        client, owner["access_token"], "onboarding.docx", buffer.getvalue()
    )
    [chunk] = await _chunks(document["id"])
    assert (chunk.heading, chunk.content) == ("Onboarding", "New joiners get a laptop on day one.")


async def test_long_document_is_split_within_the_token_budget(client: AsyncClient) -> None:
    owner = await signup(client)
    text = " ".join(f"Sentence number {n} describes procedure {n} carefully." for n in range(600))
    document = await upload_and_ingest(client, owner["access_token"], "long.txt", text)

    chunks = await _chunks(document["id"])
    assert len(chunks) > 5
    assert max(chunk.token_count for chunk in chunks) <= get_settings().chunk_max_tokens


async def test_unreadable_file_fails_at_once_with_a_useful_message(client: AsyncClient) -> None:
    owner = await signup(client)
    scanned = await upload(client, owner["access_token"], "scan.pdf", make_pdf([""]))
    assert await drain() == 1

    document = await _get(client, owner, scanned["id"])
    assert document["status"] == "failed"
    assert "OCR" in document["error"]
    [job] = await _jobs()
    assert (job.status, job.attempts) == (JobStatus.FAILED, 1)  # no pointless retries


async def test_transient_failure_is_retried_until_it_succeeds(client: AsyncClient) -> None:
    owner = await signup(client)
    uploaded = await upload(client, owner["access_token"])
    embedder = FlakyEmbedder(failures=2)

    assert await drain(embedder=embedder) == 1  # attempt 1 fails...
    document = await _get(client, owner, uploaded["id"])
    assert (document["status"], document["error"]) == (
        "pending",
        "ProviderError: embedding service unavailable",
    )
    assert await drain(embedder=embedder) == 0  # ...and the retry is not due yet (backoff)

    await _make_jobs_due()
    assert await drain(embedder=embedder) == 1  # attempt 2 fails
    await _make_jobs_due()
    assert await drain(embedder=embedder) == 1  # attempt 3 succeeds

    document = await _get(client, owner, uploaded["id"])
    assert (document["status"], document["error"], document["chunk_count"]) == ("ready", None, 3)
    [job] = await _jobs()
    assert (job.status, job.attempts) == (JobStatus.SUCCEEDED, 3)


async def test_document_fails_after_the_last_attempt(client: AsyncClient) -> None:
    owner = await signup(client)
    uploaded = await upload(client, owner["access_token"])
    embedder = FlakyEmbedder(failures=99)

    for _ in range(get_settings().job_max_attempts):
        await _make_jobs_due()
        assert await drain(embedder=embedder) == 1
    await _make_jobs_due()
    assert await drain(embedder=embedder) == 0  # dead-lettered: nothing left to run

    document = await _get(client, owner, uploaded["id"])
    assert document["status"] == "failed"
    assert await _chunks(uploaded["id"]) == []


async def test_reprocessing_replaces_chunks_instead_of_duplicating(client: AsyncClient) -> None:
    owner = await signup(client)
    document = await upload_and_ingest(client, owner["access_token"])
    before = {chunk.id for chunk in await _chunks(document["id"])}

    url = f"{DOCS}/{document['id']}/reprocess"
    queued = await client.post(url, headers=bearer(owner["access_token"]))
    assert (queued.status_code, queued.json()["status"]) == (200, "pending")
    twice = await client.post(url, headers=bearer(owner["access_token"]))
    assert twice.status_code == 409  # already queued

    assert await drain() == 1
    after = await _chunks(document["id"])
    assert len(after) == 3
    assert before.isdisjoint(chunk.id for chunk in after)  # swapped, not appended


async def test_document_deleted_while_queued_is_skipped(client: AsyncClient) -> None:
    owner = await signup(client)
    uploaded = await upload(client, owner["access_token"])
    deleted = await client.delete(f"{DOCS}/{uploaded['id']}", headers=bearer(owner["access_token"]))
    assert deleted.status_code == 204
    assert await drain() == 0
    assert await _jobs() == []


# --- Permissions and isolation --------------------------------------------------


async def test_delete_removes_chunks_and_the_stored_file(client: AsyncClient) -> None:
    owner = await signup(client)
    document = await upload_and_ingest(client, owner["access_token"])
    assert len(_stored_files()) == 1

    response = await client.delete(
        f"{DOCS}/{document['id']}", headers=bearer(owner["access_token"])
    )
    assert response.status_code == 204
    assert await _chunks(document["id"]) == []
    assert _stored_files() == []
    gone = await client.get(f"{DOCS}/{document['id']}", headers=bearer(owner["access_token"]))
    assert gone.status_code == 404


async def test_members_delete_only_their_own_uploads_and_cannot_reprocess(
    client: AsyncClient,
) -> None:
    owner = await signup(client, email="owner@acme.test")
    member = await join(client, await invite(client, owner["access_token"], "dev@acme.test"))
    owners_doc = await upload(client, owner["access_token"], "owner.txt", "owner notes")
    members_doc = await upload(client, member["access_token"], "member.txt", "member notes")

    as_member = bearer(member["access_token"])
    assert (await client.delete(f"{DOCS}/{owners_doc['id']}", headers=as_member)).status_code == 403
    assert (
        await client.post(f"{DOCS}/{owners_doc['id']}/reprocess", headers=as_member)
    ).status_code == 403
    assert (
        await client.delete(f"{DOCS}/{members_doc['id']}", headers=as_member)
    ).status_code == 204
    # Members still see everything in their organization.
    listed = (await client.get(DOCS, headers=as_member)).json()
    assert [document["filename"] for document in listed] == ["owner.txt"]


async def test_documents_are_invisible_across_tenants(client: AsyncClient) -> None:
    acme = await signup(client, email="owner@acme.test", organization_name="Acme")
    globex = await signup(client, email="owner@globex.test", organization_name="Globex")
    document = await upload_and_ingest(client, acme["access_token"])

    as_globex = bearer(globex["access_token"])
    url = f"{DOCS}/{document['id']}"
    assert (await client.get(DOCS, headers=as_globex)).json() == []
    assert (await client.get(url, headers=as_globex)).status_code == 404
    assert (await client.post(f"{url}/reprocess", headers=as_globex)).status_code == 404
    assert (await client.delete(url, headers=as_globex)).status_code == 404

    # Still intact for its owner.
    assert (await _get(client, acme, document["id"]))["status"] == "ready"
    assert len(await _chunks(document["id"])) == 3


async def test_list_is_newest_first_and_paginates(client: AsyncClient) -> None:
    owner = await signup(client)
    for name in ("one.txt", "two.txt", "three.txt"):
        await upload(client, owner["access_token"], name, f"contents of {name}")

    headers = bearer(owner["access_token"])
    everything = (await client.get(DOCS, headers=headers)).json()
    page = (await client.get(DOCS, params={"limit": 1, "offset": 1}, headers=headers)).json()
    assert [document["filename"] for document in everything] == ["three.txt", "two.txt", "one.txt"]
    assert [document["filename"] for document in page] == ["two.txt"]

"""The ingestion queue's guarantees, tested against real Postgres row locking."""

import asyncio
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from app.db.session import get_sessionmaker
from app.ingestion import queue
from app.models import Document, DocumentStatus, IngestionJob, JobStatus, Tenant


async def _make_jobs(count: int, *, max_attempts: int = 4) -> list[uuid.UUID]:
    """Create a tenant with ``count`` documents, each with a queued job."""
    async with get_sessionmaker()() as db:
        tenant = Tenant(name="Acme", slug=f"acme-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        job_ids = []
        for index in range(count):
            document = Document(
                tenant_id=tenant.id,
                filename=f"doc-{index}.txt",
                kind="text",
                size_bytes=1,
                sha256=uuid.uuid4().hex,
                storage_key=f"{tenant.id}/{index}",
            )
            db.add(document)
            await db.flush()
            job = queue.enqueue(db, tenant_id=tenant.id, document_id=document.id)
            job.max_attempts = max_attempts
            await db.flush()  # assigns job.id
            job_ids.append(job.id)
        await db.commit()
        return job_ids


async def _claim(worker_id: str) -> IngestionJob | None:
    async with get_sessionmaker()() as db:
        return await queue.claim(db, worker_id=worker_id)


async def _job(job_id: uuid.UUID) -> IngestionJob:
    async with get_sessionmaker()() as db:
        return await db.get_one(IngestionJob, job_id)


async def _document_of(job_id: uuid.UUID) -> Document:
    async with get_sessionmaker()() as db:
        return await db.scalar(
            select(Document)
            .join(IngestionJob, IngestionJob.document_id == Document.id)
            .where(IngestionJob.id == job_id)
        )


async def _expire_lease(job_id: uuid.UUID) -> None:
    """Simulate a worker that died: its lease is now in the past."""
    async with get_sessionmaker()() as db:
        await db.execute(
            update(IngestionJob)
            .where(IngestionJob.id == job_id)
            .values(locked_until=func.now() - timedelta(seconds=1))
        )
        await db.commit()


def test_backoff_doubles_and_is_capped() -> None:
    assert [queue.backoff_seconds(n, base=5) for n in (1, 2, 3, 4)] == [5, 10, 20, 40]
    assert queue.backoff_seconds(30, base=5) == queue.MAX_BACKOFF_SECONDS


async def test_a_job_is_claimed_once_then_the_queue_is_empty() -> None:
    [job_id] = await _make_jobs(1)

    job = await _claim("worker-a")
    assert job is not None and job.id == job_id
    assert (job.status, job.attempts, job.locked_by) == (JobStatus.RUNNING, 1, "worker-a")
    assert await _claim("worker-b") is None


async def test_concurrent_workers_never_claim_the_same_job() -> None:
    job_ids = await _make_jobs(40)

    async def worker(name: str) -> list[uuid.UUID]:
        claimed = []
        while (job := await _claim(name)) is not None:
            claimed.append(job.id)
        return claimed

    results = await asyncio.gather(*(worker(f"worker-{n}") for n in range(8)))
    claimed = [job_id for result in results for job_id in result]

    assert len(claimed) == 40  # nothing claimed twice...
    assert set(claimed) == set(job_ids)  # ...and nothing skipped
    assert sum(1 for result in results if result) > 1  # the work really was shared


async def test_jobs_are_claimed_oldest_first() -> None:
    job_ids = await _make_jobs(3)
    async with get_sessionmaker()() as db:  # make the last-created job the most overdue
        await db.execute(
            update(IngestionJob)
            .where(IngestionJob.id == job_ids[2])
            .values(run_after=func.now() - timedelta(hours=1))
        )
        await db.commit()
    assert (await _claim("w")).id == job_ids[2]


async def test_complete_marks_success_and_releases_the_lease() -> None:
    [job_id] = await _make_jobs(1)
    await _claim("worker-a")
    async with get_sessionmaker()() as db:
        assert await queue.complete(db, job_id=job_id, worker_id="worker-a") is True

    job = await _job(job_id)
    assert (job.status, job.locked_by, job.locked_until) == (JobStatus.SUCCEEDED, None, None)
    assert await _claim("worker-b") is None


async def test_failure_requeues_with_backoff_and_is_not_due_yet() -> None:
    [job_id] = await _make_jobs(1)
    await _claim("worker-a")
    async with get_sessionmaker()() as db:
        status = await queue.fail(db, job_id=job_id, worker_id="worker-a", error="timeout")
        now = await db.scalar(select(func.now()))

    job = await _job(job_id)
    assert status == JobStatus.QUEUED
    assert (job.status, job.last_error, job.locked_by) == (JobStatus.QUEUED, "timeout", None)
    assert (
        timedelta(seconds=25) < job.run_after - now <= timedelta(seconds=30)
    )  # base is 30s in tests
    assert await _claim("worker-b") is None  # backing off

    document = await _document_of(job_id)
    assert (document.status, document.error) == (DocumentStatus.PENDING, "timeout")


async def test_job_dead_letters_after_its_last_attempt() -> None:
    [job_id] = await _make_jobs(1, max_attempts=2)
    for attempt in (1, 2):
        async with get_sessionmaker()() as db:
            await db.execute(update(IngestionJob).values(run_after=func.now()))
            await db.commit()
        job = await _claim("worker-a")
        assert job.attempts == attempt
        async with get_sessionmaker()() as db:
            status = await queue.fail(
                db, job_id=job_id, worker_id="worker-a", error=f"boom {attempt}"
            )

    assert status == JobStatus.FAILED
    assert (await _job(job_id)).status == JobStatus.FAILED
    document = await _document_of(job_id)
    assert (document.status, document.error) == (DocumentStatus.FAILED, "boom 2")
    assert await _claim("worker-b") is None  # dead letters are never picked up again


async def test_permanent_failure_skips_the_retries() -> None:
    [job_id] = await _make_jobs(1, max_attempts=5)
    await _claim("worker-a")
    async with get_sessionmaker()() as db:
        status = await queue.fail(
            db, job_id=job_id, worker_id="worker-a", error="corrupt file", retry=False
        )
    assert status == JobStatus.FAILED
    assert (await _job(job_id)).attempts == 1


async def test_an_expired_lease_is_reclaimed_by_another_worker() -> None:
    [job_id] = await _make_jobs(1)
    await _claim("worker-a")
    assert await _claim("worker-b") is None  # lease still valid

    await _expire_lease(job_id)
    job = await _claim("worker-b")
    assert (job.id, job.locked_by, job.attempts) == (job_id, "worker-b", 2)


async def test_a_worker_that_lost_its_lease_cannot_report_a_result() -> None:
    """Worker A stalls, B takes over. A waking up must not overwrite B's job."""
    [job_id] = await _make_jobs(1)
    await _claim("worker-a")
    await _expire_lease(job_id)
    await _claim("worker-b")

    async with get_sessionmaker()() as db:
        assert await queue.complete(db, job_id=job_id, worker_id="worker-a") is False
        assert await queue.fail(db, job_id=job_id, worker_id="worker-a", error="late") is None

    job = await _job(job_id)
    assert (job.status, job.locked_by, job.last_error) == (JobStatus.RUNNING, "worker-b", None)
    async with get_sessionmaker()() as db:
        assert await queue.complete(db, job_id=job_id, worker_id="worker-b") is True


async def test_a_job_that_keeps_killing_workers_is_abandoned() -> None:
    [poison, healthy] = await _make_jobs(2, max_attempts=2)
    async with get_sessionmaker()() as db:  # make the poison job the first one due
        await db.execute(
            update(IngestionJob)
            .where(IngestionJob.id == poison)
            .values(run_after=func.now() - timedelta(hours=1))
        )
        await db.commit()

    for _ in range(2):  # two workers claim it and die without reporting
        assert (await _claim("doomed")).id == poison
        await _expire_lease(poison)

    # The third claim would be attempt 3 of 2: dead-letter it and move on.
    job = await _claim("survivor")
    assert job.id == healthy
    assert (await _job(poison)).status == JobStatus.FAILED
    document = await _document_of(poison)
    assert document.status == DocumentStatus.FAILED
    assert "Abandoned" in document.error


@pytest.mark.parametrize("status", [JobStatus.SUCCEEDED, JobStatus.FAILED])
async def test_finished_jobs_are_never_claimed(status: JobStatus) -> None:
    [job_id] = await _make_jobs(1)
    async with get_sessionmaker()() as db:
        await db.execute(
            update(IngestionJob).where(IngestionJob.id == job_id).values(status=status)
        )
        await db.commit()
    assert await _claim("worker-a") is None

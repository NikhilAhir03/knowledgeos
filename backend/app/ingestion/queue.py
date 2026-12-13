"""A job queue in Postgres.

Why not Redis/Celery: the job row is written in the same transaction as the document
row, so an upload is either fully recorded *and* queued, or neither. With an external
broker those are two writes, and a crash between them leaves a document nobody will
ever process (or a job for a document that doesn't exist).

How it works:

* ``claim`` takes one due job with ``FOR UPDATE SKIP LOCKED``, so any number of workers
  can poll at once and never receive the same job or block each other.
* A claim is a lease (``locked_by`` / ``locked_until``), not a held transaction. If a
  worker dies, the lease runs out and another worker picks the job up.
* ``complete`` and ``fail`` only succeed for the worker that still holds the lease, so
  a worker that was presumed dead can't overwrite the result of its replacement.
* Failures retry with exponential backoff, then dead-letter as ``failed``.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models import Document, DocumentStatus, IngestionJob, JobStatus

MAX_BACKOFF_SECONDS = 600


def backoff_seconds(attempts: int, base: int) -> int:
    """Delay before the next try, after ``attempts`` tries: base, 2x, 4x ... capped."""
    return min(base * 2 ** max(attempts - 1, 0), MAX_BACKOFF_SECONDS)


def enqueue(db: AsyncSession, *, tenant_id: uuid.UUID, document_id: uuid.UUID) -> IngestionJob:
    """Add a job to the session. The caller commits, together with whatever it describes."""
    job = IngestionJob(
        tenant_id=tenant_id,
        document_id=document_id,
        status=JobStatus.QUEUED,
        max_attempts=get_settings().job_max_attempts,
    )
    db.add(job)
    return job


async def claim(db: AsyncSession, *, worker_id: str) -> IngestionJob | None:
    """Lease the next due job to ``worker_id``, or return ``None`` if there isn't one."""
    lease = timedelta(seconds=get_settings().job_lease_seconds)
    while True:
        due = or_(
            and_(IngestionJob.status == JobStatus.QUEUED, IngestionJob.run_after <= func.now()),
            # A running job whose lease expired: its worker crashed or stalled.
            and_(IngestionJob.status == JobStatus.RUNNING, IngestionJob.locked_until < func.now()),
        )
        candidate = (
            select(IngestionJob.id)
            .where(due)
            .order_by(IngestionJob.run_after, IngestionJob.created_at)
            .limit(1)
            .with_for_update(skip_locked=True)
            .scalar_subquery()
        )
        job = await db.scalar(
            update(IngestionJob)
            .where(IngestionJob.id == candidate)
            .values(
                status=JobStatus.RUNNING,
                attempts=IngestionJob.attempts + 1,
                locked_by=worker_id,
                locked_until=func.now() + lease,
            )
            .returning(IngestionJob)
        )
        if job is None:
            await db.commit()
            return None
        if job.attempts <= job.max_attempts:
            await db.commit()
            return job
        # Reclaimed one time too many: every worker that touched it died. Stop trying,
        # or a job that crashes workers would take the whole pool down forever.
        await _dead_letter(db, job, "Abandoned: workers repeatedly stopped mid-job.")
        await db.commit()


async def complete(db: AsyncSession, *, job_id: uuid.UUID, worker_id: str) -> bool:
    """Mark the job done. False if this worker no longer holds the lease."""
    updated = await db.scalar(
        update(IngestionJob)
        .where(*_held_by(job_id, worker_id))
        .values(status=JobStatus.SUCCEEDED, locked_by=None, locked_until=None, last_error=None)
        .returning(IngestionJob.id)
    )
    await db.commit()
    return updated is not None


async def fail(
    db: AsyncSession, *, job_id: uuid.UUID, worker_id: str, error: str, retry: bool = True
) -> JobStatus | None:
    """Record a failure and return the job's new status (``None`` if the lease was lost).

    With ``retry`` the job is re-queued with backoff until its attempts run out.
    Without it (the failure is permanent, e.g. a corrupt file) it dead-letters now.
    """
    job = await db.scalar(
        select(IngestionJob).where(*_held_by(job_id, worker_id)).with_for_update()
    )
    if job is None:
        await db.commit()
        return None

    error = error[:2000]
    if retry and job.attempts < job.max_attempts:
        delay = backoff_seconds(job.attempts, get_settings().job_backoff_base_seconds)
        job.status = JobStatus.QUEUED
        job.run_after = func.now() + timedelta(seconds=delay)
        job.locked_by = None
        job.locked_until = None
        job.last_error = error
        await db.execute(
            update(Document)
            .where(Document.id == job.document_id)
            .values(status=DocumentStatus.PENDING, error=error)
        )
    else:
        await _dead_letter(db, job, error)
    status = job.status
    await db.commit()
    return status


def _held_by(job_id: uuid.UUID, worker_id: str) -> tuple:
    return (
        IngestionJob.id == job_id,
        IngestionJob.status == JobStatus.RUNNING,
        IngestionJob.locked_by == worker_id,
    )


async def _dead_letter(db: AsyncSession, job: IngestionJob, error: str) -> None:
    job.status = JobStatus.FAILED
    job.locked_by = None
    job.locked_until = None
    job.last_error = error
    await db.execute(
        update(Document)
        .where(Document.id == job.document_id)
        .values(status=DocumentStatus.FAILED, error=error)
    )

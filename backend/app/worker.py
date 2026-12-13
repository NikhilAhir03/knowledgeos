"""The ingestion worker. Run with ``python -m app.worker``; scale by running more.

Each loop claims one job, runs the pipeline, and reports the outcome. Every step
uses its own short transaction, so nothing is held open while parsing or embedding.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import socket
import uuid

from app.connectors import sync
from app.core.config import get_settings
from app.core.http import ProviderError
from app.core.observability import configure_logging
from app.db.session import get_engine, get_sessionmaker, scoped_session
from app.ingestion import queue
from app.ingestion.embeddings import Embedder, get_embedder
from app.ingestion.parsers import UnreadableDocumentError
from app.ingestion.pipeline import ingest_document
from app.storage import Storage, get_storage

logger = logging.getLogger("knowledgeos.worker")


def new_worker_id() -> str:
    return f"{socket.gethostname()[:32]}-{os.getpid()}-{uuid.uuid4().hex[:8]}"


async def run_once(
    worker_id: str, *, embedder: Embedder | None = None, storage: Storage | None = None
) -> bool:
    """Claim and process one job. Returns False if the queue had nothing due."""
    sessions = get_sessionmaker()
    async with sessions() as db:
        job = await queue.claim(db, worker_id=worker_id)
    if job is None:
        return False

    logger.info("job %s: document %s, attempt %s", job.id, job.document_id, job.attempts)
    try:
        async with scoped_session(job.tenant_id) as db:
            chunks = await ingest_document(
                db,
                job.document_id,
                embedder=embedder or get_embedder(),
                storage=storage or get_storage(),
            )
    except Exception as exc:
        # A corrupt file or a rejected request will fail the same way every time.
        permanent = isinstance(exc, UnreadableDocumentError) or (
            isinstance(exc, ProviderError) and not exc.retryable
        )
        message = str(exc) if permanent else f"{type(exc).__name__}: {exc}"
        async with sessions() as db:
            status = await queue.fail(
                db, job_id=job.id, worker_id=worker_id, error=message, retry=not permanent
            )
        logger.warning("job %s failed (%s): %s", job.id, status or "lease lost", message)
        return True

    async with sessions() as db:
        held = await queue.complete(db, job_id=job.id, worker_id=worker_id)
    logger.info("job %s done: %s chunks%s", job.id, chunks, "" if held else " (lease lost)")
    return True


async def _loop(worker_id: str, stop: asyncio.Event) -> None:
    poll = get_settings().worker_poll_seconds
    while not stop.is_set():
        try:
            # Ingestion first: it is what people are waiting on. Then any due sync.
            worked = await run_once(worker_id) or await sync.run_once(worker_id)
        except Exception:
            logger.exception("worker loop error; backing off")  # e.g. database down
            worked = False
        if not worked:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=poll)


async def run_forever() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stop.set)  # finish the current job, then exit

    concurrency = get_settings().worker_concurrency
    base = new_worker_id()
    logger.info("worker %s started with %s loops", base, concurrency)
    await asyncio.gather(*(_loop(f"{base}-{n}", stop) for n in range(concurrency)))
    await get_engine().dispose()
    logger.info("worker %s stopped", base)


def main() -> None:
    configure_logging()
    asyncio.run(run_forever())


if __name__ == "__main__":
    main()

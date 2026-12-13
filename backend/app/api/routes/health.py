import secrets

from fastapi import APIRouter, Request, Response, status
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from app.api.deps import DbSession
from app.core.config import get_settings
from app.core.observability import INGESTION_JOBS, REGISTRY
from app.models import IngestionJob, JobStatus

router = APIRouter(tags=["health"])


@router.get("/healthz")
async def liveness() -> dict[str, str]:
    """The process is up. Used by the container healthcheck."""
    return {"status": "ok"}


@router.get("/readyz")
async def readiness(db: DbSession, response: Response) -> dict[str, str]:
    """The process can reach its database. Used by the load balancer."""
    try:
        await db.execute(text("SELECT 1"))
    except (SQLAlchemyError, OSError):
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "unavailable", "database": "down"}
    return {"status": "ok", "database": "up"}


@router.get("/metrics", include_in_schema=False)
async def metrics(request: Request, db: DbSession) -> Response:
    """Prometheus metrics. Keep this off the public internet, or set METRICS_TOKEN."""
    token = get_settings().metrics_token
    if token and not secrets.compare_digest(
        request.headers.get("authorization", ""), f"Bearer {token}"
    ):
        return Response(status_code=status.HTTP_401_UNAUTHORIZED)

    rows = await db.execute(select(IngestionJob.status, func.count()).group_by(IngestionJob.status))
    counts = {job_status: count for job_status, count in rows}
    for job_status in JobStatus:
        INGESTION_JOBS.labels(job_status.value).set(counts.get(job_status, 0))
    return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)

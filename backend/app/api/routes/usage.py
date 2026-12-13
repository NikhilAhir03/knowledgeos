from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import AdminAuth, DbSession
from app.schemas import UsageSummary
from app.services import usage

router = APIRouter(prefix="/usage", tags=["usage"])


@router.get("/summary", response_model=UsageSummary)
async def usage_summary(
    auth: AdminAuth, db: DbSession, days: Annotated[int, Query(ge=1, le=365)] = 30
) -> UsageSummary:
    """Questions answered, tokens, cost, cache hits and latency for this organization."""
    return UsageSummary.model_validate(await usage.summary(db, tenant_id=auth.tenant.id, days=days))

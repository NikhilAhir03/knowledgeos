"""Record what answers cost, and summarise it for an organization's admins."""

from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Float, case, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models import UsageEvent


def cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> Decimal | None:
    """Price a call from the configured per-million-token rates. None if unpriced."""
    price = get_settings().model_prices.get(model)
    if price is None:
        return None
    dollars = (
        prompt_tokens * price.get("input", 0.0) + completion_tokens * price.get("output", 0.0)
    ) / 1_000_000
    return Decimal(f"{dollars:.6f}")


def record(db: AsyncSession, **fields: Any) -> None:
    """Add a usage event to the session. The caller commits."""
    db.add(UsageEvent(**fields))


async def summary(db: AsyncSession, *, tenant_id: uuid.UUID, days: int) -> dict[str, Any]:
    recent = (
        UsageEvent.tenant_id == tenant_id,
        UsageEvent.created_at >= func.now() - timedelta(days=days),
    )
    cache_hit = case((UsageEvent.route == "cache", 1), else_=0)

    def percentile(fraction: float, column: Any) -> Any:
        return func.percentile_cont(fraction).within_group(column)

    totals = (
        await db.execute(
            select(
                func.count().label("requests"),
                func.coalesce(func.sum(UsageEvent.prompt_tokens), 0).label("prompt_tokens"),
                func.coalesce(func.sum(UsageEvent.completion_tokens), 0).label("completion_tokens"),
                func.coalesce(func.sum(UsageEvent.cost_usd), 0).label("cost_usd"),
                func.coalesce(func.avg(cast(cache_hit, Float)), 0).label("cache_hit_rate"),
                percentile(0.5, UsageEvent.total_ms).label("p50_ms"),
                percentile(0.95, UsageEvent.total_ms).label("p95_ms"),
                percentile(0.5, UsageEvent.ttft_ms).label("p50_ttft_ms"),
                # Requests whose model has no configured price: their cost is unknown,
                # so the total above is a floor, and the UI should say so.
                func.count()
                .filter(UsageEvent.cost_usd.is_(None), UsageEvent.route != "cache")
                .label("unpriced_requests"),
            ).where(*recent)
        )
    ).one()

    day = func.date_trunc("day", UsageEvent.created_at)
    by_day = await db.execute(
        select(
            day.label("day"),
            func.count().label("requests"),
            func.coalesce(func.sum(cache_hit), 0).label("cache_hits"),
            func.coalesce(func.sum(UsageEvent.cost_usd), 0).label("cost_usd"),
        )
        .where(*recent)
        .group_by(day)
        .order_by(day)
    )
    by_model = await db.execute(
        select(
            UsageEvent.model,
            UsageEvent.route,
            func.count().label("requests"),
            func.sum(UsageEvent.prompt_tokens).label("prompt_tokens"),
            func.sum(UsageEvent.completion_tokens).label("completion_tokens"),
            func.coalesce(func.sum(UsageEvent.cost_usd), 0).label("cost_usd"),
        )
        .where(*recent)
        .group_by(UsageEvent.model, UsageEvent.route)
        .order_by(func.count().desc(), UsageEvent.model, UsageEvent.route)
    )
    return {
        "days": days,
        "totals": dict(totals._mapping),
        "by_day": [dict(row._mapping) for row in by_day],
        "by_model": [dict(row._mapping) for row in by_model],
    }

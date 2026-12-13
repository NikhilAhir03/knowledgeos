"""Logging setup and Prometheus metrics."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

from app.core.config import get_settings

# Attributes every LogRecord has; anything else was passed via ``extra=`` and is
# worth emitting as its own JSON field.
_STANDARD = frozenset(logging.makeLogRecord({}).__dict__) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    """One JSON object per line, for log pipelines that index fields."""

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        entry.update({k: v for k, v in record.__dict__.items() if k not in _STANDARD})
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)


def configure_logging() -> None:
    handler = logging.StreamHandler()
    if get_settings().log_format == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)


# A private registry, so importing this module twice (tests, reloads) can't clash.
REGISTRY = CollectorRegistry()

HTTP_REQUESTS = Counter(
    "knowledgeos_http_requests_total",
    "HTTP requests handled.",
    ["method", "route", "status"],
    registry=REGISTRY,
)
HTTP_DURATION = Histogram(
    "knowledgeos_http_request_duration_seconds",
    "Time from request received to response finished (for streams: to the last byte).",
    ["method", "route"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
    registry=REGISTRY,
)
ANSWERS = Counter(
    "knowledgeos_answers_total",
    "Questions answered, by how: single, fast, strong (routed), cache, or error.",
    ["route"],
    registry=REGISTRY,
)
ANSWER_TTFT = Histogram(
    "knowledgeos_answer_first_token_seconds",
    "Time from the start of generation to the first token of the answer.",
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 16),
    registry=REGISTRY,
)
INGESTION_JOBS = Gauge(
    "knowledgeos_ingestion_jobs",
    "Ingestion jobs currently in each state. Read from the database at scrape time, "
    "so it reflects every worker, not just this process.",
    ["status"],
    registry=REGISTRY,
)

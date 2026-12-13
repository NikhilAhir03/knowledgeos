"""One retrying HTTP helper, shared by every client of an outside service."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

RETRYABLE_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504})


class ProviderError(Exception):
    """A provider call failed. ``retryable`` says whether trying again later could help."""

    def __init__(self, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


def _retry_after(response: httpx.Response, fallback: float) -> float:
    try:
        return min(float(response.headers.get("retry-after", "")), 30.0)
    except ValueError:
        return fallback


async def send(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    attempts: int = 4,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    **request: Any,
) -> httpx.Response:
    """Send a request and return the successful response.

    Rate limits, server errors and network failures are retried with exponential
    backoff (honouring ``Retry-After``). A 4xx that retrying can't fix raises at once.
    """
    error = "no attempt made"
    for attempt in range(1, attempts + 1):
        delay = min(0.5 * 2 ** (attempt - 1), 8.0)
        try:
            response = await client.request(method, url, **request)
        except httpx.TransportError as exc:
            error = f"{type(exc).__name__}: {exc}"
        else:
            if response.is_success:
                return response
            error = f"HTTP {response.status_code}: {response.text[:300]}"
            if response.status_code not in RETRYABLE_STATUS:
                raise ProviderError(error, retryable=False)
            delay = _retry_after(response, delay)
        if attempt < attempts:
            await sleep(delay)
    raise ProviderError(f"gave up after {attempts} attempts; last error: {error}", retryable=True)


async def post_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    json: dict[str, Any],
    api_key: str | None,
    attempts: int = 4,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict[str, Any]:
    """POST JSON with a bearer key and return the decoded body. Retries as ``send``."""
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    response = await send(
        client, "POST", url, json=json, headers=headers, attempts=attempts, sleep=sleep
    )
    return response.json()

"""Notion: every page shared with an internal integration, as Markdown.

Setup on the Notion side: create an internal integration with "read content", copy
its token, and share the pages you want with it. Nothing else is visible to it.
"""

from __future__ import annotations

from typing import Any

import httpx

from app.connectors import ConnectorError, RemoteItem, safe_name
from app.core.http import ProviderError, send

API = "https://api.notion.com/v1"
# Pinned: Notion's versions are dated, and newer ones change response shapes.
NOTION_VERSION = "2026-03-11"


def _title(page: dict[str, Any]) -> str:
    """A page's title lives in whichever property has type "title"; its key varies."""
    for value in (page.get("properties") or {}).values():
        if isinstance(value, dict) and value.get("type") == "title":
            return "".join(part.get("plain_text", "") for part in value.get("title") or [])
    return ""


class NotionConnector:
    def __init__(
        self, *, token: str, max_items: int, client: httpx.AsyncClient | None = None
    ) -> None:
        self._headers = {"Authorization": f"Bearer {token}", "Notion-Version": NOTION_VERSION}
        self._max_items = max_items
        self._client = client or httpx.AsyncClient(timeout=30.0)

    async def _call(self, method: str, path: str, **request: Any) -> dict[str, Any]:
        try:
            response = await send(
                self._client, method, f"{API}{path}", headers=self._headers, **request
            )
        except ProviderError as exc:
            raise ConnectorError(f"Notion: {exc}") from exc
        return response.json()

    async def list_items(self) -> list[RemoteItem]:
        items: list[RemoteItem] = []
        cursor: str | None = None
        while len(items) < self._max_items:
            body: dict[str, Any] = {
                "filter": {"property": "object", "value": "page"},
                "sort": {"timestamp": "last_edited_time", "direction": "descending"},
                "page_size": 100,
            }
            if cursor:
                body["start_cursor"] = cursor
            page = await self._call("POST", "/search", json=body)
            for result in page.get("results", []):
                # Search can return stubs (id only) and trashed pages; neither is content.
                if result.get("object") != "page" or "last_edited_time" not in result:
                    continue
                if result.get("in_trash") or result.get("archived"):
                    continue
                name = safe_name(_title(result), fallback=f"Untitled {result['id'][:8]}")
                items.append(
                    RemoteItem(
                        external_id=result["id"],
                        filename=f"{name}.md",
                        version=result["last_edited_time"],
                    )
                )
            cursor = page.get("next_cursor")
            if not page.get("has_more") or not cursor:
                break
        return items[: self._max_items]

    async def fetch(self, item: RemoteItem) -> bytes:
        page = await self._call("GET", f"/pages/{item.external_id}/markdown")
        title = item.filename.removesuffix(".md")
        # The title isn't part of a page's body; put it back as the top heading so
        # chunks carry it in their heading path.
        return f"# {title}\n\n{page.get('markdown', '')}\n".encode()

"""Connections to places documents live. Each one can list what's there and fetch it.

A connector is deliberately small: it knows how to talk to one service, and nothing
about tenants, databases or ingestion. ``app.connectors.sync`` does the bookkeeping.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from app.core.errors import DomainError

SUPPORTED_SUFFIXES = (".pdf", ".docx", ".md", ".markdown", ".txt")


class ConnectorError(Exception):
    """The remote service refused or failed. The message is shown to an admin."""


@dataclass(frozen=True, slots=True)
class RemoteItem:
    external_id: str
    filename: str  # with an extension the ingestion pipeline understands
    version: str  # changes whenever the content does (a timestamp or revision)


class Connector(Protocol):
    async def list_items(self) -> list[RemoteItem]: ...
    async def fetch(self, item: RemoteItem) -> bytes: ...


def safe_name(title: str, fallback: str) -> str:
    """A title as a file name: no path separators, a sane length."""
    cleaned = " ".join(title.replace("/", " ").replace("\\", " ").split())
    return (cleaned or fallback)[:200]


def validate(kind: str, config: dict[str, Any], credentials: dict[str, Any]) -> None:
    """Reject a connection that can't possibly work, before anything is saved."""
    if kind == "notion":
        if not str(credentials.get("token", "")).strip():
            raise DomainError("A Notion connection needs an integration token.")
    elif kind == "google_drive":
        account = credentials.get("service_account")
        if not isinstance(account, dict) or not {"client_email", "private_key"} <= account.keys():
            raise DomainError(
                "A Google Drive connection needs a service account key "
                "(the JSON file, with client_email and private_key)."
            )
        if not str(config.get("folder_id", "")).strip():
            raise DomainError("A Google Drive connection needs the folder's ID.")
    else:
        raise DomainError(f"Unknown connection type: {kind}.")


def build(
    kind: str,
    config: dict[str, Any],
    credentials: dict[str, Any],
    *,
    max_items: int,
    client: httpx.AsyncClient | None = None,
) -> Connector:
    from app.connectors.google_drive import GoogleDriveConnector
    from app.connectors.notion import NotionConnector

    validate(kind, config, credentials)
    if kind == "notion":
        return NotionConnector(token=credentials["token"], max_items=max_items, client=client)
    return GoogleDriveConnector(
        service_account=credentials["service_account"],
        folder_id=config["folder_id"],
        max_items=max_items,
        client=client,
    )


KINDS = ("google_drive", "notion")

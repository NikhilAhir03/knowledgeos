"""Google Drive: the files in one folder (and its subfolders), via a service account.

Setup on the Google side: create a service account, download its JSON key, and share
the folder with the account's email address as a viewer. It can read that folder and
nothing else in the Drive.
"""

from __future__ import annotations

import time
from typing import Any

import httpx
import jwt

from app.connectors import SUPPORTED_SUFFIXES, ConnectorError, RemoteItem, safe_name
from app.core.http import ProviderError, send

API = "https://www.googleapis.com/drive/v3"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/drive.readonly"
FOLDER = "application/vnd.google-apps.folder"
GOOGLE_DOC = "application/vnd.google-apps.document"
MAX_DEPTH = 5


class GoogleDriveConnector:
    def __init__(
        self,
        *,
        service_account: dict[str, Any],
        folder_id: str,
        max_items: int,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._account = service_account
        self._folder_id = folder_id
        self._max_items = max_items
        self._client = client or httpx.AsyncClient(timeout=60.0)
        self._google_docs: set[str] = set()  # ids that must be exported, not downloaded
        self._token: str | None = None
        self._token_expires = 0.0

    async def _access_token(self) -> str:
        """Trade a signed assertion for a short-lived access token (cached until it expires)."""
        if self._token and time.time() < self._token_expires - 60:
            return self._token
        now = int(time.time())
        token_url = self._account.get("token_uri", TOKEN_URL)
        try:
            assertion = jwt.encode(
                {
                    "iss": self._account["client_email"],
                    "scope": SCOPE,
                    "aud": token_url,
                    "iat": now,
                    "exp": now + 3600,
                },
                self._account["private_key"],
                algorithm="RS256",
            )
        except (ValueError, TypeError, jwt.PyJWTError) as exc:
            raise ConnectorError(
                "Google Drive: the service account key isn't a valid private key."
            ) from exc
        try:
            response = await send(
                self._client,
                "POST",
                token_url,
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": assertion,
                },
            )
        except ProviderError as exc:
            raise ConnectorError(f"Google Drive sign-in failed: {exc}") from exc
        body = response.json()
        self._token = body["access_token"]
        self._token_expires = time.time() + float(body.get("expires_in", 3600))
        return self._token

    async def _get(self, path: str, **params: Any) -> httpx.Response:
        headers = {"Authorization": f"Bearer {await self._access_token()}"}
        try:
            return await send(self._client, "GET", f"{API}{path}", headers=headers, params=params)
        except ProviderError as exc:
            raise ConnectorError(f"Google Drive: {exc}") from exc

    async def _children(self, folder_id: str) -> list[dict[str, Any]]:
        files: list[dict[str, Any]] = []
        page_token: str | None = None
        while True:
            params: dict[str, Any] = {
                "q": f"'{folder_id}' in parents and trashed = false",
                "fields": "nextPageToken,files(id,name,mimeType,modifiedTime)",
                "pageSize": 200,
                # Without these two, files in shared drives are silently left out.
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            }
            if page_token:
                params["pageToken"] = page_token
            body = (await self._get("/files", **params)).json()
            files.extend(body.get("files", []))
            page_token = body.get("nextPageToken")
            if not page_token:
                return files

    async def list_items(self) -> list[RemoteItem]:
        items: list[RemoteItem] = []
        folders = [(self._folder_id, 0)]
        while folders and len(items) < self._max_items:
            folder_id, depth = folders.pop(0)
            for entry in await self._children(folder_id):
                kind, name = entry.get("mimeType", ""), entry.get("name", "")
                if kind == FOLDER:
                    if depth < MAX_DEPTH:
                        folders.append((entry["id"], depth + 1))
                elif kind == GOOGLE_DOC:
                    # Native Google Docs have no file to download; they are exported.
                    self._google_docs.add(entry["id"])
                    items.append(
                        RemoteItem(
                            entry["id"], f"{safe_name(name, 'Untitled')}.md", entry["modifiedTime"]
                        )
                    )
                elif name.lower().endswith(SUPPORTED_SUFFIXES):
                    items.append(
                        RemoteItem(
                            entry["id"], safe_name(name, "untitled.txt"), entry["modifiedTime"]
                        )
                    )
                # Everything else (Sheets, Slides, images, archives) is left alone.
        return items[: self._max_items]

    async def fetch(self, item: RemoteItem) -> bytes:
        if item.external_id in self._google_docs:
            response = await self._get(
                f"/files/{item.external_id}/export", mimeType="text/markdown"
            )
        else:
            response = await self._get(
                f"/files/{item.external_id}", alt="media", supportsAllDrives="true"
            )
        return response.content

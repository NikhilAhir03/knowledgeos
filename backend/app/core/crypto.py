"""Encrypt secrets that have to be stored, such as a connection's API token."""

from __future__ import annotations

import base64
import hashlib
import json
from functools import lru_cache
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import get_settings


class DecryptionError(Exception):
    """The stored value can't be read with the current key."""


@lru_cache
def _fernet() -> Fernet:
    settings = get_settings()
    if settings.connector_encryption_key:
        return Fernet(settings.connector_encryption_key.encode())
    # Derived, with a label so this key is never the same bytes as the signing secret.
    digest = hashlib.sha256(b"knowledgeos/connector-credentials:" + settings.jwt_secret.encode())
    return Fernet(base64.urlsafe_b64encode(digest.digest()))


def encrypt_json(value: dict[str, Any]) -> str:
    return _fernet().encrypt(json.dumps(value).encode()).decode()


def decrypt_json(token: str) -> dict[str, Any]:
    try:
        return json.loads(_fernet().decrypt(token.encode()))
    except (InvalidToken, ValueError) as exc:
        raise DecryptionError(
            "Saved credentials can't be decrypted. Was the encryption key changed?"
        ) from exc

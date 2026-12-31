"""Blob storage in the database (design v3, B2). Small binaries only: audio clips, photos.

A blob's id is an HMAC of its content key with a per-installation secret, so
the same content gets the same id (outputs stay hash-stable across builds)
while ids cannot be guessed from the content.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets

from sqlalchemy.orm import sessionmaker

from . import db
from .hashing import sha256


class BlobStore:
    def __init__(self, sessions: sessionmaker):
        self._sessions = sessions
        self._secret = self._load_secret()

    def _load_secret(self) -> bytes:
        with self._sessions.begin() as s:
            row = s.get(db.SettingRow, "blob_secret")
            if row is None:
                row = db.SettingRow(key="blob_secret", value=secrets.token_hex(32))
                s.add(row)
            return bytes.fromhex(row.value)

    def id_for(self, key: str) -> str:
        return hmac.new(self._secret, key.encode(), hashlib.sha256).hexdigest()[:48]

    def put(self, data: bytes, mime: str, key: str | None = None, business_id: str | None = None) -> str:
        blob_id = self.id_for(key or sha256(mime, data.hex()))
        with self._sessions.begin() as s:
            if s.get(db.BlobRow, blob_id) is None:
                s.add(db.BlobRow(id=blob_id, business_id=business_id, mime=mime, data=data))
        return blob_id

    def get(self, blob_id: str) -> tuple[bytes, str] | None:
        with self._sessions() as s:
            row = s.get(db.BlobRow, blob_id)
            return None if row is None else (row.data, row.mime)

    def has(self, key: str) -> str | None:
        blob_id = self.id_for(key)
        with self._sessions() as s:
            return blob_id if s.get(db.BlobRow, blob_id) is not None else None

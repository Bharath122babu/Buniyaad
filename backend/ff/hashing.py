"""Canonical JSON and hashing shared by the event log and the compiler."""
from __future__ import annotations

import hashlib
import json
from typing import Any


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def sha256(*parts: Any) -> str:
    h = hashlib.sha256()
    for part in parts:
        data = part if isinstance(part, str) else canonical(part)
        h.update(data.encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()

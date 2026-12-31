"""Output caps for tool results, with the full text spilled to the run's scratch folder.

A result over :data:`MAX_LINES` lines or :data:`MAX_BYTES` bytes is cut to its head; the whole text is
saved under ``<scratch>/<run_id>/`` and the model is told the file's path and to page through it with
``fs.read`` (which may read files in its own run's scratch folder, and nowhere else outside the workspace).
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import tempfile
from pathlib import Path

MAX_LINES = 2000
MAX_BYTES = 50 * 1024

_SAFE = re.compile(r"[^A-Za-z0-9_.-]")


class ScratchSpace:
    """Per-run scratch folders under one base folder (default: a private folder in the system temp dir)."""

    def __init__(self, base: str | Path | None = None):
        self.base = Path(base) if base is not None else Path(tempfile.mkdtemp(prefix="ff-scratch-"))
        self.base.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.base = self.base.resolve()

    def dir(self, run_id: str) -> Path:
        name = _SAFE.sub("_", run_id or "run")[:80] or "run"
        folder = self.base / name
        folder.mkdir(exist_ok=True, mode=0o700)
        return folder

    def contains(self, run_id: str, raw: str) -> Path | None:
        """The resolved path if ``raw`` names an existing regular file directly inside this run's folder
        (no symlinks anywhere below the base), else None."""
        try:
            candidate = Path(raw)
            if not candidate.is_absolute():
                return None
            folder = self.dir(run_id)
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            return None
        if not resolved.is_relative_to(folder) or candidate.is_symlink() or not resolved.is_file():
            return None
        node = candidate
        while node != node.parent and node != self.base:
            if node.is_symlink():
                return None
            node = node.parent
        return resolved

    def spill(self, run_id: str, label: str, text: str) -> Path:
        path = self.dir(run_id) / f"{_SAFE.sub('_', label)[:60]}-{secrets.token_hex(4)}.txt"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        return path

    def remove(self, run_id: str) -> None:
        shutil.rmtree(self.base / _SAFE.sub("_", run_id or "run")[:80], ignore_errors=True)


def head(text: str, max_lines: int = MAX_LINES, max_bytes: int = MAX_BYTES) -> tuple[str, int, bool]:
    """(head of text within both caps, lines kept, whether anything was cut)."""
    lines = text.split("\n")
    kept, size = [], 0
    for line in lines[:max_lines]:
        n = len(line.encode("utf-8")) + 1
        if size + n > max_bytes:
            break
        kept.append(line)
        size += n
    cut = len(kept) < len(lines)
    return "\n".join(kept), len(kept), cut


def truncate_output(text: str, scratch: ScratchSpace | None, run_id: str, label: str,
                    max_lines: int = MAX_LINES, max_bytes: int = MAX_BYTES) -> dict:
    """{"text", "truncated", "spilled_to"}: the text itself when within the caps, else its head plus a hint."""
    kept, count, cut = head(text, max_lines, max_bytes)
    if not cut:
        return {"text": text, "truncated": False, "spilled_to": None}
    total = text.count("\n") + 1
    if scratch is None:
        hint = (f"\n\n... output truncated: showing the first {count} of {total} lines "
                "(no scratch folder is configured, so the rest was not saved).")
        return {"text": kept + hint, "truncated": True, "spilled_to": None}
    path = scratch.spill(run_id, label, text)
    hint = (f"\n\n... output truncated: showing the first {count} of {total} lines. The full output was saved "
            f"to {path}\nUse fs.read with path=\"{path}\" and offset={count + 1} to read the rest in ranges.")
    return {"text": kept + hint, "truncated": True, "spilled_to": str(path)}

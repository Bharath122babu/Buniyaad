"""Parsers for git's machine-readable output (porcelain v2 status, numstat, log records, blame porcelain)."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

#: Codes of porcelain v2's XY field.
_CODES = {".": "unmodified", "M": "modified", "T": "type_changed", "A": "added", "D": "deleted",
          "R": "renamed", "C": "copied", "U": "unmerged"}


def _state(code: str) -> str:
    return _CODES.get(code, code)


def status_v2(raw: bytes) -> dict[str, Any]:
    """``git status --porcelain=v2 --branch -z`` as {branch..., entries: [...]}."""
    fields = raw.decode("utf-8", "replace").split("\0")
    out: dict[str, Any] = {"branch": None, "commit": None, "upstream": None, "ahead": 0, "behind": 0,
                           "detached": False, "entries": []}
    i = 0
    while i < len(fields):
        rec = fields[i]
        i += 1
        if not rec:
            continue
        if rec.startswith("# "):
            key, _, value = rec[2:].partition(" ")
            if key == "branch.oid":
                out["commit"] = None if value == "(initial)" else value
            elif key == "branch.head":
                out["detached"] = value == "(detached)"
                out["branch"] = None if out["detached"] else value
            elif key == "branch.upstream":
                out["upstream"] = value
            elif key == "branch.ab":
                m = re.match(r"\+(\d+) -(\d+)", value)
                if m:
                    out["ahead"], out["behind"] = int(m.group(1)), int(m.group(2))
            continue
        kind = rec[0]
        if kind == "1":
            parts = rec.split(" ", 8)
            xy, path = parts[1], parts[8]
            out["entries"].append({"path": path, "index": _state(xy[0]), "worktree": _state(xy[1]),
                                   "kind": "changed"})
        elif kind == "2":
            parts = rec.split(" ", 9)
            xy, path = parts[1], parts[9]
            orig = fields[i] if i < len(fields) else ""
            i += 1
            out["entries"].append({"path": path, "orig_path": orig, "index": _state(xy[0]),
                                   "worktree": _state(xy[1]), "kind": "renamed" if parts[8].startswith("R") else "copied"})
        elif kind == "u":
            parts = rec.split(" ", 10)
            out["entries"].append({"path": parts[10], "index": _state(parts[1][0]), "worktree": _state(parts[1][1]),
                                   "kind": "unmerged"})
        elif kind == "?":
            out["entries"].append({"path": rec[2:], "index": "untracked", "worktree": "untracked", "kind": "untracked"})
        elif kind == "!":
            out["entries"].append({"path": rec[2:], "index": "ignored", "worktree": "ignored", "kind": "ignored"})
    return out


def numstat(raw: bytes) -> list[dict[str, Any]]:
    """``git diff --numstat -z``: [{path, orig_path?, additions, deletions, binary}]."""
    fields = raw.decode("utf-8", "replace").split("\0")
    out: list[dict[str, Any]] = []
    i = 0
    while i < len(fields):
        rec = fields[i]
        i += 1
        if not rec:
            continue
        added, deleted, path = (rec.split("\t", 2) + ["", ""])[:3]
        item: dict[str, Any] = {"path": path}
        if path == "" and i + 1 < len(fields):   # a rename: the two paths follow as their own fields
            item["orig_path"], item["path"] = fields[i], fields[i + 1]
            i += 2
        binary = added == "-" and deleted == "-"
        item.update(additions=0 if binary else int(added or 0), deletions=0 if binary else int(deleted or 0),
                    binary=binary)
        out.append(item)
    return out


LOG_FORMAT = "%H%x1f%h%x1f%an%x1f%ae%x1f%aI%x1f%P%x1f%s%x1f%b%x1e"


def log_records(raw: bytes, body_chars: int = 1000) -> list[dict[str, Any]]:
    out = []
    for rec in raw.decode("utf-8", "replace").split("\x1e"):
        rec = rec.strip("\n")
        if not rec:
            continue
        parts = rec.split("\x1f")
        if len(parts) < 8:
            continue
        sha, short, name, email, date, parents, subject, body = parts[:8]
        out.append({"commit": sha, "short": short, "author": name, "email": email, "date": date,
                    "parents": parents.split(), "subject": subject, "body": body.strip()[:body_chars]})
    return out


def _blame_date(info: dict[str, str]) -> str:
    """ISO 8601 date from blame's author-time (epoch seconds) and author-tz (+hhmm)."""
    try:
        seconds = int(info["author-time"])
    except (KeyError, ValueError):
        return ""
    tz = info.get("author-tz", "+0000")
    m = re.fullmatch(r"([+-])(\d\d)(\d\d)", tz)
    offset = timedelta(hours=int(m.group(2)), minutes=int(m.group(3))) if m else timedelta()
    if m and m.group(1) == "-":
        offset = -offset
    return datetime.fromtimestamp(seconds, timezone(offset)).isoformat()


def blame_porcelain(raw: bytes) -> list[dict[str, Any]]:
    """``git blame --porcelain``: one item per line with its commit's author, date and summary."""
    commits: dict[str, dict[str, str]] = {}
    lines: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    header = re.compile(r"^([0-9a-f]{40}|[0-9a-f]{64}) (\d+) (\d+)(?: (\d+))?$")
    for line in raw.decode("utf-8", "replace").split("\n"):
        if current is None:
            m = header.match(line)
            if m:
                sha = m.group(1)
                commits.setdefault(sha, {})
                current = {"commit": sha, "line": int(m.group(3)), "orig_line": int(m.group(2))}
            continue
        if line.startswith("\t"):
            info = commits[current["commit"]]
            uncommitted = set(current["commit"]) == {"0"}
            lines.append({"line": current["line"], "commit": None if uncommitted else current["commit"],
                          "author": "(not committed yet)" if uncommitted else info.get("author", ""),
                          "date": _blame_date(info), "summary": info.get("summary", ""),
                          "text": line[1:]})
            current = None
            continue
        key, _, value = line.partition(" ")
        commits[current["commit"]][key] = value
    return lines

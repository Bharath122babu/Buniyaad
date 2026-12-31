"""fs.read: numbered lines of a text file, or a folder's entries.

Lines are numbered from 1 and shown as ``N: text``; at most ``limit`` lines (default and maximum 2000),
each cut at 2000 characters, and at most 50 KB in all; the footer says how to continue. Reading a file
records a read stamp for the run (see :mod:`.state`), which ``fs.write`` requires before an overwrite.
A file in the run's own scratch folder (spilled output) may be read by its absolute path.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..spec import Hints, ToolContext, ToolError, ToolSpec
from .textio import BOM, looks_binary
from .truncate import MAX_BYTES

if TYPE_CHECKING:
    from . import FileTools

DEFAULT_LIMIT = 2000
MAX_LINE_CHARS = 2000
MAX_READ_FILE = 50_000_000
MAX_DIR_ENTRIES = 2000


def _read_lines(path: Path, display: str, offset: int, limit: int) -> dict[str, Any]:
    size = path.stat().st_size
    if size > MAX_READ_FILE:
        raise ToolError(f"{display} is {size // 1_000_000} MB; use fs.grep to find the part you need")
    digest = hashlib.sha256()
    shown: list[str] = []
    used = 0
    total = 0
    capped = False
    with path.open("rb") as f:
        sample = f.read(8192)
        if looks_binary(path, sample):
            raise ToolError(f"Cannot read binary file: {display}")
        f.seek(0)
        for raw in f:
            digest.update(raw)
            total += 1
            if total < offset or len(shown) >= limit or capped:
                continue
            text = raw.decode("utf-8", errors="replace").rstrip("\n").rstrip("\r")
            if total == 1 and text.startswith(BOM):
                text = text[1:]
            if len(text) > MAX_LINE_CHARS:
                text = text[:MAX_LINE_CHARS] + f"... (line truncated to {MAX_LINE_CHARS} chars)"
            entry = f"{total}: {text}"
            size_entry = len(entry.encode("utf-8")) + 1
            if used + size_entry > MAX_BYTES:
                capped = True
                continue
            shown.append(entry)
            used += size_entry
    if total == 0:
        if offset > 1:
            raise ToolError(f"Offset {offset} is out of range for this file (0 lines)")
        return {"content": "(File is empty)", "start": 1, "end": 0, "total_lines": 0, "truncated": False,
                "next_offset": None, "digest": digest.hexdigest()}
    if offset > total:
        raise ToolError(f"Offset {offset} is out of range for this file ({total} lines)")
    end = offset + len(shown) - 1
    more = end < total
    if capped:
        footer = f"(Output capped at {MAX_BYTES // 1024} KB. Showing lines {offset}-{end}. Use offset={end + 1} to continue.)"
    elif more:
        footer = f"(Showing lines {offset}-{end} of {total}. Use offset={end + 1} to continue.)"
    else:
        footer = f"(End of file - total {total} lines)"
    return {"content": "\n".join(shown) + "\n\n" + footer, "start": offset, "end": end, "total_lines": total,
            "truncated": more, "next_offset": end + 1 if more else None, "digest": digest.hexdigest()}


def _list_dir(tools: FileTools, folder: Path, rel: str, offset: int, limit: int) -> dict[str, Any]:
    names = []
    for child in sorted(folder.iterdir(), key=lambda p: p.name):
        child_rel = child.name if rel == "." else f"{rel}/{child.name}"
        try:
            tools.confined.resolve(child_rel, directory=child.is_dir())
        except ToolError:
            continue   # excluded by the workspace rules (dot-folder, secret, link, skipped folder)
        names.append(child.name + ("/" if child.is_dir() else ""))
        if len(names) > MAX_DIR_ENTRIES + offset:
            break
    page = names[offset - 1:offset - 1 + limit]
    more = offset - 1 + len(page) < len(names)
    footer = (f"({len(page)} entries shown; use offset={offset + len(page)} to continue.)" if more
              else f"({len(names)} entries)")
    return {"path": rel, "kind": "directory", "entries": page, "truncated": more,
            "next_offset": offset + len(page) if more else None,
            "content": "\n".join(page) + ("\n\n" if page else "") + footer}


def make_spec(tools: FileTools) -> ToolSpec:
    def handler(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        raw = args["path"]
        offset = args.get("offset", 1)
        limit = args.get("limit", DEFAULT_LIMIT)
        scratch = tools.state.scratch.contains(ctx.run_id, raw) if os.path.isabs(raw) else None
        if scratch is not None:
            out = _read_lines(scratch, str(scratch), offset, limit)
            out.pop("digest")
            return {"path": str(scratch), "kind": "file", **out}
        target, rel = tools.confined.resolve(raw, directory=True)
        if target.is_dir():
            return _list_dir(tools, target, rel, offset, limit)
        if not target.exists():
            raise ToolError(f"File not found: {rel}")
        if not target.is_file():
            raise ToolError(f"{rel} is not a regular file")
        with tools.state.locked([rel]):
            out = _read_lines(target, rel, offset, limit)
            tools.state.record_read(ctx.run_id, rel, out.pop("digest"))
        return {"path": rel, "kind": "file", **out}

    return ToolSpec(
        name="fs.read", group="fs", tier="T0",
        description=("Read a text file in the workspace as numbered lines 'N: text' (line numbers start at 1), "
                     "or list a folder. offset is the first line to show (default 1); limit the number of lines "
                     "(default and maximum 2000). Lines over 2000 characters and output over 50 KB are cut, and "
                     "the footer gives the offset to continue from. Read a file before you write or edit it. A "
                     "path that a truncated tool result named in the run's scratch folder can be read here too."),
        input_schema={"type": "object", "additionalProperties": False, "required": ["path"], "properties": {
            "path": {"type": "string", "minLength": 1, "maxLength": 2048,
                     "description": "Workspace-relative path (or absolute inside the workspace)."},
            "offset": {"type": "integer", "minimum": 1, "description": "First line number to show."},
            "limit": {"type": "integer", "minimum": 1, "maximum": DEFAULT_LIMIT}}},
        handler=handler,
        hints=Hints(read_only=True, destructive=False, idempotent=True, open_world=False),
    )

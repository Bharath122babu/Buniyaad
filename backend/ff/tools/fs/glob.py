"""fs.glob: workspace files whose path matches a glob, newest first.

Files come from SOVEREIGN's workspace walk (``git ls-files`` when the workspace is a Git repository,
else a walk that honours .gitignore), so dot-folders, skipped folders, secrets and symlinks never appear.
A pattern without "/" matches file names at any depth (``*.py``); with "/" it matches the path relative to
``path`` (``src/**/*.ts``).
"""
from __future__ import annotations

import fnmatch
from functools import lru_cache
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from ..spec import Hints, ToolContext, ToolError, ToolSpec

if TYPE_CHECKING:
    from . import FileTools

LIMIT = 100


def matcher(pattern: str):
    """A predicate over paths relative to the search folder."""
    if "/" not in pattern:
        return lambda rel: fnmatch.fnmatchcase(PurePosixPath(rel).name, pattern)
    # PurePath.full_match was introduced in Python 3.13, while Founders Factory
    # supports 3.12. Match complete path segments; ** consumes zero or more.
    parts = PurePosixPath(pattern).parts

    def matches(rel: str) -> bool:
        names = PurePosixPath(rel).parts

        @lru_cache(maxsize=None)
        def walk(i: int, j: int) -> bool:
            if j == len(parts):
                return i == len(names)
            if parts[j] == "**":
                return walk(i, j + 1) or (i < len(names) and walk(i + 1, j))
            return i < len(names) and fnmatch.fnmatchcase(names[i], parts[j]) and walk(i + 1, j + 1)

        return walk(0, 0)

    return matches


def make_spec(tools: FileTools) -> ToolSpec:
    def handler(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        pattern = args["pattern"]
        folder, folder_rel = tools.confined.resolve(args.get("path") or ".", directory=True)
        if not folder.is_dir():
            raise ToolError(f"{folder_rel} is not a folder")
        match = matcher(pattern)
        found = []
        for rel in tools.walk(folder_rel, ctx):
            inner = rel if folder_rel == "." else rel[len(folder_rel) + 1:]
            if match(inner):
                try:
                    found.append((tools.confined.root.joinpath(rel).stat().st_mtime, rel))
                except OSError:
                    continue
        found.sort(key=lambda x: (-x[0], x[1]))
        files = [rel for _, rel in found[:LIMIT]]
        truncated = len(found) > LIMIT
        lines = files or ["No files found"]
        if truncated:
            lines += ["", (f"(Results are truncated: showing the first {LIMIT} of {len(found)}. Use a more "
                           "specific path or pattern.)")]
        return {"files": files, "count": len(found), "truncated": truncated, "output": "\n".join(lines)}

    return ToolSpec(
        name="fs.glob", group="fs", tier="T0",
        description=("Find workspace files by glob pattern, newest first (at most 100). A pattern without '/' "
                     "matches file names at any depth ('*.py'); with '/' it matches the path under 'path' "
                     "('src/**/*.ts'). Ignored, hidden and secret files are never listed."),
        input_schema={"type": "object", "additionalProperties": False, "required": ["pattern"], "properties": {
            "pattern": {"type": "string", "minLength": 1, "maxLength": 256},
            "path": {"type": "string", "maxLength": 2048, "description": "Folder to search (default: the root)."}}},
        handler=handler,
        hints=Hints(read_only=True, destructive=False, idempotent=True, open_world=False),
    )

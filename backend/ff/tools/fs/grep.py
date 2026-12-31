"""fs.grep: lines matching a regular expression, through ripgrep when it is installed.

ripgrep runs with ``--json --no-config``, no symlink following, its own ignore rules (hidden and
gitignored files skipped) plus the workspace's skipped folders and secret names, a clean environment and
a timeout; every reported file is re-checked against the workspace rules. Without ripgrep the same search
runs in Python (``re`` syntax) over the workspace walk. Results: at most 100 matches, files newest first.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sovereign.workspace import SECRET, SKIP

from ..spec import Hints, ToolContext, ToolError, ToolSpec
from .glob import matcher
from .textio import looks_binary
from .truncate import truncate_output

if TYPE_CHECKING:
    from . import FileTools

LIMIT = 100
MAX_LINE = 2000
TIMEOUT = 30
MAX_SCAN_FILE = 5_000_000


def find_rg() -> str | None:
    return shutil.which("rg")


def _rg(rg: str, tools: FileTools, ctx: ToolContext, pattern: str, target: Path, include: str | None
        ) -> list[tuple[str, int, str]]:
    argv = [rg, "--json", "--no-config", "--no-messages", "--max-filesize", "5M", "--regexp", pattern]
    for name in sorted(SKIP | SECRET):
        argv += ["--glob", f"!{name}"]
    if include:
        argv += ["--glob", include]
    argv += ["--", str(target)]
    env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "SYSTEMROOT") if k in os.environ}
    proc = subprocess.Popen(argv, cwd=tools.confined.root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=env)
    deadline = time.monotonic() + TIMEOUT
    out: list[tuple[str, int, str]] = []
    try:
        while True:
            try:
                stdout, stderr = proc.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                if ctx.cancel.is_set():
                    raise ToolError("search cancelled") from None
                if time.monotonic() > deadline:
                    raise ToolError(f"search timed out after {TIMEOUT} s; narrow the path or the pattern") from None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    if proc.returncode == 2 and b'"type":"match"' not in stdout:
        message = stderr.decode("utf-8", "replace").strip()
        raise ToolError(f"ripgrep failed: {message[:500] or 'exit code 2'}")
    root = tools.confined.root
    for raw in stdout.splitlines():
        try:
            event = json.loads(raw)
        except ValueError:
            continue
        if event.get("type") != "match":
            continue
        data = event["data"]
        name, text = data["path"].get("text"), data["lines"].get("text")
        if name is None or text is None:   # non-UTF-8 path or line: rg sends base64 bytes; skip them
            continue
        path = Path(name)
        rel = (path if path.is_absolute() else root / path).relative_to(root).as_posix()
        out.append((rel, data["line_number"], text.rstrip("\n").rstrip("\r")))
    return out


def _python(tools: FileTools, ctx: ToolContext, pattern: str, folder_rel: str, single: str | None,
            include: str | None) -> list[tuple[str, int, str]]:
    try:
        regex = re.compile(pattern)
    except re.error as e:
        raise ToolError(f"invalid regular expression: {e}") from None
    wanted = matcher(include) if include else None
    files = [single] if single else tools.walk(folder_rel, ctx)
    out: list[tuple[str, int, str]] = []
    deadline = time.monotonic() + TIMEOUT
    for rel in files:
        if time.monotonic() > deadline:
            raise ToolError(f"search timed out after {TIMEOUT} s; narrow the path or the pattern")
        inner = rel if folder_rel == "." or single else rel[len(folder_rel) + 1:]
        if wanted is not None and not wanted(inner):
            continue
        path = tools.confined.root / rel
        try:
            if path.stat().st_size > MAX_SCAN_FILE:
                continue
            data = path.read_bytes()
        except OSError:
            continue
        if looks_binary(path, data[:8192]):
            continue
        for number, line in enumerate(data.decode("utf-8", "replace").split("\n"), 1):
            line = line.rstrip("\r")
            if regex.search(line):
                out.append((rel, number, line))
    return out


def make_spec(tools: FileTools) -> ToolSpec:
    def handler(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        pattern, include = args["pattern"], args.get("include") or None
        target, target_rel = tools.confined.resolve(args.get("path") or ".", directory=True)
        if not target.exists():
            raise ToolError(f"{target_rel} does not exist")
        rg = find_rg()
        if rg is not None:
            raw = _rg(rg, tools, ctx, pattern, target, include)
            engine = "ripgrep"
        else:
            single = target_rel if target.is_file() else None
            raw = _python(tools, ctx, pattern, "." if single else target_rel, single, include)
            engine = "python"
        matches = []
        mtimes: dict[str, float] = {}
        for rel, number, text in raw:
            if rel not in mtimes:
                try:
                    tools.confined.resolve(rel)
                    mtimes[rel] = (tools.confined.root / rel).stat().st_mtime
                except (ToolError, OSError):
                    mtimes[rel] = -1.0
            if mtimes[rel] >= 0:
                matches.append((rel, number, text))
        matches.sort(key=lambda m: (-mtimes[m[0]], m[0], m[1]))
        total = len(matches)
        shown = matches[:LIMIT]
        if not shown:
            return {"output": "No files found", "matches": 0, "truncated": False, "engine": engine,
                    "spilled_to": None}
        lines = [f"Found {total} matches" + (f" (showing the first {LIMIT})" if total > LIMIT else "")]
        current = None
        for rel, number, text in shown:
            if rel != current:
                if current is not None:
                    lines.append("")
                lines.append(f"{rel}:")
                current = rel
            if len(text) > MAX_LINE:
                text = text[:MAX_LINE] + "..."
            lines.append(f"  Line {number}: {text}")
        if total > LIMIT:
            lines += ["", (f"(Results are truncated: {total - LIMIT} more matches. Use a more specific path, "
                           "pattern or include.)")]
        out = truncate_output("\n".join(lines), tools.state.scratch, ctx.run_id, "grep")
        return {"output": out["text"], "matches": total, "truncated": total > LIMIT or out["truncated"],
                "engine": engine, "spilled_to": out["spilled_to"]}

    return ToolSpec(
        name="fs.grep", group="fs", tier="T0",
        description=("Search file contents with a regular expression (ripgrep syntax when ripgrep is installed, "
                     "else Python's). path: a folder or file (default: the root). include: a glob for the files "
                     "to search ('*.py', 'src/**/*.ts'). Shows at most 100 matching lines, newest files first."),
        input_schema={"type": "object", "additionalProperties": False, "required": ["pattern"], "properties": {
            "pattern": {"type": "string", "minLength": 1, "maxLength": 1000},
            "path": {"type": "string", "maxLength": 2048},
            "include": {"type": "string", "maxLength": 256}}},
        handler=handler,
        hints=Hints(read_only=True, destructive=False, idempotent=True, open_world=False),
    )

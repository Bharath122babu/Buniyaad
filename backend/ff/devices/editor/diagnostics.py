"""Diagnostics for one workspace file: a language server when one is installed, else a syntax check.

Language servers are found on PATH in SOVEREIGN's order (``sovereign.language.SERVERS``: pyright-langserver
or pylsp for Python, typescript-language-server for TypeScript and JavaScript, clangd, rust-analyzer,
gopls) and driven through SOVEREIGN's stdio LSP client, which starts the server for the request and stops
it afterwards. Without a server, or when the server fails, a checker that runs none of the file's code is
used: Python ``compile`` (parse and compile only), ``node --check`` for JavaScript, ``json`` and ``tomllib``.
The result always names the method, so a clean result from a syntax check is never mistaken for a type check.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import tomllib
from pathlib import Path
from typing import Any

from ff.tools.spec import ToolError
from sovereign.language import SERVERS, language_operation
from sovereign.runtime import RuntimeFault
from sovereign.workspace import Workspace

_SEVERITY = {1: "error", 2: "warning", 3: "info", 4: "hint"}
MAX_ITEMS = 100


def language_server(suffix: str) -> tuple[str, list[str]] | None:
    """(server name, argv) of the first installed language server for a file suffix, or None."""
    for executable, args, _lang in SERVERS.get(suffix.lower(), []):
        found = shutil.which(executable)
        if found:
            return executable, [found, *args]
    return None


def _item(line: int, col: int, severity: str, message: str, source: str) -> dict[str, Any]:
    return {"line": line, "col": col, "severity": severity, "message": message.strip()[:1000], "source": source}


def _lsp_items(raw: list[dict[str, Any]], source: str) -> list[dict[str, Any]]:
    out = []
    for d in raw:
        start = d.get("range", {}).get("start", {})
        out.append(_item(int(start.get("line", 0)) + 1, int(start.get("character", 0)) + 1,
                         _SEVERITY.get(d.get("severity", 1), "error"), str(d.get("message", "")),
                         str(d.get("source") or source)))
    return out


def _python(path: Path, rel: str) -> list[dict[str, Any]]:
    source = path.read_bytes()
    try:
        compile(source, rel, "exec", dont_inherit=True)
    except SyntaxError as e:
        return [_item(e.lineno or 1, e.offset or 1, "error", f"{type(e).__name__}: {e.msg}", "python")]
    except ValueError as e:   # e.g. null bytes in the source
        return [_item(1, 1, "error", str(e), "python")]
    return []


def _node(path: Path, root: Path, timeout: int) -> list[dict[str, Any]] | None:
    node = shutil.which("node")
    if node is None:
        return None
    try:
        done = subprocess.run([node, "--check", str(path)], cwd=root, capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL, check=False,
                              env={"PATH": os.environ.get("PATH", "")})
    except subprocess.TimeoutExpired:
        return [_item(1, 1, "warning", "node --check timed out", "node")]
    if done.returncode == 0:
        return []
    err = done.stderr
    line = re.search(r":(\d+)\s*$", err.splitlines()[0]) if err.strip() else None
    message = next((x for x in err.splitlines() if re.match(r"\w*Error:", x)), err.strip()[:500])
    return [_item(int(line.group(1)) if line else 1, 1, "error", message, "node")]


def _syntax(path: Path, rel: str, root: Path, timeout: int) -> tuple[str, list[dict[str, Any]]]:
    suffix = path.suffix.lower()
    if suffix in (".py", ".pyw"):
        return "python compile", _python(path, rel)
    if suffix in (".js", ".mjs", ".cjs"):
        items = _node(path, root, timeout)
        return ("node --check", items) if items is not None else ("none", [])
    if suffix == ".json":
        try:
            json.loads(path.read_text(encoding="utf-8-sig"))
            return "json", []
        except json.JSONDecodeError as e:
            return "json", [_item(e.lineno, e.colno, "error", e.msg, "json")]
        except UnicodeDecodeError as e:
            return "json", [_item(1, 1, "error", str(e), "json")]
    if suffix == ".toml":
        try:
            tomllib.loads(path.read_text(encoding="utf-8-sig"))
            return "toml", []
        except tomllib.TOMLDecodeError as e:
            return "toml", [_item(getattr(e, "lineno", 1) or 1, getattr(e, "colno", 1) or 1, "error", str(e), "toml")]
        except UnicodeDecodeError as e:
            return "toml", [_item(1, 1, "error", str(e), "toml")]
    return "none", []


def diagnostics(root: str | Path, rel: str, cancel: threading.Event | None = None, *, timeout: int = 25,
                use_lsp: bool = True) -> dict[str, Any]:
    """{"path", "method", "items": [{line, col, severity, message, source}], "error_count", "warning_count"}.

    ``method`` is "lsp:<server>", "python compile", "node --check", "json", "toml" or "none" (no checker for
    this file type); ``lsp_error`` says why a language server's answer was not used."""
    workspace = Workspace(root)
    try:
        path = workspace.path(rel)
    except RuntimeFault as e:
        raise ToolError(f"{rel}: {e}") from None
    if not path.is_file():
        raise ToolError(f"File not found: {rel}")
    rel = path.relative_to(workspace.root).as_posix()
    cancel = cancel if cancel is not None else threading.Event()
    timeout = max(1, min(int(timeout), 60))
    result: dict[str, Any] = {"path": rel}
    server = language_server(path.suffix) if use_lsp else None
    items: list[dict[str, Any]] | None = None
    if server is not None:
        name, argv = server
        try:
            answer = language_operation(workspace, cancel, rel, "diagnostics", timeout, argv=argv)
            items = _lsp_items(answer.get("items", []), name)
            result["method"] = f"lsp:{name}"
            if answer.get("truncated"):
                result["truncated"] = True
        except (RuntimeFault, OSError, ValueError, UnicodeError) as e:
            result["lsp_error"] = f"{name}: {e}"
    if items is None:
        result["method"], items = _syntax(path, rel, workspace.root, timeout)
        if result["method"] == "none":
            result["note"] = (f"no language server or syntax checker is available for {path.suffix or 'this file'}"
                              "; nothing was checked")
    result["items"] = items[:MAX_ITEMS]
    result["error_count"] = sum(1 for i in items if i["severity"] == "error")
    result["warning_count"] = sum(1 for i in items if i["severity"] == "warning")
    return result

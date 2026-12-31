"""A long-lived stdio Language Server Protocol client, and a pool of servers per workspace.

SOVEREIGN's client (``sovereign.language``) starts a server for one request and asks only for symbols or
diagnostics. The v1.01 editor features (go to definition, references, hover, rename, formatting, code actions)
need any request, and they are much cheaper on a server that stays up: a type checker like pyright indexes the
workspace once and answers later requests in milliseconds. So this client keeps each server running for the
workspace, re-syncs a file before every request (``didOpen`` once, then ``didChange`` with the full text when
the file on disk changed), and is closed after ``idle_seconds`` without use or by :meth:`LanguageServers.close_all`.

Server-to-client requests are answered while the caller waits for its own response: configuration (empty),
capability registration and progress tokens (accepted), workspace folders (the root), and ``workspace/applyEdit``
(through the ``on_apply_edit`` callback, which applies the edit through the file tools and answers truthfully).
Anything else is answered "method not found". The server gets a minimal environment (PATH, HOME, LANG, TMPDIR and
the virtual-environment variables a Python server uses to find the project's interpreter), never this app's keys.

Positions: tools speak 1-based lines and columns in characters; LSP speaks 0-based lines and UTF-16 code units.
:func:`to_lsp` and :func:`from_lsp` convert using the file's own text.
"""
from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from ff.tools.spec import ToolError
from sovereign.host import terminate_tree

from .diagnostics import language_server

INIT_TIMEOUT = 60
REQUEST_TIMEOUT = 30
MAX_MESSAGE = 20_000_000
LANGUAGE_IDS = {".py": "python", ".pyi": "python", ".ts": "typescript", ".tsx": "typescriptreact",
                ".js": "javascript", ".jsx": "javascriptreact", ".mjs": "javascript", ".cjs": "javascript",
                ".c": "c", ".h": "c", ".cpp": "cpp", ".hpp": "cpp", ".rs": "rust", ".go": "go"}
SERVER_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "VIRTUAL_ENV", "CONDA_PREFIX", "PYTHONPATH",
              "XDG_CACHE_HOME", "SYSTEMROOT", "APPDATA", "LOCALAPPDATA", "USERPROFILE")
_LINE_BREAK = re.compile(r"\r\n|\r|\n")


class LspError(ToolError):
    """The language server failed, refused, or is missing."""


# -- positions -------------------------------------------------------------------------------------------
def line_starts(text: str) -> list[int]:
    starts = [0]
    for m in _LINE_BREAK.finditer(text):
        starts.append(m.end())
    return starts


def _line(text: str, starts: list[int], line: int) -> str:
    if line >= len(starts):
        return ""
    end = starts[line + 1] if line + 1 < len(starts) else len(text)
    return _LINE_BREAK.sub("", text[starts[line]:end])


def utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def to_lsp(text: str, line: int, col: int) -> dict[str, int]:
    """1-based (line, column in characters) -> LSP position (0-based line, UTF-16 character)."""
    starts = line_starts(text)
    if not 1 <= line <= len(starts):
        raise ToolError(f"line {line} is outside the file (it has {len(starts)} lines)")
    content = _line(text, starts, line - 1)
    if not 1 <= col <= len(content) + 1:
        raise ToolError(f"column {col} is outside line {line} (it has {len(content)} characters)")
    return {"line": line - 1, "character": utf16_len(content[:col - 1])}


def from_lsp(text: str | None, pos: Mapping[str, Any]) -> tuple[int, int]:
    """LSP position -> 1-based (line, column in characters); without the text, the UTF-16 offset is used."""
    line, char = int(pos.get("line", 0)), int(pos.get("character", 0))
    if text is None:
        return line + 1, char + 1
    content = _line(text, line_starts(text), line)
    units = 0
    for i, ch in enumerate(content):
        if units >= char:
            return line + 1, i + 1
        units += 2 if ord(ch) > 0xFFFF else 1
    return line + 1, len(content) + 1


def offset_of(text: str, starts: list[int], pos: Mapping[str, Any]) -> int:
    """Index into ``text`` of an LSP position (clamped to the line's end, as the protocol says)."""
    line = int(pos.get("line", 0))
    if line >= len(starts):
        return len(text)
    content = _line(text, starts, line)
    units, index = int(pos.get("character", 0)), 0
    for ch in content:
        if units <= 0:
            break
        units -= 2 if ord(ch) > 0xFFFF else 1
        index += 1
    return starts[line] + index


def uri_to_path(uri: str) -> Path | None:
    parts = urlsplit(uri)
    if parts.scheme != "file":
        return None
    raw = unquote(parts.path)
    if os.name == "nt" and re.match(r"^/[A-Za-z]:", raw):
        raw = raw[1:]
    return Path(raw)


# -- the client ------------------------------------------------------------------------------------------
class LspClient:
    def __init__(self, argv: list[str], root: Path, *, name: str | None = None,
                 on_apply_edit: Callable[[dict[str, Any]], dict[str, Any]] | None = None):
        self.argv = argv
        self.root = root
        self.name = name or Path(argv[0]).name
        self.on_apply_edit = on_apply_edit
        self.capabilities: dict[str, Any] = {}
        self.diagnostics: dict[str, list[dict[str, Any]]] = {}
        self.lock = threading.RLock()
        self.last_used = time.monotonic()
        self._docs: dict[str, tuple[int, str]] = {}      # uri -> (version, text last sent)
        self._inbox: queue.Queue[Any] = queue.Queue()
        self._seq = 0
        self._write_lock = threading.Lock()
        env = {k: os.environ[k] for k in SERVER_ENV if k in os.environ}
        try:
            self.proc = subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, start_new_session=os.name != "nt")
        except OSError as e:
            raise LspError(f"could not start the language server {self.name}: {e.strerror or e}") from None
        self._reader = threading.Thread(target=self._read, name=f"lsp-{self.name}", daemon=True)
        self._reader.start()

    # -- wire ------------------------------------------------------------------------------------------
    def _read(self) -> None:
        out = self.proc.stdout
        try:
            while True:
                headers: dict[str, str] = {}
                while True:
                    line = out.readline(8192)
                    if not line:
                        raise EOFError("the language server exited")
                    if line in (b"\r\n", b"\n"):
                        break
                    key, _, value = line.decode("ascii", "replace").partition(":")
                    headers[key.strip().lower()] = value.strip()
                size = int(headers.get("content-length", "0"))
                if not 0 < size <= MAX_MESSAGE:
                    raise ValueError(f"bad LSP message size {size}")
                body = out.read(size)
                if len(body) != size:
                    raise EOFError("the language server closed its output mid-message")
                self._inbox.put(json.loads(body))
        except Exception as e:   # noqa: BLE001 - every failure ends the session; the caller sees why
            self._inbox.put(e)

    def _send(self, message: dict[str, Any]) -> None:
        raw = json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False).encode("utf-8")
        with self._write_lock:
            try:
                self.proc.stdin.write(f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw)
                self.proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                raise LspError(f"the language server {self.name} has stopped") from None

    def alive(self) -> bool:
        return self.proc.poll() is None

    def notify(self, method: str, params: Any) -> None:
        self._send({"method": method, "params": params})

    def _answer_server(self, msg: dict[str, Any]) -> None:
        method, ident, params = msg["method"], msg["id"], msg.get("params") or {}
        if method == "workspace/configuration":
            self._send({"id": ident, "result": [None] * len(params.get("items", []))})
        elif method in ("client/registerCapability", "client/unregisterCapability", "window/workDoneProgress/create",
                        "window/showMessageRequest"):
            self._send({"id": ident, "result": None})
        elif method == "workspace/workspaceFolders":
            self._send({"id": ident, "result": [{"uri": self.root.as_uri(), "name": self.root.name}]})
        elif method == "workspace/applyEdit":
            if self.on_apply_edit is None:
                self._send({"id": ident, "result": {"applied": False, "failureReason": "edits are not accepted here"}})
                return
            try:
                result = self.on_apply_edit(params.get("edit") or {})
                self._send({"id": ident, "result": {"applied": True, **({"note": result.get("output")}
                                                                        if result.get("output") else {})}})
            except ToolError as e:
                self._send({"id": ident, "result": {"applied": False, "failureReason": str(e)[:500]}})
        else:
            self._send({"id": ident, "error": {"code": -32601, "message": f"{method} is not supported"}})

    def _handle(self, msg: Any) -> dict[str, Any] | None:
        """Process one incoming message; return it when it is a response."""
        if isinstance(msg, Exception):
            raise LspError(f"the language server {self.name} stopped: {msg}")
        if "method" in msg and "id" in msg:
            self._answer_server(msg)
            return None
        if msg.get("method") == "textDocument/publishDiagnostics":
            params = msg.get("params") or {}
            self.diagnostics[params.get("uri", "")] = params.get("diagnostics") or []
            return None
        if "id" in msg and "method" not in msg:
            return msg
        return None

    def pump(self, seconds: float = 0.0) -> None:
        """Handle what the server has sent (notifications, its own requests) for up to ``seconds``."""
        deadline = time.monotonic() + seconds
        while True:
            try:
                msg = self._inbox.get(timeout=max(0.0, deadline - time.monotonic()) or 0.001)
            except queue.Empty:
                return
            self._handle(msg)
            if time.monotonic() >= deadline and self._inbox.empty():
                return

    def request(self, method: str, params: Any, *, timeout: float = REQUEST_TIMEOUT,
                cancel: threading.Event | None = None) -> Any:
        with self.lock:
            self._seq += 1
            ident = self._seq
            self._send({"id": ident, "method": method, "params": params})
            deadline = time.monotonic() + timeout
            while True:
                if cancel is not None and cancel.is_set():
                    self.notify("$/cancelRequest", {"id": ident})
                    raise LspError(f"{method} was cancelled")
                left = deadline - time.monotonic()
                if left <= 0:
                    self.notify("$/cancelRequest", {"id": ident})
                    raise LspError(f"the language server {self.name} did not answer {method} within {timeout:g} s")
                try:
                    msg = self._inbox.get(timeout=min(0.2, left))
                except queue.Empty:
                    continue
                response = self._handle(msg)
                if response is None or response.get("id") != ident:
                    continue
                self.last_used = time.monotonic()
                if "error" in response:
                    err = response["error"] or {}
                    raise LspError(f"{self.name} refused {method}: {str(err.get('message', err))[:500]}")
                return response.get("result")

    # -- lifecycle -------------------------------------------------------------------------------------
    def initialize(self, timeout: float = INIT_TIMEOUT) -> None:
        caps = {
            "general": {"positionEncodings": ["utf-16"]},
            "workspace": {"configuration": True, "workspaceFolders": True, "applyEdit": True, "symbol": {},
                          "workspaceEdit": {"documentChanges": True, "resourceOperations": []},
                          "executeCommand": {}},
            "textDocument": {
                "synchronization": {"didSave": False}, "definition": {"linkSupport": True},
                "references": {}, "hover": {"contentFormat": ["markdown", "plaintext"]},
                "documentSymbol": {"hierarchicalDocumentSymbolSupport": True},
                "rename": {"prepareSupport": True}, "formatting": {},
                "codeAction": {"codeActionLiteralSupport": {"codeActionKind": {"valueSet": [
                    "", "quickfix", "refactor", "refactor.extract", "refactor.inline", "refactor.rewrite", "source",
                    "source.organizeImports", "source.fixAll"]}}, "resolveSupport": {"properties": ["edit"]},
                    "dataSupport": True, "isPreferredSupport": True},
                "publishDiagnostics": {"relatedInformation": False}, "diagnostic": {}},
        }
        result = self.request("initialize", {
            "processId": os.getpid(), "rootUri": self.root.as_uri(), "rootPath": str(self.root),
            "workspaceFolders": [{"uri": self.root.as_uri(), "name": self.root.name}], "capabilities": caps,
            "clientInfo": {"name": "founders-factory", "version": "1.01"}}, timeout=timeout) or {}
        self.capabilities = result.get("capabilities") or {}
        self.notify("initialized", {})

    def supports(self, capability: str) -> bool:
        value = self.capabilities.get(capability)
        return bool(value) or value == {}

    def sync(self, path: Path, text: str) -> str:
        """Make the server's copy of ``path`` equal ``text``; returns the document's URI."""
        uri = path.as_uri()
        with self.lock:
            known = self._docs.get(uri)
            if known is None:
                lang = LANGUAGE_IDS.get(path.suffix.lower(), "plaintext")
                self.notify("textDocument/didOpen", {"textDocument": {"uri": uri, "languageId": lang, "version": 1,
                                                                      "text": text}})
                self._docs[uri] = (1, text)
            elif known[1] != text:
                version = known[0] + 1
                self.notify("textDocument/didChange", {"textDocument": {"uri": uri, "version": version},
                                                       "contentChanges": [{"text": text}]})
                self._docs[uri] = (version, text)
        return uri

    def synced_text(self, uri: str) -> str | None:
        known = self._docs.get(uri)
        return known[1] if known else None

    def close(self) -> None:
        if self.alive():
            try:
                self.request("shutdown", None, timeout=3)
                self.notify("exit", None)
                self.proc.wait(timeout=2)
            except (LspError, subprocess.TimeoutExpired):
                pass
        terminate_tree(self.proc)
        for stream in (self.proc.stdin, self.proc.stdout):
            try:
                stream.close()
            except (OSError, ValueError):
                pass
        self._reader.join(timeout=2)


class LanguageServers:
    """One running server per server program for a workspace, started on first use."""

    def __init__(self, root: Path, *, servers: Mapping[str, list[str]] | None = None, idle_seconds: float = 600,
                 on_apply_edit: Callable[[dict[str, Any]], dict[str, Any]] | None = None):
        self.root = root
        self.overrides = {k.lower(): list(v) for k, v in (servers or {}).items()}
        self.idle_seconds = idle_seconds
        self.on_apply_edit = on_apply_edit
        self._clients: dict[str, LspClient] = {}
        self._lock = threading.Lock()

    def server_for(self, suffix: str) -> tuple[str, list[str]] | None:
        argv = self.overrides.get(suffix.lower())
        if argv:
            return Path(argv[0]).name, argv
        return language_server(suffix)

    def client(self, suffix: str) -> LspClient:
        found = self.server_for(suffix)
        if found is None:
            raise LspError(f"no language server is installed for {suffix or 'this file type'} files (for Python: "
                           "pyright-langserver or pylsp; for TS/JS: typescript-language-server), so this editor "
                           "feature is not available; nothing was changed")
        name, argv = found
        key = " ".join(argv)
        stale: list[LspClient] = []
        with self._lock:
            now = time.monotonic()
            for k, c in list(self._clients.items()):
                if k != key and now - c.last_used > self.idle_seconds:
                    stale.append(self._clients.pop(k))
            client = self._clients.get(key)
            if client is not None and not client.alive():
                stale.append(self._clients.pop(key))
                client = None
            if client is None:
                client = LspClient(argv, self.root, name=name, on_apply_edit=self.on_apply_edit)
                try:
                    client.initialize()
                except LspError:
                    client.close()
                    raise
                self._clients[key] = client
        for c in stale:
            c.close()
        return client

    def synced_text(self, uri: str) -> str | None:
        """The text of ``uri`` as a running server last received it, or None when none has it open."""
        with self._lock:
            clients = list(self._clients.values())
        for c in clients:
            text = c.synced_text(uri)
            if text is not None:
                return text
        return None

    def close_all(self) -> None:
        with self._lock:
            clients, self._clients = list(self._clients.values()), {}
        for c in clients:
            c.close()

"""The VS Code language features, through a language server: definition, references, hover, rename, document and
workspace symbols, formatting, code actions, and running a VS Code task.

Usage::

    lang = LanguageTools(root, files, terminals=session_manager)   # files: the run's FileTools
    tools = lang.specs()
    ...
    lang.close()                                                    # stops the language servers

Reads are T0. ``editor.rename``, ``editor.format`` and ``editor.apply_code_action`` are T1: the server's
workspace edit is applied through :mod:`.edits` (workspace guard, freshness checks, all or nothing, before-
snapshots); each takes ``dry_run`` to see the diff first. ``editor.run_task`` is T1 (see :mod:`.tasks`).

When no language server is installed for the file type, or the server does not offer the feature (pyright, for
one, does not format), the call fails with a ToolError saying exactly that; nothing is guessed. Servers are
found as for diagnostics (pyright-langserver or pylsp, typescript-language-server, clangd, rust-analyzer,
gopls), or from ``servers`` ({".py": ["pylsp"]}) / ``FF_LSP_<EXT>`` (e.g. ``FF_LSP_PY="pylsp"``).
"""
from __future__ import annotations

import os
import shlex
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ff.devices.terminal import SessionManager
from ff.tools.fs import FileTools
from ff.tools.spec import Hints, ToolContext, ToolError, ToolSpec

from .edits import EditApplier, path_text
from .lsp import LanguageServers, LspClient, LspError, from_lsp, to_lsp, uri_to_path
from .tasks import DEFAULT_TIMEOUT as TASK_TIMEOUT
from .tasks import MAX_TIMEOUT as TASK_MAX_TIMEOUT
from .tasks import TaskRunner

MAX_LOCATIONS = 200
MAX_SYMBOLS = 500
HOVER_CHARS = 4000
DIAGNOSTICS_WAIT = 3.0
SYMBOL_KINDS = {1: "file", 2: "module", 3: "namespace", 4: "package", 5: "class", 6: "method", 7: "property",
                8: "field", 9: "constructor", 10: "enum", 11: "interface", 12: "function", 13: "variable",
                14: "constant", 15: "string", 16: "number", 17: "boolean", 18: "array", 19: "object", 20: "key",
                21: "null", 22: "enum_member", 23: "struct", 24: "event", 25: "operator", 26: "type_parameter"}
READ = Hints(read_only=True, destructive=False, idempotent=True, open_world=False)
WRITE = Hints(read_only=False, destructive=False, idempotent=False, open_world=False)


def servers_from_env(env: Mapping[str, str] | None = None) -> dict[str, list[str]]:
    """{".py": ["pylsp"]} from FF_LSP_PY="pylsp", FF_LSP_TS=..., one variable per file extension."""
    e = os.environ if env is None else env
    out = {}
    for key, value in e.items():
        if key.startswith("FF_LSP_") and value.strip():
            out["." + key[len("FF_LSP_"):].lower()] = shlex.split(value, posix=os.name != "nt")
    return out


def _hover_text(contents: Any) -> str:
    if isinstance(contents, str):
        return contents
    if isinstance(contents, dict):
        value = contents.get("value", "")
        lang = contents.get("language")
        return f"```{lang}\n{value}\n```" if lang else str(value)
    if isinstance(contents, list):
        return "\n\n".join(_hover_text(c) for c in contents)
    return ""


class LanguageTools:
    def __init__(self, root: str | Path, files: FileTools, *, terminals: SessionManager | None = None,
                 servers: Mapping[str, list[str]] | None = None, idle_seconds: float = 600):
        self.files = files
        self.root = files.confined.root
        if Path(root).resolve() != self.root:
            raise ValueError("the language tools and the file tools must share one workspace root")
        self.servers = LanguageServers(self.root, servers={**servers_from_env(), **(servers or {})},
                                       idle_seconds=idle_seconds, on_apply_edit=self._apply_from_server)
        self.tasks = TaskRunner(self.root, terminals) if terminals is not None else None
        self._ctx: ToolContext | None = None     # the call a server's workspace/applyEdit belongs to
        self._applied: list[dict[str, Any]] = []

    def close(self) -> None:
        self.servers.close_all()

    # -- helpers ---------------------------------------------------------------------------------------
    def _open(self, raw: str) -> tuple[LspClient, Path, str, str, str]:
        path, rel, text = path_text(self.files, raw)
        client = self.servers.client(path.suffix)
        uri = client.sync(path, text)
        return client, path, rel, text, uri

    def _need(self, client: LspClient, capability: str, feature: str) -> None:
        if not client.supports(capability):
            raise ToolError(f"the language server {client.name} does not offer {feature} for this file type; "
                            "nothing was changed")

    def _location(self, item: dict[str, Any]) -> dict[str, Any] | None:
        uri = item.get("targetUri") or item.get("uri")
        rng = item.get("targetSelectionRange") or item.get("range") or {}
        if not uri:
            return None
        path = uri_to_path(uri)
        rel, text = None, None
        if path is not None:
            try:
                rel_raw = path.resolve().relative_to(self.root).as_posix()
                full, rel = self.files.confined.resolve(rel_raw)
                text = full.read_text(encoding="utf-8", errors="replace") if full.is_file() else None
            except (ValueError, ToolError, OSError):
                rel = None
        line, col = from_lsp(text, rng.get("start", {}))
        end_line, end_col = from_lsp(text, rng.get("end", {}))
        out: dict[str, Any] = {"path": rel or (str(path) if path else uri), "line": line, "col": col,
                               "end_line": end_line, "end_col": end_col, "external": rel is None}
        if text is not None:
            lines = text.splitlines()
            if 0 < line <= len(lines):
                out["preview"] = lines[line - 1].strip()[:200]
        return out

    def _apply_from_server(self, edit: dict[str, Any]) -> dict[str, Any]:
        """workspace/applyEdit from the server while a command runs: applied through the same rules."""
        if self._ctx is None:
            raise ToolError("no editor call is waiting for this edit")
        result = self._applier().apply(self._ctx, edit)
        self._applied.append(result)
        return result

    def _applier(self) -> EditApplier:
        return EditApplier(self.files, self.servers.synced_text)

    def _resync(self, client: LspClient, rels: list[str]) -> None:
        for rel in rels:
            path = self.root / rel
            if path.is_file():
                client.sync(path, path.read_text(encoding="utf-8", errors="replace"))

    # -- reads -----------------------------------------------------------------------------------------
    def definition(self, ctx: ToolContext, raw: str, line: int, col: int) -> dict[str, Any]:
        client, _, rel, text, uri = self._open(raw)
        self._need(client, "definitionProvider", "go to definition")
        result = client.request("textDocument/definition", {"textDocument": {"uri": uri},
                                                            "position": to_lsp(text, line, col)}, cancel=ctx.cancel)
        items = result if isinstance(result, list) else ([result] if result else [])
        locations = [loc for loc in (self._location(i) for i in items) if loc]
        return {"path": rel, "line": line, "col": col, "server": client.name, "definitions": locations,
                "note": "" if locations else "the server found no definition at this position"}

    def references(self, ctx: ToolContext, raw: str, line: int, col: int,
                   include_declaration: bool = True) -> dict[str, Any]:
        client, _, rel, text, uri = self._open(raw)
        self._need(client, "referencesProvider", "find references")
        result = client.request("textDocument/references", {
            "textDocument": {"uri": uri}, "position": to_lsp(text, line, col),
            "context": {"includeDeclaration": include_declaration}}, cancel=ctx.cancel) or []
        locations = [loc for loc in (self._location(i) for i in result) if loc]
        locations.sort(key=lambda x: (x["external"], x["path"], x["line"], x["col"]))
        return {"path": rel, "line": line, "col": col, "server": client.name, "count": len(locations),
                "files": len({x["path"] for x in locations}), "references": locations[:MAX_LOCATIONS],
                "truncated": len(locations) > MAX_LOCATIONS}

    def hover(self, ctx: ToolContext, raw: str, line: int, col: int) -> dict[str, Any]:
        client, _, rel, text, uri = self._open(raw)
        self._need(client, "hoverProvider", "hover information")
        result = client.request("textDocument/hover", {"textDocument": {"uri": uri},
                                                       "position": to_lsp(text, line, col)}, cancel=ctx.cancel)
        if not result:
            return {"path": rel, "line": line, "col": col, "server": client.name, "text": "",
                    "note": "nothing to show at this position"}
        body = _hover_text(result.get("contents")).strip()
        return {"path": rel, "line": line, "col": col, "server": client.name, "text": body[:HOVER_CHARS],
                "truncated": len(body) > HOVER_CHARS}

    def document_symbols(self, ctx: ToolContext, raw: str) -> dict[str, Any]:
        client, _, rel, text, uri = self._open(raw)
        self._need(client, "documentSymbolProvider", "document symbols")
        result = client.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}},
                                cancel=ctx.cancel) or []
        flat: list[dict[str, Any]] = []

        def walk(items: list[dict[str, Any]], depth: int, container: str | None) -> None:
            for s in items:
                if len(flat) >= MAX_SYMBOLS:
                    return
                rng = s.get("selectionRange") or s.get("range") or (s.get("location") or {}).get("range") or {}
                full = s.get("range") or (s.get("location") or {}).get("range") or rng
                line, col = from_lsp(text, rng.get("start", {}))
                end_line, _ = from_lsp(text, full.get("end", {}))
                flat.append({"name": s.get("name"), "kind": SYMBOL_KINDS.get(s.get("kind"), str(s.get("kind"))),
                             "detail": (s.get("detail") or "")[:200], "line": line, "col": col,
                             "end_line": end_line, "depth": depth,
                             "container": container or s.get("containerName") or None})
                walk(s.get("children") or [], depth + 1, s.get("name"))
        walk(result, 0, None)
        return {"path": rel, "server": client.name, "symbols": flat, "truncated": len(flat) >= MAX_SYMBOLS}

    def workspace_symbols(self, ctx: ToolContext, query: str, *, suffix: str = ".py",
                          include_external: bool = False, limit: int = 100) -> dict[str, Any]:
        client = self.servers.client(suffix)
        self._need(client, "workspaceSymbolProvider", "workspace symbol search")
        result = client.request("workspace/symbol", {"query": query}, cancel=ctx.cancel) or []
        out = []
        for s in result:
            loc = self._location(s.get("location") or {})
            if loc is None or (loc["external"] and not include_external):
                continue
            out.append({"name": s.get("name"), "kind": SYMBOL_KINDS.get(s.get("kind"), str(s.get("kind"))),
                        "container": s.get("containerName") or None, "path": loc["path"], "line": loc["line"],
                        "col": loc["col"], "external": loc["external"]})
        out.sort(key=lambda x: (x["external"], x["name"] != query, x["path"], x["line"]))
        return {"query": query, "server": client.name, "symbols": out[:limit], "count": len(out),
                "truncated": len(out) > limit}

    # -- changes ---------------------------------------------------------------------------------------
    def rename(self, ctx: ToolContext, raw: str, line: int, col: int, new_name: str,
               dry_run: bool = False) -> dict[str, Any]:
        client, _, rel, text, uri = self._open(raw)
        self._need(client, "renameProvider", "rename")
        position = to_lsp(text, line, col)
        provider = client.capabilities.get("renameProvider")
        if isinstance(provider, dict) and provider.get("prepareProvider"):
            ready = client.request("textDocument/prepareRename", {"textDocument": {"uri": uri}, "position": position},
                                   cancel=ctx.cancel)
            if not ready:
                raise ToolError(f"there is nothing to rename at {rel}:{line}:{col}")
        edit = client.request("textDocument/rename", {"textDocument": {"uri": uri}, "position": position,
                                                      "newName": new_name}, cancel=ctx.cancel)
        if not edit:
            raise ToolError(f"the language server made no rename edit at {rel}:{line}:{col}")
        result = self._applier().apply(ctx, edit, dry_run=dry_run)
        if result["applied"]:
            self._resync(client, [f["path"] for f in result["files"]])
        return {"path": rel, "new_name": new_name, "server": client.name, **result}

    def format(self, ctx: ToolContext, raw: str, *, dry_run: bool = False, tab_size: int = 4,
               insert_spaces: bool = True) -> dict[str, Any]:
        client, _, rel, _, uri = self._open(raw)
        self._need(client, "documentFormattingProvider", "document formatting")
        edits = client.request("textDocument/formatting", {
            "textDocument": {"uri": uri}, "options": {"tabSize": tab_size, "insertSpaces": insert_spaces,
                                                      "trimTrailingWhitespace": True, "insertFinalNewline": True}},
            cancel=ctx.cancel) or []
        result = self._applier().apply(ctx, {"changes": {uri: edits}}, dry_run=dry_run)
        if result["applied"]:
            self._resync(client, [rel])
        return {"path": rel, "server": client.name, **result}

    def _actions(self, ctx: ToolContext, raw: str, line: int, col: int, end_line: int | None, end_col: int | None,
                 only: list[str] | None) -> tuple[LspClient, str, str, list[dict[str, Any]]]:
        client, _, rel, text, uri = self._open(raw)
        self._need(client, "codeActionProvider", "code actions")
        start = to_lsp(text, line, col)
        end = to_lsp(text, end_line or line, end_col or col) if (end_line or end_col) else start
        deadline = time.monotonic() + DIAGNOSTICS_WAIT   # let the server publish this file's diagnostics first
        while uri not in client.diagnostics and time.monotonic() < deadline:
            client.pump(0.1)
        client.pump(0.0)
        lo, hi = (start["line"], start["character"]), (end["line"], end["character"])
        diags = [d for d in client.diagnostics.get(uri, [])
                 if (d["range"]["start"]["line"], d["range"]["start"]["character"]) <= hi
                 and (d["range"]["end"]["line"], d["range"]["end"]["character"]) >= lo]
        params: dict[str, Any] = {"textDocument": {"uri": uri}, "range": {"start": start, "end": end},
                                  "context": {"diagnostics": diags, "triggerKind": 1}}
        if only:
            params["context"]["only"] = only
        actions = client.request("textDocument/codeAction", params, cancel=ctx.cancel) or []
        return client, rel, uri, [a for a in actions if isinstance(a, dict)]

    @staticmethod
    def _describe(i: int, a: dict[str, Any]) -> dict[str, Any]:
        is_command = "command" in a and isinstance(a.get("command"), str)   # a bare Command, not a CodeAction
        return {"index": i, "title": a.get("title", ""), "kind": a.get("kind"), "preferred": bool(a.get("isPreferred")),
                "has_edit": bool(a.get("edit")), "has_command": is_command or bool(a.get("command")),
                "disabled": (a.get("disabled") or {}).get("reason"),
                "fixes": [d.get("message", "")[:200] for d in a.get("diagnostics") or []]}

    def code_actions(self, ctx: ToolContext, raw: str, line: int, col: int, end_line: int | None = None,
                     end_col: int | None = None, only: list[str] | None = None) -> dict[str, Any]:
        client, rel, _, actions = self._actions(ctx, raw, line, col, end_line, end_col, only)
        return {"path": rel, "line": line, "col": col, "server": client.name,
                "actions": [self._describe(i, a) for i, a in enumerate(actions)],
                "note": "" if actions else "the server offers no code action here"}

    def apply_code_action(self, ctx: ToolContext, raw: str, line: int, col: int, *, title: str | None = None,
                          index: int | None = None, end_line: int | None = None, end_col: int | None = None,
                          only: list[str] | None = None, dry_run: bool = False) -> dict[str, Any]:
        if title is None and index is None:
            raise ToolError("name the action by its title (or index) from editor.code_actions")
        client, rel, _, actions = self._actions(ctx, raw, line, col, end_line, end_col, only)
        chosen = None
        if title is not None:
            chosen = next((a for a in actions if a.get("title") == title), None)
        elif index is not None and 0 <= index < len(actions):
            chosen = actions[index]
        if chosen is None:
            titles = "; ".join(a.get("title", "") for a in actions[:15]) or "none"
            raise ToolError(f"no such code action here (the actions now are: {titles})")
        if (chosen.get("disabled") or {}).get("reason"):
            raise ToolError(f"the action is disabled: {chosen['disabled']['reason']}")
        provider = client.capabilities.get("codeActionProvider")
        if not chosen.get("edit") and isinstance(provider, dict) and provider.get("resolveProvider") \
                and "data" in chosen:
            chosen = client.request("codeAction/resolve", chosen, cancel=ctx.cancel) or chosen
        command = chosen if isinstance(chosen.get("command"), str) else chosen.get("command")
        edit = chosen.get("edit") if not isinstance(chosen.get("command"), str) else None
        if dry_run:
            if command and not edit:
                raise ToolError("this action runs a server command, which cannot be previewed; apply it without "
                                "dry_run to run it")
            preview = self._applier().apply(ctx, edit or {}, dry_run=True)
            return {"path": rel, "title": chosen.get("title"), "server": client.name, **preview}
        result: dict[str, Any] = {"applied": False, "files": [], "additions": 0, "deletions": 0}
        if edit:
            result = self._applier().apply(ctx, edit)
        if command:
            if not client.supports("executeCommandProvider"):
                raise ToolError(f"the action needs the server command {command.get('command')}, which "
                                f"{client.name} does not run")
            self._ctx, self._applied = ctx, []
            try:
                client.request("workspace/executeCommand", {"command": command.get("command"),
                                                            "arguments": command.get("arguments") or []},
                               cancel=ctx.cancel)
            finally:
                self._ctx = None
            for extra in self._applied:
                result["files"] += extra["files"]
                result["additions"] += extra["additions"]
                result["deletions"] += extra["deletions"]
                result["applied"] = result["applied"] or extra["applied"]
            result["command"] = command.get("command")
        changed = sorted({f["path"] for f in result["files"]})
        if changed:
            self._resync(client, changed)
        result["output"] = f"changed {len(changed)} file(s): {', '.join(changed)}" if changed else "no file changed"
        return {"path": rel, "title": chosen.get("title"), "server": client.name, **result}

    def run_task(self, ctx: ToolContext, label: str, timeout: int = TASK_TIMEOUT) -> dict[str, Any]:
        if self.tasks is None:
            raise ToolError("no terminal device is configured, so VS Code tasks cannot run here")
        return self.tasks.run(ctx, label, timeout)

    # -- tools -----------------------------------------------------------------------------------------
    def specs(self) -> list[ToolSpec]:
        path = {"type": "string", "minLength": 1, "maxLength": 2048}
        pos = {"path": path, "line": {"type": "integer", "minimum": 1, "description": "1-based line."},
               "col": {"type": "integer", "minimum": 1, "description": "1-based column, in characters."}}
        span = {"end_line": {"type": "integer", "minimum": 1}, "end_col": {"type": "integer", "minimum": 1},
                "only": {"type": "array", "maxItems": 10, "items": {"type": "string", "maxLength": 60},
                         "description": "Action kinds, e.g. quickfix, refactor, source.organizeImports."}}
        req = ["path", "line", "col"]

        def obj(props: dict[str, Any], required: list[str]) -> dict[str, Any]:
            return {"type": "object", "additionalProperties": False, "required": required, "properties": props}

        file_lease = lambda a: (self.files.confined.resource_id(a.get("path")),)
        return [
            ToolSpec("editor.definition", "editor", "T0",
                     "Go to definition: where the symbol at path:line:col is defined (file, line, column and the "
                     "line's text), from the language server.",
                     obj(pos, req), lambda ctx, a: self.definition(ctx, a["path"], a["line"], a["col"]), READ),
            ToolSpec("editor.references", "editor", "T0",
                     "Find all references to the symbol at path:line:col across the workspace (at most 200 shown).",
                     obj({**pos, "include_declaration": {"type": "boolean"}}, req),
                     lambda ctx, a: self.references(ctx, a["path"], a["line"], a["col"],
                                                    a.get("include_declaration", True)), READ),
            ToolSpec("editor.hover", "editor", "T0",
                     "The type, signature and documentation of the symbol at path:line:col, as VS Code shows on hover.",
                     obj(pos, req), lambda ctx, a: self.hover(ctx, a["path"], a["line"], a["col"]), READ),
            ToolSpec("editor.document_symbols", "editor", "T0",
                     "The outline of one file: its classes, functions, methods and variables with kinds and lines.",
                     obj({"path": path}, ["path"]), lambda ctx, a: self.document_symbols(ctx, a["path"]), READ),
            ToolSpec("editor.workspace_symbols", "editor", "T0",
                     "Find symbols by name across the workspace (like VS Code's Go to Symbol in Workspace). "
                     "language picks the server by file extension (default .py).",
                     obj({"query": {"type": "string", "minLength": 1, "maxLength": 200},
                          "language": {"type": "string", "pattern": r"^\.[a-z0-9]{1,6}$"},
                          "include_external": {"type": "boolean"},
                          "limit": {"type": "integer", "minimum": 1, "maximum": 200}}, ["query"]),
                     lambda ctx, a: self.workspace_symbols(ctx, a["query"], suffix=a.get("language", ".py"),
                                                           include_external=a.get("include_external", False),
                                                           limit=a.get("limit", 100)), READ),
            ToolSpec("editor.rename", "editor", "T1",
                     "Rename the symbol at path:line:col everywhere it is used (the language server's rename, "
                     "applied to every file at once, all or nothing). dry_run shows the diff without writing.",
                     obj({**pos, "new_name": {"type": "string", "minLength": 1, "maxLength": 200},
                          "dry_run": {"type": "boolean"}}, [*req, "new_name"]),
                     lambda ctx, a: self.rename(ctx, a["path"], a["line"], a["col"], a["new_name"],
                                                a.get("dry_run", False)), WRITE, file_lease),
            ToolSpec("editor.format", "editor", "T1",
                     "Format a file with its language server's formatter (when the server has one). dry_run shows "
                     "the diff without writing.",
                     obj({"path": path, "dry_run": {"type": "boolean"},
                          "tab_size": {"type": "integer", "minimum": 1, "maximum": 8},
                          "insert_spaces": {"type": "boolean"}}, ["path"]),
                     lambda ctx, a: self.format(ctx, a["path"], dry_run=a.get("dry_run", False),
                                                tab_size=a.get("tab_size", 4),
                                                insert_spaces=a.get("insert_spaces", True)), WRITE, file_lease),
            ToolSpec("editor.code_actions", "editor", "T0",
                     "The quick fixes and refactorings the language server offers at path:line:col (or a range to "
                     "end_line:end_col), with the problems each fixes. Apply one with editor.apply_code_action.",
                     obj({**pos, **span}, req),
                     lambda ctx, a: self.code_actions(ctx, a["path"], a["line"], a["col"], a.get("end_line"),
                                                      a.get("end_col"), a.get("only")), READ),
            ToolSpec("editor.apply_code_action", "editor", "T1",
                     "Apply one code action at the same position, named by its exact title (or index) from "
                     "editor.code_actions. Its edits are applied all or nothing; dry_run shows the diff.",
                     obj({**pos, **span, "title": {"type": "string", "minLength": 1, "maxLength": 300},
                          "index": {"type": "integer", "minimum": 0, "maximum": 200},
                          "dry_run": {"type": "boolean"}}, req),
                     lambda ctx, a: self.apply_code_action(ctx, a["path"], a["line"], a["col"], title=a.get("title"),
                                                           index=a.get("index"), end_line=a.get("end_line"),
                                                           end_col=a.get("end_col"), only=a.get("only"),
                                                           dry_run=a.get("dry_run", False)), WRITE, file_lease),
            ToolSpec("editor.run_task", "editor", "T1",
                     "Run a task from the workspace's .vscode/tasks.json by its label (and the tasks it depends "
                     "on first) in a terminal, and return each step's exit code and the end of its output.",
                     obj({"label": {"type": "string", "minLength": 1, "maxLength": 200},
                          "timeout": {"type": "integer", "minimum": 1, "maximum": TASK_MAX_TIMEOUT}}, ["label"]),
                     lambda ctx, a: self.run_task(ctx, a["label"], a.get("timeout", TASK_TIMEOUT)),
                     Hints(read_only=False, destructive=False, idempotent=False, open_world=False),
                     ("tasks:workspace",)),
        ]


__all__ = ["LanguageTools", "LspError", "servers_from_env"]

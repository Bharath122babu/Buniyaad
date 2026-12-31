"""Applying an LSP WorkspaceEdit (rename, formatting, code actions) through the file tools' rules.

All or nothing, like ``fs.apply_patch``: every file the edit names must resolve inside the workspace under the
file tools' guard (no ``..``, dot-folders, secrets or symlinks), be UTF-8 text, and not have changed since the
language server computed the edit (its bytes must equal the text this client last sent the server, when the
client sent it one; and the run's read stamp, if any, must still match, as ``fs.edit`` checks). Overlapping
edits are refused. Only then is each file written (atomic write, permission bits kept), under the per-file locks
of the shared :class:`~ff.tools.fs.state.FileState`, with its before-snapshot recorded so ``editor.diff`` and
``code.diff`` show the change. If a write fails, the files already written are put back.

Resource operations (create, rename or delete a file) are not applied: the edit is refused with their list, so
the agent can do them with the file tools, whose rules and approvals cover such changes.
"""
from __future__ import annotations

import itertools
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ff.tools.fs import FileTools
from ff.tools.fs.state import sha256
from ff.tools.fs.textio import atomic_write, read_text, unified_diff
from ff.tools.spec import ToolContext, ToolError

from .lsp import line_starts, offset_of, uri_to_path

MAX_FILES = 200


def text_edits_of(edit: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """uri -> TextEdits, from ``changes`` or ``documentChanges``; resource operations raise ToolError."""
    out: dict[str, list[dict[str, Any]]] = {}
    resources = []
    for change in edit.get("documentChanges") or []:
        if "kind" in change:
            target = change.get("uri") or change.get("newUri") or ""
            resources.append(f"{change['kind']} {target}")
            continue
        uri = (change.get("textDocument") or {}).get("uri", "")
        out.setdefault(uri, []).extend(change.get("edits") or [])
    if resources:
        raise ToolError("the edit also creates, renames or deletes files, which is not applied here: "
                        + "; ".join(resources[:10]) + ". Make those changes with the file tools; nothing was changed")
    for uri, edits in (edit.get("changes") or {}).items():
        out.setdefault(uri, []).extend(edits)
    return out


def apply_text_edits(text: str, edits: list[dict[str, Any]]) -> str:
    starts = line_starts(text)
    spans = []
    for e in edits:
        rng = e.get("range") or {}
        a, b = offset_of(text, starts, rng.get("start", {})), offset_of(text, starts, rng.get("end", {}))
        if b < a:
            raise ToolError("the language server sent an edit whose end is before its start; nothing was changed")
        spans.append((a, b, e.get("newText", "")))
    spans.sort(key=lambda s: (s[0], s[1]))
    for (_, b1, _), (a2, _, _) in itertools.pairwise(spans):
        if a2 < b1:
            raise ToolError("the language server sent overlapping edits; nothing was changed")
    for a, b, new in reversed(spans):
        text = text[:a] + new + text[b:]
    return text


class EditApplier:
    def __init__(self, files: FileTools, synced_text: Callable[[str], str | None] | None = None):
        self.files = files
        self.synced_text = synced_text

    def plan(self, ctx: ToolContext, edit: dict[str, Any]) -> list[dict[str, Any]]:
        """[{rel, path, old_bytes, new_text}] for every file the edit changes, checked; nothing is written."""
        by_uri = text_edits_of(edit)
        if len(by_uri) > MAX_FILES:
            raise ToolError(f"the edit touches {len(by_uri)} files; at most {MAX_FILES} are changed at once")
        plans = []
        for uri, edits in by_uri.items():
            raw = uri_to_path(uri)
            if raw is None:
                raise ToolError(f"the edit names {uri}, which is not a file; nothing was changed")
            try:
                rel_raw = raw.resolve().relative_to(self.files.confined.root).as_posix()
            except ValueError:
                raise ToolError(f"the edit reaches {raw.name} outside the workspace; nothing was changed") from None
            path, rel = self.files.confined.resolve(rel_raw)
            if not path.is_file():
                raise ToolError(f"{rel} does not exist; nothing was changed")
            data, text = read_text(path, rel)
            sent = self.synced_text(uri) if self.synced_text else None
            if sent is not None and sent != text:
                raise ToolError(f"{rel} changed after the language server read it; run the request again")
            self.files.state.check_fresh(ctx.run_id, rel, data, require_read=False)
            new = apply_text_edits(text, edits)
            if new != text:
                plans.append({"rel": rel, "path": path, "old": data, "old_text": text, "new_text": new})
        return plans

    def apply(self, ctx: ToolContext, edit: dict[str, Any], *, dry_run: bool = False) -> dict[str, Any]:
        plans = self.plan(ctx, edit)
        diffs = [{"path": p["rel"], **unified_diff(p["rel"], p["old_text"], p["new_text"])} for p in plans]
        result = {"applied": False, "dry_run": dry_run, "files": diffs,
                  "additions": sum(d["additions"] for d in diffs), "deletions": sum(d["deletions"] for d in diffs)}
        if dry_run or not plans:
            result["output"] = "no change" if not plans else f"would change {len(plans)} file(s)"
            return result
        rels = [p["rel"] for p in plans]
        self.files.check_fences(ctx, rels)
        written: list[dict[str, Any]] = []
        with self.files.state.locked(rels):
            for p in plans:   # re-check under the locks: nothing may have changed since the plan
                if p["path"].read_bytes() != p["old"]:
                    raise ToolError(f"{p['rel']} changed while the edit was prepared; nothing was changed")
            try:
                for p in plans:
                    data = p["new_text"].encode("utf-8")
                    self.files.state.snapshot(ctx.run_id, p["rel"], p["old"])
                    atomic_write(p["path"], data)
                    written.append(p)
                    self.files.state.record_read(ctx.run_id, p["rel"], sha256(data))
            except OSError as e:
                for p in reversed(written):
                    try:
                        atomic_write(p["path"], p["old"])
                    except OSError:
                        pass
                raise ToolError(f"writing {len(plans)} file(s) failed ({e}); the files were put back") from None
        result.update(applied=True, output=f"changed {len(plans)} file(s): {', '.join(rels[:20])}")
        return result


def path_text(files: FileTools, raw: str) -> tuple[Path, str, str]:
    """(absolute path, workspace-relative path, UTF-8 text) of a workspace file an editor request is about."""
    path, rel = files.confined.resolve(raw)
    if not path.is_file():
        raise ToolError(f"File not found: {rel}")
    _, text = read_text(path, rel)
    return path, rel, text

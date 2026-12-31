"""File tools for the Coder: fs.read, fs.glob, fs.grep (T0) and fs.write, fs.edit, fs.apply_patch (T1).

Usage::

    files = FileTools("/path/to/workspace")              # diagnostics after edits: ff.devices.editor
    tools = files.specs()                                 # list[ToolSpec]
    ...
    files.state.end_run(run_id)                           # drop the run's stamps and scratch folder

All paths are confined by :class:`.paths.Confined` (SOVEREIGN's workspace rules). The writing tools
declare a ``file:<relpath>`` resource per file for the runtime's leases, check the lease's fencing token,
and hold an in-process lock per file. After a successful write, edit or patch the result carries the
file's diagnostics (language server when one is installed, else a syntax check) from
``ff.devices.editor.diagnostics``; pass ``diagnose=None`` to turn that off.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from sovereign.runtime import RuntimeFault

from ..spec import ToolContext, ToolError, ToolSpec
from .paths import Confined
from .state import FileState
from .truncate import ScratchSpace

#: diagnose(workspace_root, relpath, cancel_event) -> diagnostics dict
Diagnose = Callable[..., dict[str, Any]]
_DEFAULT: Any = object()
AFTER_EDIT_TIMEOUT = 15


class FileTools:
    def __init__(self, root: str | Path, state: FileState | None = None, *,
                 diagnose: Diagnose | None = _DEFAULT, scratch: ScratchSpace | None = None):
        self.confined = Confined(root)
        self.state = state if state is not None else FileState(scratch)
        if diagnose is _DEFAULT:
            from ff.devices.editor.diagnostics import diagnostics as diagnose
        self._diagnose = diagnose

    # -- shared helpers ------------------------------------------------------------------------------
    def walk(self, folder_rel: str, ctx: ToolContext) -> Iterator[str]:
        """Workspace-relative paths of the files under ``folder_rel`` that the workspace rules allow."""
        try:
            yield from self.confined.workspace._walk(None, folder_rel, ctx.cancel)
        except RuntimeFault as e:
            raise ToolError(str(e)) from None

    def check_fences(self, ctx: ToolContext, rels: list[str]) -> None:
        for rel in rels:
            self.state.fences.check(ctx, f"file:{rel}")

    def diagnose(self, ctx: ToolContext, rel: str) -> dict[str, Any] | None:
        """Diagnostics for a file just changed, or None when turned off. Never fails the change itself."""
        if self._diagnose is None:
            return None
        try:
            return self._diagnose(self.confined.root, rel, ctx.cancel, timeout=AFTER_EDIT_TIMEOUT)
        except Exception as e:   # noqa: BLE001 - a broken language server must not turn a good edit into an error
            return {"path": rel, "method": "error", "error": f"{type(e).__name__}: {e}", "items": []}

    def with_diagnostics(self, ctx: ToolContext, rel: str, result: dict[str, Any]) -> dict[str, Any]:
        found = self.diagnose(ctx, rel)
        if found is not None:
            result["diagnostics"] = found
            errors = found.get("error_count") or 0
            if errors:
                result["output"] += f"\n\n{errors} error(s) reported for {rel} ({found.get('method')}); fix them:\n"
                result["output"] += "\n".join(
                    f"  line {d['line']}:{d['col']} {d['severity']}: {d['message']}"
                    for d in found.get("items", []) if d.get("severity") == "error")[:4000]
        return result

    def specs(self) -> list[ToolSpec]:
        from . import edit, glob, grep, patch, read, write
        return [read.make_spec(self), glob.make_spec(self), grep.make_spec(self), write.make_spec(self),
                edit.make_spec(self), patch.make_spec(self)]


def specs(root: str | Path, state: FileState | None = None, **kwargs: Any) -> list[ToolSpec]:
    """The six file tools for one workspace (see :class:`FileTools`)."""
    return FileTools(root, state, **kwargs).specs()


__all__ = ["FileState", "FileTools", "ScratchSpace", "specs"]

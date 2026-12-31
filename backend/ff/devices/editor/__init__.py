"""Editor device: VS Code through its ``code`` CLI, per-file diagnostics, and (v1.01) the language features.

Usage::

    files = FileTools(root)
    editor = Editor(root, files.state)        # shares the run's before-snapshots for editor.diff
    tools = editor.specs()                    # editor.open (T1), editor.diff (T1), editor.diagnostics (T0)

    lang = LanguageTools(root, files, terminals=sessions)
    tools += lang.specs()                     # definition, references, hover, symbols, rename, format,
    ...                                       # code actions, run_task (see .language)
    lang.close()                              # stops the language servers it started
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from ff.tools.fs.state import FileState
from ff.tools.spec import ToolSpec

from .diagnostics import diagnostics, language_server
from .vscode import Editor, find_editor

if TYPE_CHECKING:
    from ff.tools.fs import FileTools


def specs(root: str | Path, state: FileState) -> list[ToolSpec]:
    return Editor(root, state).specs()


def tools(root: str | Path, files: FileTools, **kwargs: Any) -> list[ToolSpec]:
    """The v1.01 language-feature tools (keep a :class:`~.language.LanguageTools` instead to close its servers)."""
    from .language import LanguageTools
    return LanguageTools(root, files, **kwargs).specs()


def __getattr__(name: str) -> Any:   # LanguageTools without importing the terminal device for v5 callers
    if name == "LanguageTools":
        from .language import LanguageTools
        return LanguageTools
    raise AttributeError(name)


__all__ = ["Editor", "LanguageTools", "diagnostics", "find_editor", "language_server", "specs", "tools"]

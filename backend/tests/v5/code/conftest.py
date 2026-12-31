"""Fixtures for the v5 code tools: a workspace, the file tools over it, and a tool context."""
from __future__ import annotations

from pathlib import Path

import pytest

from ff.tools.fs import FileTools
from ff.tools.fs.truncate import ScratchSpace
from ff.tools.spec import ToolContext


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    root.mkdir()
    return root


@pytest.fixture
def files(ws: Path, tmp_path: Path) -> FileTools:
    return FileTools(ws, diagnose=None, scratch=ScratchSpace(tmp_path / "scratch"))


@pytest.fixture
def ctx() -> ToolContext:
    return ToolContext(run_id="run1", task_id="task1", agent="Coder")


@pytest.fixture
def tool(files: FileTools, ctx: ToolContext):
    """call("fs.read", path=...) runs a file tool's handler with the run's context."""
    by_name = {s.name: s for s in files.specs()}

    def call(name: str, context: ToolContext | None = None, **args):
        return by_name[name].handler(context or ctx, args)

    call.specs = by_name
    return call

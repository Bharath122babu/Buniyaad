"""Fixtures for the v1.01 tool groups: a workspace, a scratch space and a tool context."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from ff.tools.fs.truncate import ScratchSpace
from ff.tools.spec import ToolContext


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    root.mkdir()
    return root


@pytest.fixture
def scratch(tmp_path: Path) -> ScratchSpace:
    return ScratchSpace(tmp_path / "scratch")


@pytest.fixture
def ctx() -> ToolContext:
    return ToolContext(run_id="run1", task_id="task1", agent="Backend Builder")


def approved(ctx: ToolContext) -> ToolContext:
    return ToolContext(ctx.run_id, ctx.task_id, ctx.agent, approved=True)


def git(root: Path, *args: str, check: bool = True) -> str:
    """Plain git for test set-up (an isolated identity and no global config)."""
    env = {"PATH": os.environ["PATH"], "HOME": str(root.parent), "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
           "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid", "LC_ALL": "C"}
    done = subprocess.run(["git", *args], cwd=root, env=env, capture_output=True, text=True, check=False)
    if check and done.returncode:
        raise AssertionError(f"git {' '.join(args)} failed: {done.stderr}")
    return done.stdout


@pytest.fixture
def repo(ws: Path) -> Path:
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    git(ws, "init", "-q", "-b", "main")
    (ws / "app.py").write_text("def hello():\n    return 'hi'\n")
    (ws / "README.md").write_text("# Demo\n")
    git(ws, "add", "-A")
    git(ws, "commit", "-q", "-m", "first commit")
    return ws

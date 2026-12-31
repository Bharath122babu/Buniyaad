"""editor.run_task: VS Code tasks.json (JSONC) read and run by label through a real terminal session."""
from __future__ import annotations

import json
import os
import shutil

import pytest

from ff.devices.editor.language import LanguageTools
from ff.devices.editor.tasks import TaskRunner, strip_jsonc
from ff.devices.terminal import SessionManager
from ff.tools.fs import FileTools
from ff.tools.spec import ToolError

pytestmark = pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None,
                                reason="terminal sessions need POSIX and bash")

TASKS = """{
  // VS Code allows comments
  "version": "2.0.0",
  "tasks": [
    {"label": "prepare", "type": "shell", "command": "mkdir -p out && echo prepared > out/log.txt"},
    {"label": "build", "type": "process", "command": "python3",
     "args": ["-c", "import os,sys; print('built in', os.path.basename(os.getcwd()), os.environ['MODE'])"],
     "options": {"cwd": "${workspaceFolder}/src", "env": {"MODE": "release"}},
     "dependsOn": ["prepare"]},
    {"label": "all", "dependsOn": ["build", "prepare"], "dependsOrder": "sequence"},
    {"label": "fails", "type": "shell", "command": "echo before; exit 3"},
    {"label": "chain", "dependsOn": ["fails", "prepare"]},
    {"label": "watch", "type": "shell", "command": "sleep 100", "isBackground": true},
    {"label": "secret", "type": "shell", "command": "echo ${env:API_KEY}"},
    {"label": "loop-a", "dependsOn": "loop-b"},
    {"label": "loop-b", "dependsOn": "loop-a"},
    {"type": "npm", "script": "lint"},
    {"label": "outside", "type": "shell", "command": "pwd", "options": {"cwd": "/tmp"}},
  ],
}"""


@pytest.fixture
def manager(ws, scratch):
    m = SessionManager(ws, scratch=scratch)
    yield m
    m.close_all()


@pytest.fixture
def runner(ws, manager):
    (ws / ".vscode").mkdir()
    (ws / ".vscode" / "tasks.json").write_text(TASKS)
    (ws / "src").mkdir()
    return TaskRunner(ws, manager)


def test_strip_jsonc_keeps_strings():
    assert json.loads(strip_jsonc('{"a": "http://x//y", /* c */ "b": [1, 2,],}')) == {"a": "http://x//y", "b": [1, 2]}


def test_plan_orders_dependencies_once(runner, ws):
    plan = runner.plan("all")
    assert [s["label"] for s in plan] == ["prepare", "build"]
    build = plan[1]
    assert build["cwd"] == ws / "src" and build["env"] == {"MODE": "release"} and not build["shell"]
    assert runner.plan("npm: lint")[0]["argv"] == ["npm", "run", "lint"]


def test_run_task_runs_in_terminal(runner, ws, ctx):
    out = runner.run(ctx, "build")
    assert out["ok"] and [s["label"] for s in out["steps"]] == ["prepare", "build"]
    assert (ws / "out" / "log.txt").read_text() == "prepared\n"
    assert "built in src release" in out["steps"][1]["output_tail"]


def test_failing_step_stops_the_chain(runner, ws, ctx):
    out = runner.run(ctx, "chain")
    assert not out["ok"] and len(out["steps"]) == 1 and out["steps"][0]["exit_code"] == 3
    assert "before" in out["steps"][0]["output_tail"] and "stopped at 'fails'" in out["note"]


@pytest.mark.parametrize("label, message", [
    ("watch", "background task"), ("secret", r"\$\{env:API_KEY\}"), ("loop-a", "dependency cycle"),
    ("nope", "no task labelled 'nope'"), ("outside", "not a folder inside the workspace")])
def test_refusals(runner, ctx, label, message):
    with pytest.raises(ToolError, match=message):
        runner.run(ctx, label)


def test_missing_and_symlinked_tasks_file(ws, manager, tmp_path, ctx):
    with pytest.raises(ToolError, match="no .vscode/tasks.json"):
        TaskRunner(ws, manager).run(ctx, "x")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "tasks.json").write_text(TASKS)
    (ws / ".vscode").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(ToolError, match="symlink"):
        TaskRunner(ws, manager).run(ctx, "prepare")


def test_through_the_tool(runner, ws, manager, scratch, ctx):
    lang = LanguageTools(ws, FileTools(ws, diagnose=None, scratch=scratch), terminals=manager)
    spec = {s.name: s for s in lang.specs()}["editor.run_task"]
    assert spec.handler(ctx, {"label": "prepare"})["ok"]
    no_terminal = LanguageTools(ws, FileTools(ws, diagnose=None, scratch=scratch))
    with pytest.raises(ToolError, match="no terminal device"):
        no_terminal.run_task(ctx, "prepare")

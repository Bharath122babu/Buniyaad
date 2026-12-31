"""The editor device against a stub `code` launcher, and diagnostics (fallback and language server)."""
from __future__ import annotations

import json
import os
import shutil
import stat
import sys
from pathlib import Path

import pytest

from ff.devices.editor import Editor, diagnostics, find_editor, language_server
from ff.tools.spec import ToolContext, ToolError

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the stub launcher is a POSIX script")


def _stub(folder: Path, name: str = "code", exit_code: int = 0) -> Path:
    """A fake VS Code launcher that appends its argv (as JSON) to calls.jsonl next to it."""
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / name
    log = folder / "calls.jsonl"
    script.write_text(f"#!{sys.executable}\nimport json, sys\n"
                      f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
                      f"sys.exit({exit_code})\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return log


def _calls(log: Path) -> list[list[str]]:
    return [json.loads(line) for line in log.read_text().splitlines()]


@pytest.fixture
def no_editor_path(tmp_path, monkeypatch):
    """PATH with python only (no code/code-insiders/codium) and no FF_EDITOR_CMD."""
    bin_dir = tmp_path / "bin-empty"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{Path(sys.executable).parent}")
    monkeypatch.delenv("FF_EDITOR_CMD", raising=False)
    for name in ("code", "code-insiders", "codium"):
        if shutil.which(name):
            pytest.skip(f"{name} is installed next to python")
    return bin_dir


@pytest.fixture
def editor(ws, files):
    by_name = {s.name: s for s in Editor(ws, files.state).specs()}

    def call(tool_name, ctx=None, **args):
        return by_name[tool_name].handler(ctx or ToolContext("run1", "t", "Coder"), args)

    return call


def test_open_uses_reuse_window_and_goto(ws, editor, no_editor_path):
    log = _stub(no_editor_path)
    (ws / "src").mkdir()
    (ws / "src" / "m.py").write_text("x = 1\n")
    out = editor("editor.open", path="src/m.py", line=3, col=5)
    assert _calls(log)[-1] == ["-r", "-g", f"{ws / 'src' / 'm.py'}:3:5"]
    assert out["path"] == "src/m.py" and out["exit_code"] == 0
    editor("editor.open", path="src/m.py")
    assert _calls(log)[-1] == ["-r", "-g", str(ws / "src" / "m.py")]
    editor("editor.open", path="src", wait=True, timeout=5)
    assert _calls(log)[-1] == ["-r", "-w", str(ws / "src")]


def test_diff_shows_before_snapshot_against_current(ws, editor, tool, files, no_editor_path):
    log = _stub(no_editor_path)
    (ws / "a.py").write_text("v = 1\n")
    with pytest.raises(ToolError, match="not been changed by this run"):
        editor("editor.diff", path="a.py")
    tool("fs.edit", path="a.py", old_string="v = 1", new_string="v = 2")
    tool("fs.edit", path="a.py", old_string="v = 2", new_string="v = 3")
    out = editor("editor.diff", path="a.py")
    argv = _calls(log)[-1]
    assert argv[:2] == ["-r", "-d"] and argv[3] == str(ws / "a.py")
    assert Path(argv[2]).read_text() == "v = 1\n"   # the version before the run's first change
    assert out["before"] == argv[2] and not out["created_by_run"]
    assert files.state.changed_files("run1") == ["a.py"]


def test_diff_of_created_and_deleted_files(ws, editor, tool, no_editor_path):
    log = _stub(no_editor_path)
    tool("fs.write", path="n.py", content="new\n")
    assert Path(editor("editor.diff", path="n.py")["before"]).read_text() == ""
    (ws / "gone.py").write_text("bye\n")
    tool("fs.apply_patch", patch="*** Begin Patch\n*** Delete File: gone.py\n*** End Patch")
    out = editor("editor.diff", path="gone.py")
    assert out["deleted_by_run"] and Path(_calls(log)[-1][3]).read_text() == ""


def test_ff_editor_cmd_and_other_launchers(ws, editor, no_editor_path, monkeypatch, tmp_path):
    other = tmp_path / "opt"
    log = _stub(other, "codium-custom")
    monkeypatch.setenv("FF_EDITOR_CMD", f"{other / 'codium-custom'} --new-window-flag")
    (ws / "f.txt").write_text("x")
    editor("editor.open", path="f.txt", line=1)
    assert _calls(log)[-1] == ["--new-window-flag", "-r", "-g", f"{ws / 'f.txt'}:1"]
    monkeypatch.setenv("FF_EDITOR_CMD", "definitely-not-installed-editor")
    with pytest.raises(ToolError, match="FF_EDITOR_CMD names"):
        find_editor()
    monkeypatch.delenv("FF_EDITOR_CMD")
    _stub(no_editor_path, "codium")
    assert find_editor() == [str(no_editor_path / "codium")]


def test_no_editor_is_a_clear_error(ws, editor, no_editor_path):
    (ws / "f.txt").write_text("x")
    assert find_editor() is None
    with pytest.raises(ToolError, match="no editor"):
        editor("editor.open", path="f.txt")


def test_editor_failure_is_reported(ws, editor, no_editor_path):
    _stub(no_editor_path, exit_code=2)
    (ws / "f.txt").write_text("x")
    with pytest.raises(ToolError, match="exited with code 2"):
        editor("editor.open", path="f.txt")


def test_editor_paths_are_confined(ws, editor, no_editor_path, tmp_path):
    _stub(no_editor_path)
    (tmp_path / "outside.txt").write_text("x")
    for bad in ("../outside.txt", str(tmp_path / "outside.txt"), ".env"):
        with pytest.raises(ToolError):
            editor("editor.open", path=bad)


def test_launcher_gets_no_app_secrets(ws, editor, no_editor_path, monkeypatch):
    monkeypatch.setenv("FAKE_SECRET", "hunter2")
    script = no_editor_path / "code"
    dump = no_editor_path / "env.json"
    script.write_text(f"#!{sys.executable}\nimport json, os\nopen({str(dump)!r}, 'w').write(json.dumps(dict(os.environ)))\n")
    script.chmod(0o755)
    (ws / "f.txt").write_text("x")
    editor("editor.open", path="f.txt")
    assert "FAKE_SECRET" not in json.loads(dump.read_text())


# -- diagnostics ---------------------------------------------------------------------------------------

def test_diagnostics_fallback_on_python_syntax_error(ws):
    (ws / "bad.py").write_text("def f(:\n    pass\n")
    out = diagnostics(ws, "bad.py", use_lsp=False)
    assert out["method"] == "python compile" and out["error_count"] == 1
    assert out["items"][0]["line"] == 1 and "SyntaxError" in out["items"][0]["message"]
    (ws / "good.py").write_text("x = 1\n")
    assert diagnostics(ws, "good.py", use_lsp=False)["error_count"] == 0


def test_diagnostics_fallback_when_no_server_installed(ws, no_editor_path):
    (ws / "bad.py").write_text("x = (\n")
    assert language_server(".py") is None   # PATH holds only python's own folder
    out = diagnostics(ws, "bad.py")
    assert out["method"] == "python compile" and out["error_count"] == 1


def test_diagnostics_json_and_unknown_types(ws):
    (ws / "c.json").write_text('{"a": }')
    out = diagnostics(ws, "c.json")
    assert out["method"] == "json" and out["error_count"] == 1
    (ws / "notes.txt").write_text("hello")
    out = diagnostics(ws, "notes.txt")
    assert out["method"] == "none" and "nothing was checked" in out["note"]


def test_diagnostics_node_check(ws):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    (ws / "bad.js").write_text("function (\n")
    out = diagnostics(ws, "bad.js", use_lsp=False)
    assert out["method"] == "node --check" and out["error_count"] == 1 and out["items"][0]["line"] == 1


def test_diagnostics_through_a_language_server(ws):
    if language_server(".py") is None:
        pytest.skip("no Python language server installed")
    (ws / "lsp.py").write_text("def f():\n    return (1\n")
    out = diagnostics(ws, "lsp.py", timeout=60)
    assert out["method"].startswith("lsp:"), out
    assert out["error_count"] >= 1


def test_editor_diagnostics_tool(ws, editor):
    (ws / "e.py").write_text("x = \n")
    out = editor("editor.diagnostics", path="e.py")
    assert out["error_count"] >= 1 and out["path"] == "e.py"


def test_wait_mode_times_out_without_closing(ws, editor, no_editor_path):
    script = no_editor_path / "code"
    script.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n")
    script.chmod(0o755)
    (ws / "f.txt").write_text("x")
    out = editor("editor.open", path="f.txt", wait=True, timeout=1)
    assert out["waited"] and out["closed"] is False and "-w" in out["command"]

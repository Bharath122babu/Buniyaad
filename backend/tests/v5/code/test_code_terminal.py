"""Terminal sessions on a real PTY with bash: state, timeouts, approval, ring buffer, environment."""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from ff.agentsys.config import AgentConfig
from ff.devices.terminal import SessionManager
from ff.devices.terminal.policy import classify, metacharacters
from ff.devices.terminal.session import RingBuffer, clean
from ff.tools.fs.truncate import ScratchSpace
from ff.tools.spec import NeedsApproval, ToolContext, ToolError

pytestmark = pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None,
                                reason="PTY sessions need POSIX and bash")

APPROVED = ToolContext(run_id="run1", task_id="t", agent="Coder", approved=True)
ASKING = ToolContext(run_id="run1", task_id="t", agent="Coder")


@pytest.fixture
def manager(ws, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_SECRET", "hunter2")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    m = SessionManager(ws, scratch=ScratchSpace(tmp_path / "scratch"))
    yield m
    m.close_all()


@pytest.fixture
def term(manager):
    by_name = {s.name: s for s in manager.specs()}

    def call(tool_name, ctx=APPROVED, **args):
        return by_name[tool_name].handler(ctx, args)

    call.specs = by_name
    return call


def test_echo_runs_in_a_real_pty(term):
    sid = term("terminal.open")["session"]
    out = term("terminal.run", session=sid, command="echo hi")
    assert out["output"] == "hi\n" and out["exit_code"] == 0 and out["mode"] == "shell"
    assert term("terminal.run", session=sid, command="test -t 0 && echo tty")["output"] == "tty\n"


def test_state_persists_across_calls(term, ws):
    (ws / "sub").mkdir()
    sid = term("terminal.open", name="work")["session"]
    term("terminal.run", session=sid, command="cd sub")
    assert term("terminal.run", session=sid, command="pwd")["output"].strip() == str(ws / "sub")
    term("terminal.run", session=sid, command="export GREETING=hello")
    assert term("terminal.run", session=sid, command='echo "$GREETING"')["output"] == "hello\n"
    assert term("terminal.run", session=sid, command="false")["exit_code"] == 1


def test_timeout_interrupts_and_session_survives(term):
    sid = term("terminal.open")["session"]
    term("terminal.run", session=sid, command="export KEEP=1")
    started = time.monotonic()
    out = term("terminal.run", session=sid, command="sleep 100", timeout=1)
    assert out["timed_out"] and out["interrupted"] and time.monotonic() - started < 10
    after = term("terminal.run", session=sid, command='echo "alive $KEEP"')
    assert after["output"] == "alive 1\n" and after["exit_code"] == 0


def test_command_ignoring_ctrl_c_restarts_the_session(term, ws):
    sid = term("terminal.open")["session"]
    term("terminal.run", session=sid, command="cd /")
    out = term("terminal.run", session=sid, command="trap '' INT; sleep 30", timeout=1)
    assert out["timed_out"] and out["restarted"] and "reset" in out["note"]
    assert term("terminal.run", session=sid, command="pwd")["output"].strip() == str(ws)


def test_cancel_interrupts(term, manager):
    sid = term("terminal.open")["session"]
    cancel = threading.Event()
    ctx = ToolContext(run_id="run1", task_id="t", agent="Coder", approved=True, cancel=cancel)
    threading.Timer(0.5, cancel.set).start()
    out = term("terminal.run", ctx=ctx, session=sid, command="sleep 100", timeout=60)
    assert out["cancelled"] and not out["timed_out"]


def test_exit_restarts_the_shell(term):
    sid = term("terminal.open")["session"]
    out = term("terminal.run", session=sid, command="exit 3")
    assert out["shell_exited"] and out["restarted"]
    assert term("terminal.run", session=sid, command="echo back")["output"] == "back\n"


def test_unapproved_command_needs_approval_showing_it(term):
    sid = term("terminal.open")["session"]
    with pytest.raises(NeedsApproval) as e:
        term("terminal.run", ctx=ASKING, session=sid, command="python -c 'print(1)'")
    assert "Command: python -c 'print(1)'" in e.value.detail


@pytest.mark.parametrize("command", ["git status; rm -rf x", "git status && echo", "git diff | cat",
                                     "git status > out.txt", "git diff $(echo x)", "git status `id`",
                                     "git status &", "git status\nrm x"])
def test_chained_commands_need_approval(term, command):
    sid = term("terminal.open")["session"]
    with pytest.raises(NeedsApproval) as e:
        term("terminal.run", ctx=ASKING, session=sid, command=command)
    assert command in e.value.detail and "so it is not one of the read-only commands" in e.value.detail


def test_metacharacter_detection():
    assert metacharacters("a && b") == ["&&"]
    assert metacharacters("a || b; c") == ["||", ";"]
    assert metacharacters("ls -la src") == []


def test_read_only_git_runs_at_once_outside_the_shell(term, ws):
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    subprocess.run(["git", "init", "-q", str(ws)], check=True)
    (ws / "a.py").write_text("x = 1\n")
    sid = term("terminal.open")["session"]
    out = term("terminal.run", ctx=ASKING, session=sid, command="git status --short")
    assert out["mode"] == "read-only" and "a.py" in out["output"] and out["exit_code"] == 0
    assert "git status --short" in term("terminal.read", session=sid)["text"]


def test_classify_matches_v4(ws):
    config = AgentConfig()
    from sovereign.workspace import Workspace
    w = Workspace(ws)
    assert classify("git status", config, w).read_only is not None
    assert classify("git status --porcelain", config, w).read_only is None
    assert classify("pytest -q", config, w).read_only is None
    with pytest.raises(ToolError, match="unbalanced quotes"):
        classify("echo 'oops", config, w)


def test_ring_buffer_read_for_the_ui(term):
    sid = term("terminal.open")["session"]
    term("terminal.run", session=sid, command="echo first")
    view = term("terminal.read", ctx=ASKING, session=sid)
    assert "$ echo first\nfirst\n" in view["text"] and "<<ff-exit" not in view["text"]
    term("terminal.run", session=sid, command="echo second")
    later = term("terminal.read", ctx=ASKING, session=sid, after=view["next_offset"])
    assert "first" not in later["text"] and "second" in later["text"]


def test_ring_buffer_drops_oldest():
    ring = RingBuffer(capacity=10)
    ring.append(b"0123456789")
    ring.append(b"abc")
    view = ring.read(0)
    assert view["text"] == "3456789abc" and view["dropped"] and view["offset"] == 3 and view["end"] == 13


def test_environment_has_no_parent_secrets(term, ws):
    sid = term("terminal.open")["session"]
    env = term("terminal.run", session=sid, command="env")["output"]
    names = {line.split("=", 1)[0] for line in env.splitlines() if "=" in line}
    assert "FAKE_SECRET" not in names and "ANTHROPIC_API_KEY" not in names and "hunter2" not in env
    assert {"PATH", "HOME", "TMPDIR"} <= names
    home = term("terminal.run", session=sid, command='echo "$HOME"')["output"].strip()
    assert home != os.environ.get("HOME") and os.path.isdir(home)
    assert term("terminal.run", session=sid, command="pwd")["output"].strip() == str(ws)


def test_big_output_spills(term):
    sid = term("terminal.open")["session"]
    out = term("terminal.run", session=sid, command="seq 1 5000")
    assert out["truncated"] and out["spilled_to"] and "fs.read" in out["output"]
    assert Path(out["spilled_to"]).read_text().splitlines()[-1] == "5000"


def test_stdin_reader_does_not_swallow_the_sentinel(term):
    sid = term("terminal.open")["session"]
    out = term("terminal.run", session=sid, command="read -t 1 x; echo got:$x", timeout=10)
    assert out["exit_code"] == 0 and out["output"] == "got:\n"


def test_list_close_and_limits(term, manager):
    a = term("terminal.open", name="a")["session"]
    listed = term("terminal.list", ctx=ASKING)["sessions"]
    assert [s["session"] for s in listed] == [a] and listed[0]["alive"]
    term("terminal.close", session=a)
    assert term("terminal.list")["sessions"] == []
    with pytest.raises(ToolError, match="no terminal session"):
        term("terminal.run", session=a, command="echo x")
    manager.max_sessions = 1
    term("terminal.open")
    with pytest.raises(ToolError, match="at most 1"):
        term("terminal.open")


def test_stale_fence_refused(term):
    sid = term("terminal.open")["session"]
    resource = f"terminal:{sid}"
    assert term.specs["terminal.run"].resource_ids({"session": sid}) == (resource,)
    term("terminal.run", ctx=ToolContext("r", "t", "Coder", approved=True, fences={resource: 7}),
         session=sid, command="true")
    with pytest.raises(ToolError, match="stale lease"):
        term("terminal.run", ctx=ToolContext("r", "t", "Coder", approved=True, fences={resource: 6}),
             session=sid, command="true")


def test_clean_strips_ansi_and_progress():
    assert clean("\x1b[31mred\x1b[0m\r\n50%\r100%\n") == "red\n100%\n"


def test_pipe_backend_used_on_windows_works_on_posix_too(ws, tmp_path):
    manager = SessionManager(ws, use_pty=False, scratch=ScratchSpace(tmp_path / "s"))
    try:
        sid = manager.open().id
        assert manager.run(APPROVED, sid, "echo hi")["output"] == "hi\n"
        manager.run(APPROVED, sid, "export A=1")
        assert manager.run(APPROVED, sid, 'echo "$A"')["output"] == "1\n"
        out = manager.run(APPROVED, sid, "sleep 100", timeout=1)
        assert out["timed_out"] and out["restarted"]   # no terminal: an interrupt ends the shell
        assert manager.run(APPROVED, sid, "echo ok")["output"] == "ok\n"
    finally:
        manager.close_all()

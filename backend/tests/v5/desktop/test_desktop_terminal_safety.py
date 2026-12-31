"""Enter in a terminal emulator runs a command: it waits for her yes on the exact line typed (finding 1).

The reviewer's repro was a non-operator's sandbox run that opened xterm, clicked, typed "touch /tmp/x" and
pressed Return, and the file appeared. Here: the gate knows terminal windows; Return, a typed newline,
KP_Enter, ctrl+j/ctrl+m and holding Enter ask first and show the line; the approval is per line (a changed
line after her yes is refused); terminals are never on the open-without-asking list unless the server allows
it; and on a real Xvfb sandbox nothing runs before her yes.
"""
from __future__ import annotations

import shutil
import time
import uuid
from pathlib import Path

import pytest

from ff.agentsys import AgentConfig
from ff.agentsys.config import ConfigError
from ff.devices.desktop import DesktopActor, Sandbox
from ff.devices.desktop.safety import SafetyGate, is_terminal_app, is_terminal_window
from ff.runtime.devices import DeviceHub
from ff.tools.spec import NeedsApproval, ToolContext, ToolError


def ctx(approved: bool = False) -> ToolContext:
    return ToolContext(run_id="r", task_id="t", agent="a", approved=approved)


@pytest.fixture
def term():
    actor = DesktopActor.dry_run(window={"title": "xterm", "app": "xterm"})
    yield actor
    actor.close()


def typed(actor: DesktopActor) -> list[str]:
    return [a["text"] for a in actor.backend.actions if a["kind"] == "type"]


def keys(actor: DesktopActor) -> list[str]:
    return [a["keys"] for a in actor.backend.actions if a["kind"] == "key"]


@pytest.mark.parametrize("window", [
    {"title": "xterm", "app": "xterm"}, {"title": "user@box: ~", "app": "gnome-terminal-"},
    {"title": "~", "app": "konsole"}, {"title": "x", "app": "alacritty"}, {"title": "x", "app": "kitty"},
    {"title": "x", "app": "terminator"}, {"title": "x", "app": "xfce4-terminal"}, {"title": "x", "app": "wezterm-gui"},
    {"title": "Windows PowerShell", "app": ""}, {"title": "C:\\WINDOWS\\system32\\cmd.exe", "app": ""},
    {"title": "Command Prompt", "app": ""}, {"title": "x", "app": "WindowsTerminal.exe"},
    {"title": "bharath — -zsh — 80×24", "app": ""}, {"title": "x", "app": "Terminal.app"}, {"title": "x", "app": "iTerm2"},
    {"title": "", "app": ""},   # nothing known about the window: cannot rule a terminal out
])
def test_terminal_windows_are_recognised(window):
    assert is_terminal_window(window)


@pytest.mark.parametrize("window", [{"title": "Untitled - gedit", "app": "gedit"}, {"title": "Fish recipes", "app": "gedit"},
                                    {"title": "Dry run", "app": "dry_run"}, {"title": "Inbox - Mail", "app": "thunderbird"}])
def test_other_windows_are_not_terminals(window):
    assert not is_terminal_window(window)


def test_return_in_a_terminal_waits_and_shows_the_exact_line(term):
    term.type(ctx(), "touch /tmp/x")              # typing without a newline runs nothing: no approval
    with pytest.raises(NeedsApproval) as e:
        term.key(ctx(), "Return")
    assert e.value.kind == "terminal_command"
    assert e.value.payload["command"] == "touch /tmp/x"
    assert "$ touch /tmp/x" in e.value.detail
    assert keys(term) == []                         # Return was not pressed
    term.key(ctx(approved=True), "Return")          # her yes: pressed once
    assert keys(term) == ["enter"]
    with pytest.raises(NeedsApproval):              # her yes covered that line only
        term.key(ctx(), "Return")


@pytest.mark.parametrize("combo", ["Return", "Enter", "KP_Enter", "ctrl+j", "ctrl+m", "shift+Return"])
def test_every_form_of_enter_asks(term, combo):
    term.type(ctx(), "rm -rf data")
    with pytest.raises(NeedsApproval) as e:
        term.key(ctx(), combo)
    assert e.value.payload["command"] == "rm -rf data"


def test_a_typed_newline_asks_before_anything_is_typed(term):
    with pytest.raises(NeedsApproval) as e:
        term.type(ctx(), "echo hi\nrm -rf data\nls")
    assert e.value.payload["command"] == "echo hi\nrm -rf data"   # what Enter runs; "ls" stays on the line
    assert typed(term) == []
    term.type(ctx(approved=True), "echo hi\nrm -rf data\nls")
    with pytest.raises(NeedsApproval) as e:
        term.key(ctx(), "Return")
    assert e.value.payload["command"] == "ls"


def test_edits_on_the_line_are_followed_and_unknown_keys_are_flagged(term):
    term.type(ctx(), "lsx")
    with pytest.raises(NeedsApproval) as e:
        term.key(ctx(), "BackSpace Return")
    assert e.value.payload["command"] == "ls" and e.value.payload["unsure"] is False
    term.key(ctx(), "ctrl+c")                       # clears the line
    term.type(ctx(), "git pu")
    with pytest.raises(NeedsApproval) as e:
        term.key(ctx(), "Tab Return")               # completion: the line may differ from what was typed
    assert e.value.payload["unsure"] is True and "cannot read back" in e.value.detail


def test_holding_enter_asks(term):
    term.type(ctx(), "make")
    with pytest.raises(NeedsApproval) as e:
        term.hold_key(ctx(), "Return", 0.1)
    assert e.value.payload["command"] == "make"


def test_a_line_changed_after_her_yes_is_refused(term):
    term.type(ctx(), "ls")
    with pytest.raises(NeedsApproval):
        term.key(ctx(), "Return")
    term.type(ctx(), " && rm -rf data")             # the line changed while the approval waited
    with pytest.raises(ToolError) as e:
        term.key(ctx(approved=True), "Return")
    assert "changed since she approved" in str(e.value) and keys(term) == []


def test_enter_outside_a_terminal_does_not_ask():
    actor = DesktopActor.dry_run(window={"title": "Untitled - gedit", "app": "gedit"})
    try:
        actor.type(ctx(), "line one\nline two\n")
        actor.key(ctx(), "Return")
        assert keys(actor) == ["enter"]
    finally:
        actor.close()


def test_terminals_are_never_opened_without_asking_unless_the_server_allows_it(tmp_path):
    assert is_terminal_app("xterm") and is_terminal_app("gnome-terminal-server") and not is_terminal_app("gedit")
    assert SafetyGate(allowed_apps=["xterm", "gedit"]).allowed_apps == {"gedit"}
    assert SafetyGate(allowed_apps=["xterm"]).check_open_app("xterm") is not None
    assert SafetyGate(allowed_apps=["xterm"], allow_terminals=True).check_open_app("xterm") is None
    cfg = AgentConfig(workspace=None)
    with pytest.raises(ConfigError, match="FF_DESKTOP_ALLOW_TERMINALS"):
        DeviceHub(cfg, env={"FF_BROWSER_BACKEND": "off", "FF_DESKTOP_ALLOWED_APPS": "gedit,xterm"})
    hub = DeviceHub(cfg, env={"FF_BROWSER_BACKEND": "off", "FF_DESKTOP_ALLOWED_APPS": "xterm",
                              "FF_DESKTOP_ALLOW_TERMINALS": "1"})
    try:
        actor = hub.desktop()
        actor.open_app(ctx(), "xterm")            # allowed to open...
        actor.type(ctx(), "touch x")
        with pytest.raises(NeedsApproval):        # ...but Enter still waits for her yes
            actor.key(ctx(), "Return")
    finally:
        hub.close()


@pytest.mark.skipif(not (Sandbox.available() and shutil.which("xdotool") and shutil.which("xterm")),
                    reason="needs Xvfb, xdpyinfo, xdotool and xterm")
def test_on_a_real_sandbox_nothing_runs_before_her_yes(tmp_path):
    marker = Path("/tmp") / f"ff-terminal-gate-{uuid.uuid4().hex[:8]}"
    actor = DesktopActor.in_sandbox(allowed_apps=["xterm"], allow_terminals=True, settle=0.2)
    try:
        actor.open_app(ctx(), "xterm")
        time.sleep(1.5)
        actor.click(ctx(), coordinate=[60, 60])
        actor.type(ctx(), f"touch {marker}")
        with pytest.raises(NeedsApproval) as e:
            actor.key(ctx(), "Return")
        assert e.value.payload["command"] == f"touch {marker}"
        with pytest.raises(NeedsApproval):
            actor.type(ctx(), "\n")                # a bare newline is Enter too
        time.sleep(0.5)
        assert not marker.exists()                 # the reviewer's repro: no file without her yes
        actor.key(ctx(approved=True), "Return")
        for _ in range(50):
            if marker.exists():
                break
            time.sleep(0.1)
        assert marker.exists()                     # her yes ran exactly that line
    finally:
        actor.close()
        marker.unlink(missing_ok=True)

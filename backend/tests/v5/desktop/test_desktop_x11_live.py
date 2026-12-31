"""The X11 backend on a real Xvfb display: clicks, typing and keys reach a real xterm.

Skipped when Xvfb, xdotool, ImageMagick or xterm is missing.
"""
from __future__ import annotations

import base64
import io
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from PIL import Image

from ff.devices.desktop import DesktopActor, Sandbox, specs
from ff.devices.desktop.safety import Paused
from ff.devices.desktop.x11 import X11Backend
from ff.tools.spec import NeedsApproval, ToolContext

pytestmark = pytest.mark.skipif(
    not (Sandbox.available() and X11Backend.available() and shutil.which("xterm")),
    reason="needs Xvfb, xdpyinfo, xdotool, ImageMagick import and xterm",
)


class RecordingX11(X11Backend):
    """The real backend, also remembering every xdotool argv it ran."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.calls: list[tuple[str, ...]] = []

    def _xdo(self, *args, timeout=None):
        self.calls.append(tuple(args))
        return super()._xdo(*args, timeout=timeout)


def ctx(**kw) -> ToolContext:
    return ToolContext(run_id="r", task_id="t", agent="computer", **kw)


def xdo(box: Sandbox, *args: str) -> str:
    return subprocess.run(["xdotool", *args], env=box.env, capture_output=True, text=True,
                          timeout=10, check=True).stdout


def pointer(box: Sandbox) -> tuple[int, int]:
    fields = dict(line.split("=", 1) for line in xdo(box, "getmouselocation", "--shell").split())
    return int(fields["X"]), int(fields["Y"])


@pytest.fixture(scope="module")
def box():
    with Sandbox(1280, 800) as sandbox:
        yield sandbox


@pytest.fixture
def actor(box):
    backend = RecordingX11(box.display, env=box.env)
    a = DesktopActor(backend, mode="sandbox", sandbox=box, settle=0.1)
    yield a
    a.close()


@pytest.fixture
def tools(actor):
    return {s.name: s for s in specs(actor)}


def wait_for_window(box: Sandbox, title: str, timeout: float = 8.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = subprocess.run(["xdotool", "search", "--name", f"^{title}$"], env=box.env,
                               capture_output=True, text=True, timeout=5).stdout.split()
        if found:
            return found[0]
        time.sleep(0.1)
    raise AssertionError(f"window {title!r} never appeared")


def test_sandbox_display_is_up(box):
    assert box.running and box.display.startswith(":")
    assert X11Backend(box.display).screen_size() == (1280, 800)


def test_click_type_and_keys_reach_a_real_xterm(box, tools, tmp_path: Path):
    out = tmp_path / "typed.txt"
    term = box.launch(["xterm", "-T", "ffdesk", "-geometry", "80x24+100+100", "-e", f"cat > {out}"])
    wait_for_window(box, "ffdesk")
    time.sleep(0.3)  # let xterm map and draw

    obs = tools["computer.click"].handler(ctx(), {"coordinate": [300, 200]})
    assert pointer(box) == (300, 200)  # 1280x800 is WXGA itself: model and screen pixels agree
    assert obs["cursor"] == [300, 200]
    assert obs["active_window"]["title"] == "ffdesk" and obs["active_window"]["app"] == "xterm"

    tools["computer.type"].handler(ctx(), {"text": "hello from the agent"})
    with pytest.raises(NeedsApproval) as e:   # Return in a terminal runs the line: her yes first
        tools["computer.key"].handler(ctx(), {"keys": "Return"})
    assert e.value.kind == "terminal_command" and e.value.payload["command"] == "hello from the agent"
    approved = ctx()
    approved.approved = True
    tools["computer.key"].handler(approved, {"keys": "Return"})
    tools["computer.key"].handler(ctx(), {"keys": "ctrl+d"})
    term.wait(timeout=5)  # cat saw end-of-file, so xterm exits
    assert out.read_text() == "hello from the agent\n"


def test_screenshot_dimensions_and_scale(tools, box):
    term = box.launch(["xterm", "-T", "shot", "-geometry", "40x10+0+0", "-e", "sleep 60"])
    wait_for_window(box, "shot")
    time.sleep(0.3)
    obs = tools["computer.screenshot"].handler(ctx(), {})
    assert (obs["width"], obs["height"], obs["scale"]) == (1280, 800, 1.0)
    assert obs["screen"] == [1280, 800] and obs["mode"] == "sandbox" and obs["backend"] == "x11"
    img = Image.open(io.BytesIO(base64.b64decode(obs["image_png_b64"])))
    assert img.size == (1280, 800)
    assert len(set(img.crop((0, 0, 300, 200)).getdata())) > 1  # the xterm is drawn, not a blank screen
    zoom = tools["computer.zoom"].handler(ctx(), {"region": [0, 0, 320, 200]})
    assert (zoom["width"], zoom["height"]) == (1280, 800) and zoom["magnification"] == 4.0
    term.terminate()


def test_move_drag_and_scroll_issue_the_right_xdotool_commands(actor, tools, box):
    tools["computer.move"].handler(ctx(), {"coordinate": [200, 300]})
    assert pointer(box) == (200, 300)

    actor.backend.calls.clear()
    obs = tools["computer.drag"].handler(ctx(), {"start": [100, 500], "end": [400, 600]})
    calls = actor.backend.calls
    downs = [c for c in calls if c[0] == "mousedown"]
    ups = [c for c in calls if c[0] == "mouseup"]
    moves = [c for c in calls if c[0] == "mousemove"]
    assert downs == [("mousedown", "1")] and ups == [("mouseup", "1")]
    assert calls.index(downs[0]) < calls.index(ups[0])
    assert moves[0] == ("mousemove", "--sync", "100", "500")
    assert moves[-1] == ("mousemove", "--sync", "400", "600") and len(moves) > 3
    assert pointer(box) == (400, 600) and obs["cursor"] == [400, 600]

    actor.backend.calls.clear()
    tools["computer.scroll"].handler(ctx(), {"coordinate": [640, 400], "direction": "down", "amount": 3})
    assert ("mousemove", "--sync", "640", "400", "click", "--repeat", "3", "--delay", "20", "5") in actor.backend.calls
    tools["computer.scroll"].handler(ctx(), {"direction": "left", "amount": 2})
    # Already at (640, 400): no move (``mousemove --sync`` to the current spot never returns).
    assert ("click", "--repeat", "2", "--delay", "20", "6") in actor.backend.calls
    assert pointer(box) == (640, 400)

    actor.backend.calls.clear()
    tools["computer.click"].handler(ctx(), {"coordinate": [50, 50], "count": 2, "modifiers": ["shift"]})
    acted = [c for c in actor.backend.calls if c[0] in ("keydown", "keyup", "mousemove", "click")]
    assert acted == [
        ("keydown", "shift"),
        ("mousemove", "--sync", "50", "50", "click", "--repeat", "2", "--delay", "10", "1"),
        ("keyup", "shift"),
    ]


def test_the_founders_own_mouse_movement_pauses_the_agent(actor, tools, box):
    tools["computer.move"].handler(ctx(), {"coordinate": [500, 500]})
    xdo(box, "mousemove", "20", "20")  # someone else moves the pointer
    with pytest.raises(Paused, match="mouse moved"):
        tools["computer.move"].handler(ctx(), {"coordinate": [600, 600]})
    assert pointer(box) == (20, 20)  # the agent did not move it back
    assert tools["computer.cursor"].handler(ctx(), {})["paused"] is True
    actor.resume()
    tools["computer.move"].handler(ctx(), {"coordinate": [600, 600]})
    assert pointer(box) == (600, 600)


def test_a_large_screen_is_scaled_for_the_model():
    with DesktopActor.in_sandbox(width=1920, height=1080, settle=0.05) as actor:
        tools = {s.name: s for s in specs(actor)}
        obs = tools["computer.screenshot"].handler(ctx(), {})
        assert (obs["width"], obs["height"]) == (1366, 768)
        assert obs["screen"] == [1920, 1080] and obs["scale"] == pytest.approx(1366 / 1920)
        tools["computer.move"].handler(ctx(), {"coordinate": [683, 384]})
        display = actor.status()["display"]
        loc = subprocess.run(["xdotool", "getmouselocation", "--shell"], capture_output=True, text=True,
                             env={"DISPLAY": display, "PATH": "/usr/bin:/bin"}, timeout=5).stdout
        fields = dict(line.split("=", 1) for line in loc.split())
        assert (int(fields["X"]), int(fields["Y"])) == (960, 540)
        assert tools["computer.cursor"].handler(ctx(), {})["cursor"] == [683, 384]
    assert actor.status()["display"] is None  # the actor stopped the sandbox it started

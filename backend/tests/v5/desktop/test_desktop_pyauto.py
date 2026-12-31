"""The Windows/macOS backend against a fake ``pyautogui`` module (the real one needs a display)."""
from __future__ import annotations

import sys
import types

import pytest
from PIL import Image

from ff.devices.desktop.backend import BackendError, parse_keys


class FailSafe(Exception):
    pass


def fake_pyautogui(screen=(1440, 900), shot=(2880, 1800)):
    mod = types.ModuleType("pyautogui")
    mod.calls = []
    mod.FailSafeException = FailSafe
    mod.FAILSAFE = False
    mod.PAUSE = 0.1
    pos = [0, 0]

    def rec(name):
        def fn(*args, **kwargs):
            mod.calls.append((name, args, kwargs))
            if name in ("moveTo", "click") and (args or "x" in kwargs):
                x = kwargs.get("x", args[0] if args else None)
                y = kwargs.get("y", args[1] if len(args) > 1 else None)
                pos[:] = [x, y]
        fn.__name__ = name
        return fn

    for name in ("moveTo", "click", "mouseDown", "mouseUp", "scroll", "hscroll", "write", "press",
                 "hotkey", "keyDown", "keyUp"):
        setattr(mod, name, rec(name))
    mod.size = lambda: screen
    mod.position = lambda: tuple(pos)
    mod.screenshot = lambda: Image.new("RGB", shot, (1, 2, 3))
    return mod


@pytest.fixture
def pg(monkeypatch):
    mod = fake_pyautogui()
    monkeypatch.setitem(sys.modules, "pyautogui", mod)
    return mod


def backend(platform):
    from ff.devices.desktop.pyauto import PyAutoGuiBackend

    return PyAutoGuiBackend(platform=platform)


def test_setup_turns_the_fail_safe_on(pg):
    backend("darwin")
    assert pg.FAILSAFE is True and pg.PAUSE == 0.0


def test_retina_screenshot_is_resized_to_the_pointer_grid(pg):
    b = backend("darwin")
    assert b.screen_size() == (1440, 900)
    assert b.screenshot().size == (1440, 900)


def test_click_holds_modifiers_and_releases_them(pg):
    b = backend("darwin")
    b.click(10, 20, "right", 2, ("ctrl", "super"))
    names = [c[0] for c in pg.calls]
    assert names == ["keyDown", "keyDown", "click", "keyUp", "keyUp"]
    assert pg.calls[1][1] == ("command",) and pg.calls[3][1] == ("command",)
    assert pg.calls[2][2] == {"x": 10, "y": 20, "clicks": 2, "interval": 0.05, "button": "right"}
    assert b.cursor() == (10, 20)


def test_super_is_win_on_windows(pg):
    b = backend("win32")
    b.key(parse_keys("super+e escape"), repeat=2)
    assert [(c[0], c[1]) for c in pg.calls] == [
        ("hotkey", ("win", "e")), ("press", ("esc",)), ("hotkey", ("win", "e")), ("press", ("esc",)),
    ]


def test_scroll_and_drag(pg):
    b = backend("linux")
    b.scroll(5, 6, "down", 3)
    b.scroll(5, 6, "left", 2)
    b.drag([(0, 0), (10, 10), (20, 20)])
    names = [c[0] for c in pg.calls]
    assert names == ["moveTo", "scroll", "moveTo", "hscroll", "moveTo", "mouseDown", "moveTo", "moveTo", "mouseUp"]
    assert pg.calls[1][1] == (-3,) and pg.calls[3][1] == (-2,)


def test_typing_refuses_characters_it_cannot_press(pg):
    b = backend("win32")
    b.type_text("hello\n")
    assert pg.calls[-1][0] == "write"
    with pytest.raises(BackendError, match="ASCII"):
        b.type_text("नमस्ते")


def test_fail_safe_becomes_a_readable_error(pg):
    def boom(*a, **k):
        raise FailSafe("corner")

    pg.moveTo = boom
    with pytest.raises(BackendError, match="fail-safe"):
        backend("darwin").move(1, 1)


def test_hold_key_releases_on_time(pg):
    b = backend("darwin")
    b.hold_key("shift", 0.01)
    assert [c[0] for c in pg.calls] == ["keyDown", "keyUp"]


def test_no_window_query_and_no_tree_outside_windows(pg):
    b = backend("darwin")
    assert b.active_window() == {"title": "", "app": ""}
    assert b.elements() == []


def test_missing_pyautogui_is_reported(monkeypatch):
    monkeypatch.setitem(sys.modules, "pyautogui", None)
    with pytest.raises(BackendError, match="pip install pyautogui"):
        backend("darwin")


def test_drive_mode_runs_the_actor_on_pyautogui(pg):
    from ff.devices.desktop import DesktopActor, specs
    from ff.tools.spec import ToolContext

    actor = DesktopActor(backend("darwin"), mode="drive", drive_enabled=True, settle=0)
    try:
        tools = {s.name: s for s in specs(actor)}
        ctx = ToolContext(run_id="r", task_id="t", agent="a")
        obs = tools["computer.screenshot"].handler(ctx, {})
        assert (obs["width"], obs["height"]) == (1280, 800) and obs["mode"] == "drive"
        tools["computer.click"].handler(ctx, {"coordinate": [640, 400]})
        click = next(c for c in pg.calls if c[0] == "click")
        assert (click[2]["x"], click[2]["y"]) == (720, 450)  # 1440x900 scaled to WXGA and back
    finally:
        actor.close()

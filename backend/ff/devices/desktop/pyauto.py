"""Windows and macOS backend over PyAutoGUI (imported only when this backend is built).

PyAutoGUI keeps its fail-safe on: slamming the mouse into a screen corner aborts the action, which
the actor reports as a pause. On macOS with a Retina screen the screenshot has twice the pixels of
the pointer grid; it is resized to ``screen_size()`` so a point read off it is a point to click.

The accessibility tree is read through UI Automation (the ``uiautomation`` package) on Windows when
it is installed. On macOS ``elements()`` is empty and the agent works from coordinates.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import time
from typing import Any, Sequence

from PIL import Image

from .backend import BUTTONS, DIRECTIONS, BackendError, Button, Direction, Element, Point

_BASE_KEYS: dict[str, str] = {
    "ctrl": "ctrl", "alt": "alt", "shift": "shift", "enter": "enter", "escape": "esc",
    "tab": "tab", "backspace": "backspace", "delete": "delete", "insert": "insert",
    "home": "home", "end": "end", "pageup": "pageup", "pagedown": "pagedown", "up": "up",
    "down": "down", "left": "left", "right": "right", "space": "space",
    "printscreen": "printscreen", "capslock": "capslock", "menu": "apps", "numlock": "numlock",
    "scrolllock": "scrolllock", "pause": "pause",
} | {f"f{n}": f"f{n}" for n in range(1, 25)}

UIA_MAX_NODES = 3000
UIA_MAX_DEPTH = 25
_UIA_ROLES = {
    "ButtonControl": "button", "CheckBoxControl": "checkbox", "RadioButtonControl": "radio",
    "MenuItemControl": "menuitem", "ComboBoxControl": "combobox", "EditControl": "textbox",
    "HyperlinkControl": "link", "TabItemControl": "tab", "ListItemControl": "listitem",
    "TreeItemControl": "treeitem", "SpinnerControl": "spinbutton", "SliderControl": "slider",
    "SplitButtonControl": "button", "DataItemControl": "cell",
}


class PyAutoGuiBackend:
    name = "pyautogui"

    def __init__(self, platform: str | None = None):
        try:
            import pyautogui  # type: ignore[import-not-found]
        except Exception as exc:  # noqa: BLE001 - missing, or no display to attach to
            raise BackendError(
                f"pyautogui is not available ({exc}); install it with pip install pyautogui "
                "to drive this computer's own screen."
            ) from None
        self._pg = pyautogui
        self.platform = platform or sys.platform
        pyautogui.FAILSAFE = True
        # The actor waits for the screen to settle itself; PyAutoGUI's own pause would double it.
        pyautogui.PAUSE = 0.0
        self._failsafe = getattr(pyautogui, "FailSafeException", None)

    # --- helpers ---------------------------------------------------------------------------------

    def _call(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            if self._failsafe is not None and isinstance(exc, self._failsafe):
                raise BackendError(
                    "PyAutoGUI fail-safe: the mouse was moved into a screen corner, so the action "
                    "stopped. Move it away from the corner and resume."
                ) from None
            raise BackendError(f"{getattr(fn, '__name__', 'pyautogui')} failed: {exc}") from None

    def keyname(self, name: str) -> str:
        if name == "super":
            return "command" if self.platform == "darwin" else "win"
        if name in _BASE_KEYS:
            return _BASE_KEYS[name]
        if len(name) == 1:
            return name
        raise BackendError(f"No PyAutoGUI key for {name!r}.")

    # --- contract --------------------------------------------------------------------------------

    def screen_size(self) -> tuple[int, int]:
        size = self._call(self._pg.size)
        return int(size[0]), int(size[1])

    def screenshot(self) -> Image.Image:
        img = self._call(self._pg.screenshot).convert("RGB")
        size = self.screen_size()
        if img.size != size:
            img = img.resize(size, Image.Resampling.LANCZOS)
        return img

    def move(self, x: int, y: int) -> None:
        self._call(self._pg.moveTo, int(x), int(y))

    def click(self, x: int, y: int, button: Button = "left", count: int = 1,
              modifiers: Sequence[str] = ()) -> None:
        if button not in BUTTONS:
            raise BackendError(f"Unknown button {button!r}.")
        held: list[str] = []
        try:
            for mod in modifiers:
                name = self.keyname(mod)
                self._call(self._pg.keyDown, name)
                held.append(name)
            self._call(self._pg.click, x=int(x), y=int(y), clicks=int(count), interval=0.05,
                       button=button)
        finally:
            for name in reversed(held):
                self._call(self._pg.keyUp, name)

    def mouse_down(self, button: Button = "left") -> None:
        self._call(self._pg.mouseDown, button=button)

    def mouse_up(self, button: Button = "left") -> None:
        self._call(self._pg.mouseUp, button=button)

    def drag(self, path: Sequence[Point], button: Button = "left") -> None:
        if len(path) < 2:
            raise BackendError("A drag needs at least a start and an end point.")
        first, *rest = path
        self.move(*first)
        self.mouse_down(button)
        try:
            for x, y in rest:
                self._call(self._pg.moveTo, int(x), int(y), duration=0.02)
        finally:
            self.mouse_up(button)

    def scroll(self, x: int, y: int, direction: Direction, amount: int) -> None:
        if direction not in DIRECTIONS:
            raise BackendError(f"Unknown scroll direction {direction!r}.")
        self.move(x, y)
        if direction in ("up", "down"):
            clicks = amount if direction == "up" else -amount
            self._call(self._pg.scroll, clicks, x=int(x), y=int(y))
        else:
            hscroll = getattr(self._pg, "hscroll", None)
            if hscroll is None:
                raise BackendError("Horizontal scrolling is not supported by this PyAutoGUI.")
            clicks = amount if direction == "right" else -amount
            self._call(hscroll, clicks, x=int(x), y=int(y))

    def type_text(self, text: str) -> None:
        # PyAutoGUI presses keys; characters with no key on the layout are dropped silently, so
        # refuse them rather than type a different text than the one the agent asked for.
        bad = sorted({c for c in text if not (c.isascii() and (c.isprintable() or c in "\n\t"))})
        if bad:
            raise BackendError(
                "This backend can only type plain ASCII text; these characters cannot be typed: "
                + " ".join(repr(c) for c in bad[:10])
            )
        self._call(self._pg.write, text, interval=0.012)

    def key(self, combos: Sequence[tuple[str, ...]], repeat: int = 1) -> None:
        names = [[self.keyname(k) for k in combo] for combo in combos]
        for _ in range(int(repeat)):
            for combo in names:
                if len(combo) == 1:
                    self._call(self._pg.press, combo[0])
                else:
                    self._call(self._pg.hotkey, *combo)
                time.sleep(0.02)

    def hold_key(self, key: str, seconds: float) -> None:
        name = self.keyname(key)
        self._call(self._pg.keyDown, name)
        try:
            time.sleep(max(0.0, seconds))
        finally:
            self._call(self._pg.keyUp, name)

    def cursor(self) -> Point:
        pos = self._call(self._pg.position)
        return int(pos[0]), int(pos[1])

    def active_window(self) -> dict[str, object]:
        getter = getattr(self._pg, "getActiveWindow", None)
        if getter is None:
            return {"title": "", "app": ""}
        try:
            win = getter()
        except Exception:  # noqa: BLE001 - window queries fail on some desktops; report unknown
            return {"title": "", "app": ""}
        title = getattr(win, "title", "") if win is not None else ""
        return {"title": str(title or ""), "app": ""}

    def elements(self) -> list[Element]:
        if self.platform.startswith("win"):
            return uia_elements()
        return []

    def open_app(self, name: str) -> None:
        if self.platform == "darwin":
            argv = ["open", "-a", name]
        else:
            path = shutil.which(name)
            if path is None:
                raise BackendError(f"No program named {name!r} is on PATH.")
            argv = [path]
        try:
            subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        except OSError as exc:
            raise BackendError(f"Could not open {name!r}: {exc}") from None


def uia_elements() -> list[Element]:
    """Controls of the foreground window through UI Automation; [] when it is unavailable."""
    try:
        import uiautomation as auto  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001
        return []
    out: list[Element] = []
    try:
        root = auto.GetForegroundControl()
        if root is None:
            return []
        app = str(getattr(root, "Name", "") or "")
        for count, (ctrl, _depth) in enumerate(auto.WalkControl(root, maxDepth=UIA_MAX_DEPTH)):
            if count >= UIA_MAX_NODES:
                break
            role = _UIA_ROLES.get(getattr(ctrl, "ControlTypeName", ""))
            if role is None or getattr(ctrl, "IsOffscreen", False):
                continue
            rect = ctrl.BoundingRectangle
            w, h = rect.right - rect.left, rect.bottom - rect.top
            if w <= 0 or h <= 0:
                continue
            states: set[str] = set()
            if getattr(ctrl, "HasKeyboardFocus", False):
                states.add("focused")
            if role == "textbox" and getattr(ctrl, "IsPassword", False):
                role = "password_text"
                states.add("password")
            out.append(Element(role, str(ctrl.Name or ""), (rect.left, rect.top, w, h),
                               frozenset(states), app))
    except Exception:  # noqa: BLE001 - COM errors while windows change: report what we have
        return out
    return out

"""Linux/X11 backend: xdotool for the pointer and keys, ImageMagick ``import`` for screenshots.

Every call runs a program with an argv list (never a shell), with ``DISPLAY`` set explicitly so a
sandbox display and the person's own display can never be confused, and with a timeout. A missing
program is reported by name with the package that provides it.

Commands follow Anthropic's computer-use reference: ``mousemove --sync``, ``click --repeat N
--delay 10``, drags as mousedown/mousemove/mouseup, ``type --delay 12 --`` in 50-character chunks,
scrolling as buttons 4-7, modifiers held with keydown/keyup around the click.

The accessibility tree comes from AT-SPI (``pyatspi``) when it is importable; otherwise
``elements()`` is empty and the agent works from coordinates.
"""
from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import time
from typing import Any, Sequence

from PIL import Image

from .backend import BUTTONS, DIRECTIONS, BackendError, Button, Direction, Element, Point

_BUTTON_NUMBER = {"left": "1", "middle": "2", "right": "3"}
_SCROLL_BUTTON = {"up": "4", "down": "5", "left": "6", "right": "7"}

#: Canonical key names (backend.parse_keys) to X keysyms.
_KEYSYMS: dict[str, str] = {
    "ctrl": "ctrl", "alt": "alt", "shift": "shift", "super": "super",
    "enter": "Return", "escape": "Escape", "tab": "Tab", "backspace": "BackSpace",
    "delete": "Delete", "insert": "Insert", "home": "Home", "end": "End", "pageup": "Page_Up",
    "pagedown": "Page_Down", "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "space": "space", "printscreen": "Print", "capslock": "Caps_Lock", "menu": "Menu",
    "numlock": "Num_Lock", "scrolllock": "Scroll_Lock", "pause": "Pause",
    "`": "grave", "-": "minus", "=": "equal", "[": "bracketleft", "]": "bracketright",
    "\\": "backslash", ";": "semicolon", "'": "apostrophe", ",": "comma", ".": "period",
    "/": "slash", "~": "asciitilde", "!": "exclam", "@": "at", "#": "numbersign",
    "$": "dollar", "%": "percent", "^": "asciicircum", "&": "ampersand", "*": "asterisk",
    "(": "parenleft", ")": "parenright", "_": "underscore", "+": "plus", "{": "braceleft",
    "}": "braceright", "|": "bar", ":": "colon", '"': "quotedbl", "<": "less", ">": "greater",
    "?": "question",
} | {f"f{n}": f"F{n}" for n in range(1, 25)}

TYPE_CHUNK = 50
TYPE_DELAY_MS = 12

_INSTALL_HINT = {
    "xdotool": "apt install xdotool",
    "import": "apt install imagemagick",
}


def keysym(name: str) -> str:
    """The X keysym for one canonical key name."""
    if name in _KEYSYMS:
        return _KEYSYMS[name]
    if len(name) == 1 and name.isalnum():
        return name
    raise BackendError(f"No X keysym for key {name!r}.")


class X11Backend:
    name = "x11"

    def __init__(self, display: str, *, xdotool: str = "xdotool", import_bin: str = "import",
                 timeout: float = 10.0, env: dict[str, str] | None = None):
        if not re.fullmatch(r"[A-Za-z0-9.\-_]*:\d+(\.\d+)?", display):
            raise ValueError(f"not an X display name: {display!r}")
        self.display = display
        self._xdotool = xdotool
        self._import = import_bin
        self.timeout = timeout
        base = dict(env if env is not None else os.environ)
        base["DISPLAY"] = display
        base.pop("WAYLAND_DISPLAY", None)
        self._env = base

    @staticmethod
    def available(xdotool: str = "xdotool", import_bin: str = "import") -> bool:
        return shutil.which(xdotool) is not None and shutil.which(import_bin) is not None

    # --- process plumbing ------------------------------------------------------------------------

    def _run(self, argv: Sequence[str], *, timeout: float | None = None) -> bytes:
        program = argv[0]
        try:
            done = subprocess.run(
                list(argv), env=self._env, stdin=subprocess.DEVNULL, capture_output=True,
                timeout=timeout or self.timeout, check=False,
            )
        except FileNotFoundError:
            short = os.path.basename(program)
            hint = _INSTALL_HINT.get(short, "install it")
            raise BackendError(
                f"{short} is not installed ({hint}); the X11 desktop needs it. "
                "Use the dry-run mode until it is."
            ) from None
        except subprocess.TimeoutExpired:
            raise BackendError(
                f"{os.path.basename(program)} did not finish within {timeout or self.timeout:.0f} s "
                f"on display {self.display}."
            ) from None
        if done.returncode != 0:
            err = done.stderr.decode("utf-8", "replace").strip().splitlines()
            reason = err[-1] if err else f"exit status {done.returncode}"
            raise BackendError(f"{os.path.basename(program)} failed on {self.display}: {reason}")
        return done.stdout

    def _xdo(self, *args: str, timeout: float | None = None) -> str:
        return self._run([self._xdotool, *args], timeout=timeout).decode("utf-8", "replace")

    # --- screen ----------------------------------------------------------------------------------

    def screen_size(self) -> tuple[int, int]:
        out = self._xdo("getdisplaygeometry").split()
        if len(out) != 2 or not all(p.isdigit() for p in out):
            raise BackendError(f"xdotool getdisplaygeometry gave {' '.join(out)!r}")
        return int(out[0]), int(out[1])

    def screenshot(self) -> Image.Image:
        data = self._run([self._import, "-window", "root", "png:-"], timeout=max(self.timeout, 15.0))
        try:
            img = Image.open(io.BytesIO(data))
            img.load()
        except Exception as exc:  # noqa: BLE001 - any decode failure is the same failure to the agent
            raise BackendError(f"Could not read the screenshot from import: {exc}") from None
        return img.convert("RGB")

    # --- pointer ---------------------------------------------------------------------------------

    def _goto(self, x: int, y: int) -> list[str]:
        """xdotool arguments that move the pointer to (x, y) and wait until it is there.

        ``mousemove --sync`` waits for a motion event, and can wait forever when the pointer is
        already at the target, so a move to the current spot is left out.
        """
        if self.cursor() == (int(x), int(y)):
            return []
        return ["mousemove", "--sync", str(int(x)), str(int(y))]

    def move(self, x: int, y: int) -> None:
        args = self._goto(x, y)
        if args:
            self._xdo(*args)

    def _hold(self, modifiers: Sequence[str]) -> list[str]:
        syms = [keysym(m) for m in modifiers]
        if syms:
            self._xdo("keydown", *syms)
        return syms

    def _release(self, syms: list[str]) -> None:
        if syms:
            self._xdo("keyup", *reversed(syms))

    def click(self, x: int, y: int, button: Button = "left", count: int = 1,
              modifiers: Sequence[str] = ()) -> None:
        if button not in BUTTONS:
            raise BackendError(f"Unknown button {button!r}; use left, middle or right.")
        if not 1 <= count <= 3:
            raise BackendError("count must be 1, 2 or 3.")
        held = self._hold(modifiers)
        try:
            self._xdo(*self._goto(x, y),
                      "click", "--repeat", str(count), "--delay", "10", _BUTTON_NUMBER[button])
        finally:
            self._release(held)

    def mouse_down(self, button: Button = "left") -> None:
        self._xdo("mousedown", _BUTTON_NUMBER[button])

    def mouse_up(self, button: Button = "left") -> None:
        self._xdo("mouseup", _BUTTON_NUMBER[button])

    def drag(self, path: Sequence[Point], button: Button = "left") -> None:
        if len(path) < 2:
            raise BackendError("A drag needs at least a start and an end point.")
        first, *rest = path
        self.move(*first)
        self.mouse_down(button)
        try:
            last = (int(first[0]), int(first[1]))
            for x, y in rest:
                if (int(x), int(y)) == last:
                    continue
                self._xdo("mousemove", "--sync", str(int(x)), str(int(y)))
                last = (int(x), int(y))
                time.sleep(0.01)
        finally:
            self.mouse_up(button)

    def scroll(self, x: int, y: int, direction: Direction, amount: int) -> None:
        if direction not in DIRECTIONS:
            raise BackendError(f"Unknown scroll direction {direction!r}.")
        self._xdo(*self._goto(x, y),
                  "click", "--repeat", str(int(amount)), "--delay", "20", _SCROLL_BUTTON[direction])

    def cursor(self) -> Point:
        fields = _shell_fields(self._xdo("getmouselocation", "--shell"))
        try:
            return int(fields["X"]), int(fields["Y"])
        except (KeyError, ValueError):
            raise BackendError("xdotool getmouselocation gave no X/Y.") from None

    # --- keyboard --------------------------------------------------------------------------------

    def type_text(self, text: str) -> None:
        for start in range(0, len(text), TYPE_CHUNK):
            chunk = text[start:start + TYPE_CHUNK]
            budget = self.timeout + len(chunk) * TYPE_DELAY_MS / 1000 * 4
            self._xdo("type", "--delay", str(TYPE_DELAY_MS), "--", chunk, timeout=budget)

    def key(self, combos: Sequence[tuple[str, ...]], repeat: int = 1) -> None:
        names = ["+".join(keysym(k) for k in combo) for combo in combos]
        budget = self.timeout + repeat * len(names) * 0.06
        self._xdo("key", "--repeat", str(int(repeat)), "--delay", "50", "--", *names, timeout=budget)

    def hold_key(self, key: str, seconds: float) -> None:
        sym = keysym(key)
        self._xdo("keydown", sym)
        try:
            time.sleep(max(0.0, seconds))
        finally:
            self._xdo("keyup", sym)

    # --- windows and apps ------------------------------------------------------------------------

    def _window_info(self, wid: str) -> dict[str, object] | None:
        try:
            title = self._xdo("getwindowname", wid).strip()
        except BackendError:
            return None
        info: dict[str, object] = {"title": title, "app": "", "id": wid}
        try:
            pid = int(self._xdo("getwindowpid", wid).strip())
        except (BackendError, ValueError):
            return info
        info["pid"] = pid
        try:
            with open(f"/proc/{pid}/comm", encoding="utf-8") as fh:
                info["app"] = fh.read().strip()
        except OSError:
            pass
        return info

    def active_window(self) -> dict[str, object]:
        """The focused top-level window: from the window manager, else the top window under the pointer.

        A bare Xvfb has no window manager (no _NET_ACTIVE_WINDOW, focus is PointerRoot), and there
        the window that receives keys is the one under the pointer.
        """
        for args in (("getactivewindow",), ("getwindowfocus",)):
            try:
                wid = self._xdo(*args).strip()
            except BackendError:
                continue
            if wid.isdigit() and int(wid) > 1:
                info = self._window_info(wid)
                if info is not None:
                    return info
        try:
            px, py = self.cursor()
            ids = self._xdo("search", "--onlyvisible", "--maxdepth", "1", "--name", "").split()
        except BackendError:
            return {"title": "", "app": ""}
        # XQueryTree order is bottom to top, so the last match is the topmost window.
        for wid in reversed(ids):
            try:
                geo = _shell_fields(self._xdo("getwindowgeometry", "--shell", wid))
                x, y, w, h = (int(geo[k]) for k in ("X", "Y", "WIDTH", "HEIGHT"))
            except (BackendError, KeyError, ValueError):
                continue
            if x <= px < x + w and y <= py < y + h:
                info = self._window_info(wid)
                if info is not None:
                    return info
        return {"title": "", "app": ""}

    def elements(self) -> list[Element]:
        return atspi_elements()

    def open_app(self, name: str) -> None:
        path = shutil.which(name, path=self._env.get("PATH"))
        if path is None:
            raise BackendError(f"No program named {name!r} is installed.")
        # Its own session, so signals meant for this process group (Ctrl+C on the server) skip it.
        subprocess.Popen(
            [path], env=self._env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
        )


def _shell_fields(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out[key.strip()] = value.strip()
    return out


# --- AT-SPI ---------------------------------------------------------------------------------------

_ATSPI_ROLES = {
    "push button": "button", "toggle button": "toggle", "check box": "checkbox",
    "radio button": "radio", "menu item": "menuitem", "check menu item": "menuitem",
    "radio menu item": "menuitem", "menu": "menu", "combo box": "combobox", "text": "textbox",
    "entry": "textbox", "password text": "password_text", "link": "link", "page tab": "tab",
    "list item": "listitem", "tree item": "treeitem", "spin button": "spinbutton",
    "slider": "slider", "icon": "icon", "table cell": "cell",
}
ATSPI_MAX_NODES = 4000
ATSPI_MAX_SECONDS = 2.0


def atspi_elements() -> list[Element]:
    """Interactive, showing controls of every desktop app, via AT-SPI; [] when it is unavailable."""
    try:
        import pyatspi  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001 - a broken gi install raises ImportError or worse
        return []
    out: list[Element] = []
    deadline = time.monotonic() + ATSPI_MAX_SECONDS
    seen = 0
    try:
        desktop = pyatspi.Registry.getDesktop(0)
        stack: list[tuple[Any, str, int]] = [(app, getattr(app, "name", "") or "", 0) for app in desktop]
        while stack and seen < ATSPI_MAX_NODES and time.monotonic() < deadline:
            node, app, depth = stack.pop()
            seen += 1
            try:
                state = node.getState()
                if not state.contains(pyatspi.STATE_SHOWING):
                    continue
                role = _ATSPI_ROLES.get(node.getRoleName())
                if role is not None:
                    ext = node.queryComponent().getExtents(pyatspi.DESKTOP_COORDS)
                    if ext.width > 0 and ext.height > 0:
                        states = {"focused"} if state.contains(pyatspi.STATE_FOCUSED) else set()
                        if role == "password_text":
                            states.add("password")
                        out.append(Element(role, node.name or "", (ext.x, ext.y, ext.width, ext.height),
                                           frozenset(states), app))
                if depth < 40:
                    stack.extend((child, app, depth + 1) for child in node if child is not None)
            except Exception:  # noqa: BLE001 - nodes vanish while we walk; skip them
                continue
    except Exception:  # noqa: BLE001 - no accessibility bus: behave as if there is no tree
        return []
    return out

"""The contract every desktop backend meets, and the key grammar they share.

Coordinates here are *screen* coordinates: the pixel grid the backend's pointer moves on, with the
origin at the top-left of the primary screen. ``screenshot()`` returns an image in that same grid,
so a point read off the screenshot is a point the pointer can be sent to. Scaling to the smaller
picture the model sees happens above this layer (``scaling.py``).

Keys are written the way people write shortcuts: ``"ctrl+s"``, ``"alt+f4"``, ``"Return"``,
``"ctrl+shift+t escape"`` (combos separated by spaces are pressed one after another). ``parse_keys``
turns that into canonical names, which each backend maps to its own (xdotool keysyms, pyautogui
names), and which the safety gate classifies, so the same rule holds on every platform.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol, Sequence, runtime_checkable

from PIL import Image

from ff.tools.spec import ToolError

Button = Literal["left", "middle", "right"]
Direction = Literal["up", "down", "left", "right"]
Point = tuple[int, int]
#: x, y, width, height in screen pixels.
BBox = tuple[int, int, int, int]

BUTTONS: tuple[str, ...] = ("left", "middle", "right")
DIRECTIONS: tuple[str, ...] = ("up", "down", "left", "right")


class BackendError(ToolError):
    """The backend could not carry out an action (a missing program, a failed X call)."""


@dataclass(frozen=True)
class Element:
    """One control from the platform's accessibility tree, in screen pixels."""

    role: str
    name: str
    bbox: BBox
    states: frozenset[str] = field(default_factory=frozenset)
    app: str = ""

    def contains(self, x: int, y: int) -> bool:
        bx, by, bw, bh = self.bbox
        return bx <= x < bx + bw and by <= y < by + bh

    @property
    def area(self) -> int:
        return self.bbox[2] * self.bbox[3]

    @property
    def is_password(self) -> bool:
        return "password" in self.role.lower() or "password" in self.states

    @property
    def focused(self) -> bool:
        return "focused" in self.states


@runtime_checkable
class DesktopBackend(Protocol):
    """What the actor needs from a platform. Every method may raise ``BackendError``."""

    #: Short name shown in observations and errors ("x11", "dry_run", "pyautogui").
    name: str

    def screen_size(self) -> tuple[int, int]: ...

    def screenshot(self) -> Image.Image: ...

    def move(self, x: int, y: int) -> None: ...

    def click(self, x: int, y: int, button: Button = "left", count: int = 1,
              modifiers: Sequence[str] = ()) -> None: ...

    def mouse_down(self, button: Button = "left") -> None: ...

    def mouse_up(self, button: Button = "left") -> None: ...

    def drag(self, path: Sequence[Point], button: Button = "left") -> None: ...

    def scroll(self, x: int, y: int, direction: Direction, amount: int) -> None: ...

    def type_text(self, text: str) -> None: ...

    def key(self, combos: Sequence[tuple[str, ...]], repeat: int = 1) -> None: ...

    def hold_key(self, key: str, seconds: float) -> None: ...

    def cursor(self) -> Point: ...

    def active_window(self) -> dict[str, object]: ...

    def elements(self) -> list[Element]: ...

    def open_app(self, name: str) -> None: ...


# --- keys -----------------------------------------------------------------------------------------

MODIFIERS: frozenset[str] = frozenset({"ctrl", "alt", "shift", "super"})

NAMED_KEYS: frozenset[str] = frozenset(
    {
        "enter", "escape", "tab", "backspace", "delete", "insert", "home", "end", "pageup",
        "pagedown", "up", "down", "left", "right", "space", "printscreen", "capslock", "menu",
        "numlock", "scrolllock", "pause",
    }
    | {f"f{n}" for n in range(1, 25)}
)

#: Single printable characters a combo may name directly (letters, digits and US punctuation).
PRINTABLE: frozenset[str] = frozenset(
    "abcdefghijklmnopqrstuvwxyz0123456789`-=[]\\;',./~!@#$%^&*()_+{}|:\"<>?"
)

_ALIASES: dict[str, str] = {
    "control": "ctrl", "ctl": "ctrl", "ctrl_l": "ctrl", "ctrl_r": "ctrl", "control_l": "ctrl",
    "control_r": "ctrl", "option": "alt", "opt": "alt", "alt_l": "alt", "alt_r": "alt",
    "shift_l": "shift", "shift_r": "shift", "cmd": "super", "command": "super", "meta": "super",
    "win": "super", "windows": "super", "super_l": "super", "super_r": "super",
    "return": "enter", "kp_enter": "enter", "esc": "escape", "back_space": "backspace",
    "bksp": "backspace", "del": "delete", "ins": "insert", "page_up": "pageup", "prior": "pageup",
    "pgup": "pageup", "page_down": "pagedown", "next": "pagedown", "pgdn": "pagedown",
    "arrowup": "up", "arrowdown": "down", "arrowleft": "left", "arrowright": "right",
    "print": "printscreen", "prtsc": "printscreen", "caps_lock": "capslock", "num_lock": "numlock",
    "scroll_lock": "scrolllock", "spacebar": "space", "plus": "+", "minus": "-", "equal": "=",
    "comma": ",", "period": ".", "slash": "/", "backslash": "\\", "semicolon": ";",
    "apostrophe": "'", "grave": "`", "bracketleft": "[", "bracketright": "]",
}

MAX_COMBOS = 16


def _canonical(token: str) -> str:
    raw = token.strip()
    if len(raw) == 1:
        low = raw.lower()
        if low in PRINTABLE:
            return low
        raise ToolError(f"Key {raw!r} cannot be pressed; use computer.type for text.")
    low = raw.lower()
    low = _ALIASES.get(low, low)
    if low in MODIFIERS or low in NAMED_KEYS or (len(low) == 1 and low in PRINTABLE):
        return low
    raise ToolError(
        f"Unknown key {raw!r}. Use names like ctrl, alt, shift, super (cmd), enter, escape, tab, "
        "backspace, delete, home, end, pageup, pagedown, up, down, left, right, space, f1-f24, "
        "or a single character, joined with + (e.g. ctrl+shift+t)."
    )


def parse_combo(combo: str) -> tuple[str, ...]:
    """``"Ctrl+Shift+T"`` -> ``("ctrl", "shift", "t")``. A literal plus is written ``plus``."""
    text = combo.strip()
    if not text:
        raise ToolError("Empty key combination.")
    if text == "+":
        return ("+",)
    parts = text.split("+")
    if any(p == "" for p in parts):
        raise ToolError(f"Malformed key combination {combo!r}; write a plus key as 'plus'.")
    keys = tuple(_canonical(p) for p in parts)
    if len(set(keys)) != len(keys):
        raise ToolError(f"Key combination {combo!r} names a key twice.")
    # Modifiers first, in a fixed order, so "shift+ctrl+t" and "ctrl+shift+t" are the same combo.
    mods = tuple(m for m in ("ctrl", "alt", "shift", "super") if m in keys)
    rest = tuple(k for k in keys if k not in MODIFIERS)
    if len(rest) > 1:
        raise ToolError(
            f"Key combination {combo!r} holds more than one non-modifier key; "
            "separate keys pressed in turn with a space."
        )
    return mods + rest


def parse_keys(keys: str) -> list[tuple[str, ...]]:
    """Split a key string into combos pressed in order: ``"ctrl+a delete"`` -> two combos."""
    if not isinstance(keys, str) or not keys.strip():
        raise ToolError("keys must be a non-empty string such as 'ctrl+s' or 'enter'.")
    combos = [parse_combo(c) for c in keys.split()]
    if len(combos) > MAX_COMBOS:
        raise ToolError(f"At most {MAX_COMBOS} key combinations per call.")
    return combos


def combo_text(combo: Sequence[str]) -> str:
    return "+".join(combo)

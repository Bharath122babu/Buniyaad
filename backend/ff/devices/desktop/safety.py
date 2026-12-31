"""What the agent may do on a desktop without asking, and when it must stop.

``SafetyGate`` classifies a planned action from what can be seen: the active window's title, the
control under the target (when the accessibility tree names it) and the text to be typed. It
returns a ``Verdict`` (the founder's yes is needed: the handler raises ``NeedsApproval``) or None,
and raises ``ToolError`` for what is never done (typing identity or bank numbers, typing into a
password field: she types passwords herself, with or without a yes).

Terminal emulators (xterm, gnome-terminal, konsole, Windows Terminal, cmd, PowerShell, Terminal.app,
iTerm and the like, see ``is_terminal_window``) run whatever line is typed into them when Enter is
pressed, so the actor treats Enter there (a typed newline, Return, Enter, KP_Enter, ctrl+j, ctrl+m)
as running a command: it waits for her yes and shows the exact text typed so far (``terminal_command``).
Terminals are also never on the "open without asking" list unless the server allows it
(``allow_terminals``, FF_DESKTOP_ALLOW_TERMINALS=1), and even then each command waits for her yes.

``PauseGuard`` gives the person the last word: when they move their own mouse between two agent
actions, or press the UI's Esc/Stop, the device pauses until they resume it.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import Iterable, Sequence

from ff.tools.spec import ToolError

from .backend import Element, Point


@dataclass(frozen=True)
class Verdict:
    title: str
    detail: str


class Paused(ToolError):
    """The desktop is paused by the person; nothing runs until they resume it."""


# --- controls ------------------------------------------------------------------------------------

_RISKY_CONTROL = re.compile(
    r"\b("
    r"send|submit|pay|pay now|buy|buy now|purchase|place order|checkout|check out|"
    r"delete|remove|erase|discard|empty trash|uninstall|"
    r"confirm|accept|i accept|agree|i agree|accept terms|"
    r"sign in|signin|sign-in|log in|login|log-in|sign up|signup|register|"
    r"transfer|publish|"
    r"quit|exit|close window|close app|close application|close tab"
    r")\b",
    re.IGNORECASE,
)
#: A control named exactly "Close" or "X" on a title bar closes a window (and may lose work).
_CLOSE_EXACT = re.compile(r"^\s*(close|x|×)\s*$", re.IGNORECASE)
_CLICKABLE_ROLES = {"button", "toggle", "menuitem", "link", "checkbox", "radio", "listitem",
                    "tab", "icon", "cell", "treeitem"}

#: Windows where a click whose target we cannot name may pay, sign in or delete.
_RISKY_WINDOW = re.compile(
    r"\b(checkout|payment|pay|billing|net ?banking|bank|upi|wallet|sign in|log in|login|"
    r"password|delete|confirm)\b",
    re.IGNORECASE,
)

# --- keys ----------------------------------------------------------------------------------------

#: Canonical combos (modifiers in ctrl, alt, shift, super order) and why they need a yes.
_RISKY_COMBOS: dict[tuple[str, ...], str] = {
    ("alt", "f4"): "closes the window",
    ("ctrl", "q"): "quits the app",
    ("super", "q"): "quits the app",
    ("ctrl", "shift", "q"): "quits the app or logs out",
    ("ctrl", "w"): "closes the tab or window",
    ("ctrl", "shift", "w"): "closes the window",
    ("super", "w"): "closes the window",
    ("shift", "delete"): "deletes permanently",
    ("super", "backspace"): "deletes the selected files",
    ("ctrl", "alt", "delete"): "opens the system's security screen",
    ("ctrl", "alt", "backspace"): "kills the graphical session",
    ("super", "l"): "locks the screen",
    ("ctrl", "super", "q"): "locks the screen",
}

# --- terminal emulators ---------------------------------------------------------------------------

#: Program names (an X11 window's process name, a bare command, or an .exe/.app name) of terminal emulators.
TERMINAL_APPS = frozenset({
    "xterm", "uxterm", "rxvt", "urxvt", "rxvt-unicode", "gnome-terminal", "gnome-terminal-server", "konsole",
    "alacritty", "kitty", "terminator", "xfce4-terminal", "wezterm", "wezterm-gui", "tilix", "lxterminal",
    "mate-terminal", "qterminal", "foot", "footclient", "st", "sakura", "terminology", "guake", "tilda",
    "yakuake", "cool-retro-term", "ghostty", "hyper", "warp", "eterm", "aterm", "kgx", "ptyxis",
    "windowsterminal", "wt", "openconsole", "conhost", "cmd", "powershell", "powershell_ise", "pwsh",
    "terminal", "iterm", "iterm2",
})
#: Window titles that name a terminal emulator.
_TERMINAL_NAME = re.compile(r"\b(xterm|uxterm|urxvt|konsole|alacritty|kitty|terminator|wezterm|tilix|terminal|"
                            r"powershell|pwsh|command prompt|cmd\.exe|iterm2?|ghostty)\b", re.IGNORECASE)
#: Titles a terminal shows when its program is unknown (Windows, macOS): a prompt like "user@host: ~/dir", a shell.
_SHELL_TITLE = re.compile(r"^[\w.-]+@[\w.-]+:\s*[~/]|(^|[\s—-])-?(bash|zsh|fish|sh|dash|ksh|tcsh)(\s|$|—)",
                          re.IGNORECASE)


def _program(name: str) -> str:
    base = re.split(r"[\\/]", name.strip().lower())[-1]
    for suffix in (".exe", ".app"):
        base = base.removesuffix(suffix)
    return base


def is_terminal_app(name: str) -> bool:
    """Is ``name`` (a program or app name) a terminal emulator? An X11 process name is cut at 15
    characters, so "gnome-terminal-" counts too."""
    base = _program(name)
    return base in TERMINAL_APPS or base.startswith(("gnome-terminal", "xfce4-terminal", "windowsterminal"))


def is_terminal_window(window: dict[str, object]) -> bool:
    """Could keys sent to this window run shell commands? True for a known terminal emulator (by its
    program, or a title naming one), for a window of an unknown program whose title looks like a shell, and
    for a window nothing is known about (no program and no title), since then it cannot be ruled out."""
    app = str(window.get("app") or "").strip()
    title = str(window.get("title") or "").strip()
    if not app and not title:
        return True
    if app and is_terminal_app(app):
        return True
    if _TERMINAL_NAME.search(title):
        return True
    return not app and bool(_SHELL_TITLE.search(title))


#: A combo that sends a line to a terminal: Enter in any form, or ctrl+j / ctrl+m (line feed, carriage return).
def is_submit(combo: Sequence[str]) -> bool:
    keys = tuple(combo)
    return bool(keys) and (keys[-1] == "enter" or keys in (("ctrl", "j"), ("ctrl", "m")))


# --- identity numbers ----------------------------------------------------------------------------

_AADHAAR = re.compile(r"(?<![\d+])(?<!\d[ -])[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?![ -]?\d)")
_PAN = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{3}[PCHFATBLJGpchfatbljg][A-Za-z]\d{4}[A-Za-z](?![A-Za-z0-9])")
_IFSC = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{4}0[A-Za-z0-9]{6}(?![A-Za-z0-9])")
_SSN = re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")
#: Runs of 11-19 digits, optionally grouped by spaces or dashes: bank accounts and card numbers.
#: Ten-digit runs (Indian mobile numbers) are allowed, and so is a number written after "+" (a phone
#: number with its country code).
_LONG_DIGITS = re.compile(r"(?<![\d+])\d(?:[ -]?\d){10,18}(?!\d)")


def identity_number_kind(text: str) -> str | None:
    """Name the kind of identity or bank number in ``text``, or None."""
    if _AADHAAR.search(text):
        return "an Aadhaar number"
    if _PAN.search(text):
        return "a PAN"
    if _IFSC.search(text):
        return "a bank IFSC code"
    if _SSN.search(text):
        return "a social security number"
    for match in _LONG_DIGITS.finditer(text):
        digits = re.sub(r"\D", "", match.group())
        return "a card number" if _luhn(digits) and 13 <= len(digits) <= 19 else "a bank account number"
    return None


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _describe(el: Element) -> str:
    return f"the {el.role} {el.name!r}" if el.name else f"a {el.role}"


class SafetyGate:
    def __init__(self, *, allowed_apps: Iterable[str] = (), allow_terminals: bool = False):
        #: Apps the founder allowed to be opened without asking (bare program names). A terminal emulator is
        #: kept off this list unless ``allow_terminals``: it runs any command typed into it.
        self.allow_terminals = allow_terminals
        self.allowed_apps = frozenset(a.lower() for a in allowed_apps if allow_terminals or not is_terminal_app(a))

    def check_click(self, target: Element | None, window_title: str, *, button: str = "left") -> Verdict | None:
        where = f" in {window_title!r}" if window_title else ""
        if target is not None:
            name = target.name.strip()
            if target.role in _CLICKABLE_ROLES or target.role.endswith("button"):
                if _RISKY_CONTROL.search(name) or _CLOSE_EXACT.match(name):
                    return Verdict(
                        f"Click {name!r}?",
                        f"The agent wants to click {_describe(target)}{where}. That control can "
                        "send, pay, delete, sign in, accept terms or close an app, so it waits for "
                        "your yes.",
                    )
            return None
        if window_title and _RISKY_WINDOW.search(window_title):
            return Verdict(
                f"Click in {window_title!r}?",
                f"The agent wants to click a control it cannot name in the window {window_title!r}, "
                "which looks like a payment, sign-in or delete screen. It waits for your yes.",
            )
        return None

    def check_drop(self, target: Element | None, window_title: str) -> Verdict | None:
        """A drag that ends on a trash can or a risky control deletes or triggers it."""
        if target is None:
            return None
        name = target.name.strip()
        if re.search(r"\b(trash|bin|recycle|wastebasket)\b", name, re.IGNORECASE) or _RISKY_CONTROL.search(name):
            where = f" in {window_title!r}" if window_title else ""
            return Verdict(
                f"Drop onto {name!r}?",
                f"The agent wants to drag something onto {_describe(target)}{where}, which can "
                "delete or send it. It waits for your yes.",
            )
        return None

    def check_type(self, text: str, focused: Element | None, window_title: str) -> Verdict | None:
        kind = identity_number_kind(text)
        if kind is not None:
            raise ToolError(
                f"Refused: the text looks like {kind}. Identity and bank numbers are never typed "
                "by the agent; the founder enters them."
            )
        where = f" in {window_title!r}" if window_title else ""
        if focused is not None and focused.is_password:
            raise ToolError(
                f"Refused: the focused field {focused.name!r}{where} is a password field. She types "
                "passwords herself; the agent never does, even with her yes. Stop and say this step is hers."
            )
        if focused is None and window_title and re.search(r"\b(password|sign in|log in|login)\b",
                                                          window_title, re.IGNORECASE):
            return Verdict(
                "Type on a sign-in screen?",
                f"The agent wants to type {len(text)} characters{where}, which looks like a sign-in "
                "screen, and cannot tell whether the field is a password. It waits for your yes.",
            )
        return None

    def check_keys(self, combos: Sequence[tuple[str, ...]], focused: Element | None,
                   window_title: str) -> Verdict | None:
        where = f" in {window_title!r}" if window_title else ""
        for combo in combos:
            reason = _RISKY_COMBOS.get(tuple(combo))
            if reason is not None:
                keys = "+".join(combo)
                return Verdict(f"Press {keys}?", f"{keys}{where} {reason}, so it waits for your yes.")
            if combo in (("enter",), ("space",)) and focused is not None:
                verdict = self.check_click(focused, window_title)
                if verdict is not None:
                    return Verdict(
                        f"Press {'+'.join(combo)} on {focused.name!r}?",
                        f"The keyboard focus is on {_describe(focused)}{where}; pressing "
                        f"{'+'.join(combo)} activates it. It waits for your yes.",
                    )
        return None

    def check_open_app(self, name: str) -> Verdict | None:
        if name.lower() in self.allowed_apps:
            return None
        if is_terminal_app(name):
            return Verdict(
                f"Open the terminal {name}?",
                f"The agent wants to start the terminal emulator {name!r}. A terminal runs any command typed "
                "into it with your permissions, so opening it waits for your yes, and so does every command "
                "before the agent presses Enter in it.",
            )
        return Verdict(
            f"Open {name}?",
            f"The agent wants to start the program {name!r}. Programs run with your permissions, "
            "so opening one that is not on the allowed list waits for your yes.",
        )


# --- the person's own hand on the mouse -----------------------------------------------------------

class PauseGuard:
    """Pauses the device when the cursor is not where the agent left it, or on request.

    Thread-safe: the actor's worker calls ``note``/``check``; the UI calls ``pause``/``resume``.
    """

    def __init__(self, tolerance: int = 3):
        self.tolerance = tolerance
        self._lock = threading.Lock()
        self._expected: Point | None = None
        self._paused = False
        self._reason = ""

    @property
    def paused(self) -> bool:
        with self._lock:
            return self._paused

    @property
    def reason(self) -> str:
        with self._lock:
            return self._reason

    def note(self, cursor: Point) -> None:
        """Where the agent's last action left the pointer."""
        with self._lock:
            self._expected = (int(cursor[0]), int(cursor[1]))

    def forget(self) -> None:
        with self._lock:
            self._expected = None

    def pause(self, reason: str = "Paused by the founder.") -> None:
        with self._lock:
            self._paused = True
            self._reason = reason

    def resume(self) -> None:
        """Resume; the pointer's current place becomes the new baseline on the next action."""
        with self._lock:
            self._paused = False
            self._reason = ""
            self._expected = None

    def check(self, cursor: Point, *, movement: bool = True) -> None:
        """Raise ``Paused`` if paused, or (pausing) if the pointer moved since the agent's last action.

        ``movement=False`` skips the movement test (not the pause): an action the founder has just
        approved follows the founder's own mouse use in the approval prompt, so it starts a new baseline.
        """
        with self._lock:
            if self._paused:
                raise Paused(f"The desktop is paused: {self._reason} Wait for the founder to resume it.")
            if self._expected is None or not movement:
                return
            ex, ey = self._expected
            if abs(cursor[0] - ex) > self.tolerance or abs(cursor[1] - ey) > self.tolerance:
                self._paused = True
                self._reason = (
                    f"the mouse moved from ({ex}, {ey}) to ({cursor[0]}, {cursor[1]}) since the "
                    "agent's last action, so the founder is using the computer."
                )
                raise Paused(f"The desktop is paused: {self._reason} Wait for the founder to resume it.")

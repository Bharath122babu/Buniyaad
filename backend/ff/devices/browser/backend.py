"""The browser backend contract shared by the Playwright backend and the jsdom test backend.

A backend is a thin driver: it opens tabs, runs the indexer (``indexer.js``) in the current tab,
and performs one low-level action per call on an element named by its ref. It knows nothing of
tiers, approvals or secrets; ``BrowserActor`` applies those before it calls the backend, and all
calls for one backend come from the actor's single worker thread.

Navigation policy is the one exception: the actor hands the backend a ``UrlGuard`` so that the
backend can refuse redirects, popups and new tabs as they happen, which the actor cannot see. The
actor also re-checks every tab's address after each action, so a backend that misses a hop is still
caught.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

#: Returns the reason a URL is refused, or None when it may be opened.
UrlGuard = Callable[[str], "str | None"]

INDEXER_PATH = Path(__file__).with_name("indexer.js")
REF_RE = re.compile(r"^e\d{1,7}$")
FRAME_RE = re.compile(r"^f\d{1,7}$")
TAB_RE = re.compile(r"^t\d{1,7}$")


class BrowserError(Exception):
    """A backend action failed (element gone, navigation error, no browser). Shown to the model."""


@dataclass(frozen=True)
class Target:
    """An element the indexer named: its ref and the chain of same-origin iframes holding it."""

    ref: str
    frames: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not REF_RE.match(self.ref):
            raise BrowserError(f"bad element ref {self.ref!r}")
        for f in self.frames:
            if not FRAME_RE.match(f):
                raise BrowserError(f"bad frame id {f!r}")


@dataclass(frozen=True)
class TabInfo:
    id: str
    title: str
    url: str
    current: bool = False


@dataclass
class BackendEvent:
    """Something the page did on its own: a dialog, a download, a blocked navigation, a new tab."""

    kind: str           # "dialog" | "download" | "blocked" | "tab_opened" | "submitted"
    data: dict[str, Any] = field(default_factory=dict)


def load_indexer_source() -> str:
    """indexer.js as one JavaScript expression (header comment kept, trailing semicolon removed)."""
    src = INDEXER_PATH.read_text(encoding="utf-8").strip()
    return src[:-1] if src.endswith(";") else src


def safe_download_name(name: str, fallback: str = "download") -> str:
    """A file name that cannot leave the downloads folder or hide its type."""
    base = re.split(r"[\\/]", name or "")[-1]
    base = re.sub(r"[^\w.\- ]+", "_", base).strip(" .")
    base = re.sub(r"\.{2,}", ".", base)
    return (base or fallback)[:120]


def unique_path(folder: Path, name: str) -> Path:
    """folder/name, or folder/name-2, name-3 ... when it exists."""
    target = folder / name
    stem, suffix, n = target.stem, target.suffix, 2
    while target.exists():
        target = folder / f"{stem}-{n}{suffix}"
        n += 1
    return target


class BrowserBackend(Protocol):
    """One browser profile. Every method runs on the actor's worker thread."""

    def start(self, guard: UrlGuard) -> None:
        """Launch or attach. ``guard`` must be applied to every navigation, redirect and new tab."""

    def close(self) -> None: ...

    # tabs and navigation
    def tabs(self) -> list[TabInfo]: ...

    def new_tab(self, url: str | None) -> None:
        """Open a tab (on ``url`` when given) and make it current."""

    def switch_tab(self, tab_id: str) -> None: ...

    def close_tab(self, tab_id: str) -> None:
        """Close a tab; the backend keeps at least one tab open (about:blank)."""

    def navigate(self, url: str) -> None: ...

    def back(self) -> None: ...

    def blank(self, tab_id: str) -> None:
        """Send a tab to about:blank (used when a tab ended up on a refused address)."""

    # the page
    def run_indexer(self, op: str, arg: dict[str, Any]) -> Any:
        """Evaluate indexer.js in the current tab and call ``op(arg)``: index, find, describe,
        describeActive or text."""

    def settle(self) -> None:
        """Wait briefly for the page to finish reacting to the last action."""

    def click(self, target: Target) -> None: ...

    def type(self, target: Target, text: str, clear: bool, submit: bool) -> None: ...

    def select(self, target: Target, values: list[str]) -> list[str]:
        """Select options by value or label; returns the selected values."""

    def press(self, key: str) -> None: ...

    def scroll(self, direction: str, pages: float, target: Target | None) -> None: ...

    def wait_text(self, text: str, timeout_s: float) -> bool: ...

    def sleep(self, seconds: float) -> None: ...

    def screenshot(self) -> bytes:
        """A PNG of the current tab's viewport."""

    def upload(self, target: Target, path: Path, is_file_input: bool) -> None: ...

    def arm_dialog(self, accept: bool, prompt_text: str | None, refuse_pattern: str | None) -> None:
        """Answer the next dialog this way; without arming, dialogs are dismissed.

        ``refuse_pattern`` is a case-insensitive regular expression valid in both Python and
        JavaScript. When ``accept`` is set and the dialog's message matches it, the backend dismisses
        the dialog instead and records a "dialog" event with ``needs_approval: True``.
        """

    def disarm_dialog(self) -> None: ...

    def drain_events(self) -> list[BackendEvent]: ...

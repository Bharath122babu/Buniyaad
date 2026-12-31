"""A desktop that records what the agent would do and touches nothing. The default mode.

The screenshot is a blank screen of the configured size with the action log drawn on it and a
cross at the pointer, so a model (and the person watching) sees every step it would have taken.
Elements and the active window can be preset, which lets tests and rehearsals exercise the safety
gate and numbered marks exactly as on a real desktop.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Sequence

from PIL import Image, ImageDraw

from .backend import BUTTONS, DIRECTIONS, BackendError, Button, Direction, Element, Point, combo_text

MAX_LOG = 500
LINES_DRAWN = 30


class DryRunBackend:
    name = "dry_run"

    def __init__(
        self,
        size: tuple[int, int] = (1280, 800),
        *,
        elements: Sequence[Element] = (),
        window: dict[str, object] | None = None,
    ):
        w, h = size
        if w <= 0 or h <= 0:
            raise ValueError(f"size must be positive, got {size}")
        self._size = (int(w), int(h))
        self._cursor: Point = (self._size[0] // 2, self._size[1] // 2)
        self._elements = list(elements)
        self._window = dict(window or {"title": "Dry run", "app": "dry_run"})
        self._lock = threading.Lock()
        self.actions: list[dict[str, Any]] = []
        self.opened: list[str] = []

    # --- setup used by tests and rehearsals --------------------------------------------------------

    def set_elements(self, elements: Sequence[Element]) -> None:
        with self._lock:
            self._elements = list(elements)

    def set_window(self, title: str, app: str = "") -> None:
        with self._lock:
            self._window = {"title": title, "app": app}

    def user_moves_mouse(self, x: int, y: int) -> None:
        """Simulate the person moving their own mouse (what the pause guard watches for)."""
        with self._lock:
            self._cursor = self._clamp(x, y)

    # --- the backend contract ----------------------------------------------------------------------

    def _clamp(self, x: int, y: int) -> Point:
        return (min(max(0, int(x)), self._size[0] - 1), min(max(0, int(y)), self._size[1] - 1))

    def _record(self, kind: str, **data: Any) -> None:
        entry = {"t": round(time.time(), 3), "kind": kind, **data}
        self.actions.append(entry)
        if len(self.actions) > MAX_LOG:
            del self.actions[: len(self.actions) - MAX_LOG]

    def _check_point(self, x: int, y: int) -> Point:
        if not (0 <= x < self._size[0] and 0 <= y < self._size[1]):
            raise BackendError(f"({x}, {y}) is off the {self._size[0]}x{self._size[1]} screen.")
        return int(x), int(y)

    def screen_size(self) -> tuple[int, int]:
        return self._size

    def screenshot(self) -> Image.Image:
        with self._lock:
            log = list(self.actions[-LINES_DRAWN:])
            cursor = self._cursor
            elements = list(self._elements)
            title = str(self._window.get("title", ""))
        img = Image.new("RGB", self._size, (246, 246, 244))
        draw = ImageDraw.Draw(img)
        for el in elements:
            x, y, w, h = el.bbox
            draw.rectangle([x, y, x + w - 1, y + h - 1], outline=(150, 150, 150), fill=(255, 255, 255))
            draw.text((x + 4, y + 4), el.name[:40], fill=(40, 40, 40))
        draw.rectangle([0, 0, self._size[0] - 1, 22], fill=(32, 34, 40))
        draw.text((8, 6), f"DRY RUN - nothing is clicked or typed   window: {title[:80]}", fill=(255, 255, 255))
        y = 32
        for entry in log:
            # Typed text stays out of the picture (it may be a password the founder approved);
            # the log keeps it for rehearsals and tests.
            detail = ", ".join(f"{k}={v}" for k, v in entry.items() if k not in ("t", "kind", "text"))
            draw.text((10, y), f"{entry['kind']}: {detail}"[:160], fill=(60, 60, 60))
            y += 14
        cx, cy = cursor
        draw.line([cx - 8, cy, cx + 8, cy], fill=(220, 40, 40), width=2)
        draw.line([cx, cy - 8, cx, cy + 8], fill=(220, 40, 40), width=2)
        return img

    def move(self, x: int, y: int) -> None:
        with self._lock:
            self._cursor = self._check_point(x, y)
            self._record("move", x=x, y=y)

    def click(self, x: int, y: int, button: Button = "left", count: int = 1,
              modifiers: Sequence[str] = ()) -> None:
        if button not in BUTTONS:
            raise BackendError(f"Unknown button {button!r}.")
        with self._lock:
            self._cursor = self._check_point(x, y)
            self._record("click", x=x, y=y, button=button, count=count, modifiers="+".join(modifiers))

    def mouse_down(self, button: Button = "left") -> None:
        with self._lock:
            self._record("mouse_down", button=button)

    def mouse_up(self, button: Button = "left") -> None:
        with self._lock:
            self._record("mouse_up", button=button)

    def drag(self, path: Sequence[Point], button: Button = "left") -> None:
        if len(path) < 2:
            raise BackendError("A drag needs at least a start and an end point.")
        with self._lock:
            pts = [self._check_point(x, y) for x, y in path]
            self._cursor = pts[-1]
            self._record("drag", start=pts[0], end=pts[-1], points=len(pts), button=button)

    def scroll(self, x: int, y: int, direction: Direction, amount: int) -> None:
        if direction not in DIRECTIONS:
            raise BackendError(f"Unknown scroll direction {direction!r}.")
        with self._lock:
            self._cursor = self._check_point(x, y)
            self._record("scroll", x=x, y=y, direction=direction, amount=amount)

    def type_text(self, text: str) -> None:
        with self._lock:
            self._record("type", text=text, chars=len(text))

    def key(self, combos: Sequence[tuple[str, ...]], repeat: int = 1) -> None:
        with self._lock:
            self._record("key", keys=" ".join(combo_text(c) for c in combos), repeat=repeat)

    def hold_key(self, key: str, seconds: float) -> None:
        with self._lock:
            self._record("hold_key", key=key, seconds=seconds)

    def cursor(self) -> Point:
        with self._lock:
            return self._cursor

    def active_window(self) -> dict[str, object]:
        with self._lock:
            return dict(self._window)

    def elements(self) -> list[Element]:
        with self._lock:
            return list(self._elements)

    def open_app(self, name: str) -> None:
        with self._lock:
            self.opened.append(name)
            self._record("open_app", name=name)
            self._window = {"title": name, "app": name}

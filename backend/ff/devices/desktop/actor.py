"""The one owner of a desktop: a queue, a worker thread, fencing, the safety gate and the pause guard.

Every command, from any agent thread, goes through one queue and runs on one worker thread, so two
agents can never move the mouse at once and a click can never land between another agent's
keydown and keyup. The kernel's lease decides whose commands are accepted: each command carries the
fencing token of the caller's lease on ``desktop:<n>``, and a token older than the newest one seen
is rejected (the holder lost its lease and someone else holds the desktop now).

After every action the actor waits for the screen to settle and returns an observation: the
screenshot scaled to the model's size with numbered marks drawn on it, the active window, the
cursor in model coordinates, and the marks themselves.

Modes:
  dry_run  nothing is touched; actions are recorded and drawn on a synthetic screen (the default)
  sandbox  a private Xvfb display (``Sandbox``)
  drive    the founder's real screen; must be enabled explicitly
"""
from __future__ import annotations

import base64
import io
import math
import os
import queue
import re
import sys
import threading
import time
from collections import deque
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Literal, Sequence

from PIL import Image

from ff.tools.spec import NeedsApproval, ToolContext, ToolError

from .backend import (
    BUTTONS,
    DIRECTIONS,
    MODIFIERS,
    DesktopBackend,
    Element,
    Point,
    combo_text,
    parse_combo,
    parse_keys,
)
from .dryrun import DryRunBackend
from .marks import MAX_MARKS, Mark, build_marks, draw_marks, element_at, filter_marks, resolve
from .safety import Paused, PauseGuard, SafetyGate, Verdict, is_submit, is_terminal_window
from .sandbox import Sandbox
from .scaling import Scaler

Mode = Literal["dry_run", "sandbox", "drive"]
MODES: tuple[str, ...] = ("dry_run", "sandbox", "drive")

DEFAULT_SETTLE = 0.3
APP_SETTLE = 1.0
COMMAND_TIMEOUT = 120.0
MAX_TEXT = 2000
_APP_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._+\-]{0,63}")


class StaleFence(ToolError):
    """The caller's lease on the desktop was superseded; its command was not run."""


@dataclass
class _Line:
    """What the agent typed on a terminal window's current line since the last Enter.

    ``unsure`` is set when a key or click may have changed the line in a way the agent cannot see (Tab
    completion, the arrow keys and history, a paste); ``shown`` is the command her pending approval shows."""
    text: str = ""
    unsure: bool = False
    shown: str | None = None


#: Keys whose effect on a shell's line is known (besides printable characters): what they do to it.
_CLEARS_LINE = {("ctrl", "c"), ("ctrl", "u")}


def _window_key(window: dict[str, object]) -> str:
    wid = window.get("id")
    if wid:
        return f"id:{wid}"
    return f"{window.get('app') or ''}|{window.get('title') or ''}"


def _char_of(combo: tuple[str, ...]) -> str | None:
    """The character a combo types, for plain characters (and shift with a letter); None otherwise."""
    if combo == ("space",):
        return " "
    if len(combo) == 1 and len(combo[0]) == 1:
        return combo[0]
    if len(combo) == 2 and combo[0] == "shift" and len(combo[1]) == 1 and combo[1].isalpha():
        return combo[1].upper()
    return None


@dataclass
class Observation:
    image_png_b64: str
    width: int
    height: int
    scale: float
    active_window: dict[str, object]
    cursor: list[int]
    marks: list[dict[str, object]]
    mode: str
    paused: bool
    backend: str
    screen: list[int]
    action: str = ""
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _png_b64(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=False)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _no_ctx() -> ToolContext:
    return ToolContext(run_id="local", task_id="local", agent="local")


class DesktopActor:
    def __init__(
        self,
        backend: DesktopBackend,
        *,
        mode: Mode = "dry_run",
        index: int = 0,
        settle: float = DEFAULT_SETTLE,
        allowed_apps: Sequence[str] = (),
        allow_terminals: bool = False,
        drive_enabled: bool = False,
        scale: bool = True,
        max_marks: int = MAX_MARKS,
        history: int = 3,
        command_timeout: float = COMMAND_TIMEOUT,
        sandbox: Sandbox | None = None,
        owns_sandbox: bool = False,
    ):
        if mode not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}, got {mode!r}")
        if mode == "drive" and not drive_enabled:
            raise ValueError(
                "Drive mode controls the founder's real mouse and keyboard; it needs "
                "drive_enabled=True, set only after the founder turned it on."
            )
        if (mode == "dry_run") != isinstance(backend, DryRunBackend):
            raise ValueError("the dry_run mode needs a DryRunBackend, and a DryRunBackend is only dry_run")
        if mode == "sandbox" and sandbox is None:
            raise ValueError("the sandbox mode needs the Sandbox the backend draws on")
        self.backend = backend
        self.mode: Mode = mode
        self.index = index
        self.resource = f"desktop:{index}"
        self.settle = max(0.0, settle)
        self.gate = SafetyGate(allowed_apps=allowed_apps, allow_terminals=allow_terminals)
        self._lines: dict[str, _Line] = {}
        self.guard = PauseGuard()
        self.max_marks = max_marks
        self.command_timeout = command_timeout
        self._scale_enabled = scale
        self._sandbox = sandbox
        self._owns_sandbox = owns_sandbox
        self._scaler: Scaler | None = None
        self._elements: list[Element] = []
        self._marks: list[Mark] = []
        self._history: deque[dict[str, Any]] = deque(maxlen=max(1, history))
        self._fence_lock = threading.Lock()
        self._newest_fence: int | None = None
        self._queue: queue.Queue[tuple[Future[Any], int | None, ToolContext, Callable[[], Any], bool] | None] = queue.Queue()
        self._closed = False
        self._worker = threading.Thread(target=self._run, name=f"desktop-actor-{index}", daemon=True)
        self._worker.start()

    # --- constructors ----------------------------------------------------------------------------

    @classmethod
    def dry_run(cls, size: tuple[int, int] = (1280, 800), *, elements: Sequence[Element] = (),
                window: dict[str, object] | None = None, settle: float = 0.0, **kw: Any) -> "DesktopActor":
        return cls(DryRunBackend(size, elements=elements, window=window), mode="dry_run", settle=settle, **kw)

    @classmethod
    def in_sandbox(cls, sandbox: Sandbox | None = None, *, width: int = 1280, height: int = 800,
                   **kw: Any) -> "DesktopActor":
        """An actor on an Xvfb display. With no ``sandbox`` given it starts one and stops it on close()."""
        from .x11 import X11Backend

        owns = sandbox is None
        box = sandbox if sandbox is not None else Sandbox(width, height)
        if not box.running:
            box.start()
        try:
            return cls(X11Backend(box.display, env=box.env), mode="sandbox", sandbox=box,
                       owns_sandbox=owns, **kw)
        except Exception:
            if owns:
                box.stop()
            raise

    @classmethod
    def drive(cls, *, enable: bool, **kw: Any) -> "DesktopActor":
        """An actor on this computer's own screen. ``enable`` must be the founder's explicit opt-in."""
        if not enable:
            raise ValueError("Drive mode is off; the founder must turn it on before the agent may use the real screen.")
        if sys.platform.startswith("linux"):
            display = os.environ.get("DISPLAY")
            if not display:
                raise ToolError(
                    "No X display (DISPLAY is not set). Drive mode on Linux needs an X11 session; "
                    "on Wayland run the app under XWayland or use the sandbox mode."
                )
            from .x11 import X11Backend

            backend: DesktopBackend = X11Backend(display)
        else:
            from .pyauto import PyAutoGuiBackend

            backend = PyAutoGuiBackend()
        return cls(backend, mode="drive", drive_enabled=True, **kw)

    # --- control from the UI (any thread) --------------------------------------------------------

    @property
    def paused(self) -> bool:
        return self.guard.paused

    def pause(self, reason: str = "the founder pressed pause.") -> None:
        self.guard.pause(reason)

    def stop(self, reason: str = "the founder pressed stop.") -> int:
        """Pause and drop every queued command (they fail with ``Paused``). Returns how many were dropped."""
        self.guard.pause(reason)
        return self._fail_pending(Paused(f"The desktop was stopped: {reason}"))

    def resume(self) -> None:
        self.guard.resume()

    @property
    def queued(self) -> int:
        """Commands waiting behind the one running."""
        return self._queue.qsize()

    def status(self) -> dict[str, Any]:
        scaler = self._scaler
        return {
            "resource": self.resource,
            "mode": self.mode,
            "backend": self.backend.name,
            "paused": self.guard.paused,
            "paused_reason": self.guard.reason,
            "screen": list(scaler.screen_size) if scaler else None,
            "model_size": list(scaler.model_size) if scaler else None,
            "newest_fence": self._newest_fence,
            "queued": self.queued,
            "display": self._sandbox.display if self._sandbox and self._sandbox.running else None,
        }

    def recent_screenshots(self) -> list[dict[str, Any]]:
        """The last few observations' pictures, oldest first, for the UI's live view."""
        return list(self._history)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.stop("the desktop actor was closed.")
        self._queue.put(None)
        self._worker.join(timeout=10)
        if self._owns_sandbox and self._sandbox is not None:
            self._sandbox.stop()

    def __enter__(self) -> "DesktopActor":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- queue and worker ------------------------------------------------------------------------

    def _submit(self, ctx: ToolContext, fn: Callable[[], Any], *, mutating: bool) -> Any:
        if self._closed:
            raise ToolError("The desktop actor is closed.")
        fut: Future[Any] = Future()
        self._queue.put((fut, ctx.fences.get(self.resource), ctx, fn, mutating))
        try:
            return fut.result(timeout=self.command_timeout)
        except FutureTimeout:
            if fut.cancel():
                raise ToolError("The desktop was busy for too long; the command was not run.") from None
            raise ToolError(
                f"The desktop command is still running after {self.command_timeout:.0f} s."
            ) from None

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                self._fail_pending(ToolError("The desktop actor is closed."))
                return
            fut, fence, ctx, fn, mutating = item
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                self._check_fence(fence)
                if ctx.cancel.is_set():
                    raise ToolError("The call was cancelled before it ran.")
                if mutating:
                    self.guard.check(self.backend.cursor(), movement=not ctx.approved)
                fut.set_result(fn())
            except BaseException as exc:  # noqa: BLE001 - handed to the caller's thread
                fut.set_exception(exc)

    def _fail_pending(self, error: ToolError) -> int:
        """Fail every queued command with ``error``; returns how many there were."""
        failed = 0
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                return failed
            if item is None:
                self._queue.put(None)
                return failed
            fut = item[0]
            if fut.set_running_or_notify_cancel():
                fut.set_exception(error)
                failed += 1

    def _check_fence(self, fence: int | None) -> None:
        with self._fence_lock:
            newest = self._newest_fence
            if fence is None:
                if newest is not None:
                    raise StaleFence(
                        f"{self.resource} is leased (fence {newest}); a command without that lease's "
                        "fencing token is not accepted."
                    )
                return
            if newest is not None and fence < newest:
                raise StaleFence(
                    f"Fence {fence} on {self.resource} is older than {newest}: another task holds "
                    "the desktop now. Acquire the lease again."
                )
            self._newest_fence = fence

    # --- worker-side helpers ---------------------------------------------------------------------

    def _scaler_now(self) -> Scaler:
        if self._scaler is None:
            w, h = self.backend.screen_size()
            self._scaler = Scaler.for_screen(w, h, enabled=self._scale_enabled)
        return self._scaler

    def _window_title(self) -> str:
        return str(self.backend.active_window().get("title", "") or "")

    def _focused(self) -> Element | None:
        self._elements = self.backend.elements()
        return next((el for el in self._elements if el.focused), None)

    @staticmethod
    def _gate(ctx: ToolContext, verdict: Verdict | None) -> None:
        if verdict is not None and not ctx.approved:
            raise NeedsApproval(verdict.title, verdict.detail)

    def _emit(self, ctx: ToolContext, kind: str, **data: Any) -> None:
        try:
            ctx.emit("desktop.action", {"action": kind, "resource": self.resource, "mode": self.mode, **data})
        except Exception:  # noqa: BLE001 - the event log must not break a desktop action
            pass

    def _acted(self, ctx: ToolContext, action: str, settle: float | None = None) -> dict[str, Any]:
        """Record where the action left the pointer, let the screen settle, and observe."""
        self.guard.note(self.backend.cursor())
        delay = self.settle if settle is None else settle
        if delay > 0:
            ctx.cancel.wait(delay)
        return self._observe(action)

    def _observe(self, action: str) -> dict[str, Any]:
        shot = self.backend.screenshot()
        scaler = self._scaler_now()
        notes: list[str] = []
        if shot.size != scaler.screen_size:
            self._scaler = scaler = Scaler.for_screen(*shot.size, enabled=self._scale_enabled)
            notes.append(f"The screen size changed to {shot.size[0]}x{shot.size[1]}.")
        self._elements = self.backend.elements()
        self._marks = build_marks(self._elements, scaler.screen_size, self.max_marks)
        picture = shot if scaler.target is None else shot.resize(scaler.model_size, Image.Resampling.LANCZOS)
        picture = draw_marks(picture, self._marks, scaler)
        png = _png_b64(picture)
        if not self._marks:
            notes.append("No accessibility marks on this screen; click by coordinate.")
        if self.guard.paused:
            notes.append(f"Paused: {self.guard.reason}")
        obs = Observation(
            image_png_b64=png,
            width=scaler.model_width,
            height=scaler.model_height,
            scale=round(scaler.scale, 6),
            active_window=self.backend.active_window(),
            cursor=list(scaler.to_model(self.backend.cursor())),
            marks=[m.to_model(scaler) for m in self._marks],
            mode=self.mode,
            paused=self.guard.paused,
            backend=self.backend.name,
            screen=list(scaler.screen_size),
            action=action,
            notes=notes,
        )
        self._history.append({"t": round(time.time(), 3), "action": action, "image_png_b64": png,
                              "width": obs.width, "height": obs.height})
        return obs.to_dict()

    def _target(self, coordinate: Sequence[int] | None, mark: int | None) -> tuple[Point, Element | None, str]:
        if (coordinate is None) == (mark is None):
            raise ToolError("Give exactly one of coordinate [x, y] or mark (a number from the screenshot).")
        scaler = self._scaler_now()
        if mark is not None:
            m = resolve(self._marks, mark)
            return m.center, m.element, f"mark {mark} ({m.role} {m.name!r})"
        point = scaler.to_screen(coordinate)  # type: ignore[arg-type]
        self._elements = self.backend.elements()
        return point, element_at(self._elements, *point), f"[{coordinate[0]}, {coordinate[1]}]"  # type: ignore[index]

    # --- terminals: Enter runs the line, so it waits for her yes on that exact text ------------------

    def _terminal_line(self, window: dict[str, object]) -> _Line | None:
        """The tracked line of this window, if it is (or may be) a terminal emulator; else None."""
        if not is_terminal_window(window):
            return None
        return self._lines.setdefault(_window_key(window), _Line())

    def _confirm_command(self, ctx: ToolContext, window: dict[str, object], line: _Line, command: str,
                         unsure: bool, via: str, also: Verdict | None = None, **args: Any) -> None:
        """Ask her before a terminal line runs; with her yes, check it is still the line she saw. ``also`` is
        another reason this action waits for her (the safety gate's), shown in the same approval: her one yes
        covers exactly what the approval shows."""
        if ctx.approved:
            if line.shown is not None and line.shown != command:
                shown, line.shown = line.shown, None
                raise ToolError(
                    "Not run: the terminal line changed since she approved it (she approved "
                    f"{shown!r}; now it would run {command!r}). Call again to ask her about the new line."
                )
            line.shown = None
            return
        line.shown = command
        title = str(window.get("title") or window.get("app") or "the terminal")
        lines = command.split("\n")
        shown = "\n".join(f"$ {ln}" for ln in lines) if command else "$ (an empty line)"
        doubt = ("\nThe agent also pressed keys or pasted in this terminal in ways it cannot read back (Tab, "
                 "the arrow keys, history or a paste), so the line may hold more than the text shown."
                 if unsure else "")
        more = f"\nAlso: {also.detail}" if also is not None else ""
        raise NeedsApproval(
            "Run this command in the terminal?",
            f"The agent wants to press Enter in the terminal window {title!r}"
            f" ({self.mode} desktop). That runs the line it typed:\n{shown}{doubt}\nA terminal command runs "
            f"with your permissions and can change or delete anything you can, so it waits for your yes.{more}",
            kind="terminal_command",
            payload={"command": command, "window": title, "via": via, "unsure": unsure, "mode": self.mode, **args})

    def _terminal_keys(self, ctx: ToolContext, window: dict[str, object], line: _Line,
                       combos: list[tuple[str, ...]], also: Verdict | None) -> None:
        """Play the keys over the tracked line; Enter on the way waits for her yes on the line at that point."""
        text, unsure, runs, doubt = line.text, line.unsure, [], False
        for combo in combos:
            if is_submit(combo):
                runs.append(text)
                doubt = doubt or unsure
                text, unsure = "", False
            elif combo == ("backspace",):
                text = text[:-1]
            elif combo in _CLEARS_LINE:
                text, unsure = "", False
            elif (ch := _char_of(combo)) is not None:
                text += ch
            else:
                unsure = True
        if runs:
            self._confirm_command(ctx, window, line, "\n".join(runs), doubt, "key", also,
                                  keys=" ".join(combo_text(k) for k in combos))
        else:
            self._gate(ctx, also)
        line.text, line.unsure = text, unsure

    # --- reads -----------------------------------------------------------------------------------

    def screenshot(self, ctx: ToolContext | None = None) -> dict[str, Any]:
        return self._submit(ctx or _no_ctx(), lambda: self._observe("screenshot"), mutating=False)

    def zoom(self, ctx: ToolContext | None, region: Sequence[int]) -> dict[str, Any]:
        def op() -> dict[str, Any]:
            scaler = self._scaler_now()
            box = scaler.region_to_screen(region)
            crop = self.backend.screenshot().crop(box)
            cw, ch = crop.size
            factor = min(scaler.model_width / cw, scaler.model_height / ch)
            size = (max(1, int(cw * factor)), max(1, int(ch * factor)))
            crop = crop.resize(size, Image.Resampling.LANCZOS)
            return {"image_png_b64": _png_b64(crop), "width": size[0], "height": size[1],
                    "region": list(region), "magnification": round(factor / scaler.sx, 3),
                    "note": "Coordinates in this picture are not screen coordinates; click using the "
                            "full screenshot's coordinates."}
        return self._submit(ctx or _no_ctx(), op, mutating=False)

    def cursor(self, ctx: ToolContext | None = None) -> dict[str, Any]:
        def op() -> dict[str, Any]:
            scaler = self._scaler_now()
            return {"cursor": list(scaler.to_model(self.backend.cursor())),
                    "width": scaler.model_width, "height": scaler.model_height,
                    "paused": self.guard.paused}
        return self._submit(ctx or _no_ctx(), op, mutating=False)

    def elements(self, ctx: ToolContext | None = None, query: str | None = None) -> dict[str, Any]:
        def op() -> dict[str, Any]:
            scaler = self._scaler_now()
            self._elements = self.backend.elements()
            self._marks = build_marks(self._elements, scaler.screen_size, self.max_marks)
            found = filter_marks(self._marks, query)
            out: dict[str, Any] = {"marks": [m.to_model(scaler) for m in found], "total": len(self._marks),
                                   "active_window": self.backend.active_window()}
            if not self._marks:
                out["note"] = "This screen exposes no accessibility tree; use coordinates from a screenshot."
            else:
                out["note"] = "These mark numbers replace the ones on earlier screenshots."
            return out
        return self._submit(ctx or _no_ctx(), op, mutating=False)

    def wait(self, ctx: ToolContext | None, seconds: float) -> dict[str, Any]:
        """Wait (on the caller's thread, so the desktop stays free) and then observe."""
        c = ctx or _no_ctx()
        if not 0 <= seconds <= 30:
            raise ToolError("seconds must be between 0 and 30.")
        c.cancel.wait(seconds)
        return self._submit(c, lambda: self._observe(f"waited {seconds:g} s"), mutating=False)

    # --- actions ---------------------------------------------------------------------------------

    def click(self, ctx: ToolContext | None, *, coordinate: Sequence[int] | None = None, mark: int | None = None,
              button: str = "left", count: int = 1, modifiers: Sequence[str] = ()) -> dict[str, Any]:
        c = ctx or _no_ctx()
        if button not in BUTTONS:
            raise ToolError(f"button must be one of {', '.join(BUTTONS)}.")
        if not 1 <= count <= 3:
            raise ToolError("count must be 1, 2 or 3.")
        mods = tuple(dict.fromkeys(k for m in modifiers for k in parse_combo(m)))
        if any(m not in MODIFIERS for m in mods):
            raise ToolError("modifiers may only be ctrl, alt, shift or super (cmd).")

        def op() -> dict[str, Any]:
            (x, y), element, label = self._target(coordinate, mark)
            self._gate(c, self.gate.check_click(element, self._window_title(), button=button))
            if button == "middle":   # pastes the selection into a terminal's line
                line = self._terminal_line(self.backend.active_window())
                if line is not None:
                    line.unsure = True
            self.backend.click(x, y, button, count, mods)  # type: ignore[arg-type]
            what = {1: "click", 2: "double-click", 3: "triple-click"}[count]
            self._emit(c, "click", target=label, button=button, count=count)
            prefix = "+".join(mods) + " " if mods else ""
            return self._acted(c, f"{prefix}{button} {what} at {label}")
        return self._submit(c, op, mutating=True)

    def move(self, ctx: ToolContext | None, coordinate: Sequence[int]) -> dict[str, Any]:
        c = ctx or _no_ctx()

        def op() -> dict[str, Any]:
            x, y = self._scaler_now().to_screen(coordinate)
            self.backend.move(x, y)
            self._emit(c, "move", target=list(coordinate))
            return self._acted(c, f"moved to [{coordinate[0]}, {coordinate[1]}]")
        return self._submit(c, op, mutating=True)

    def drag(self, ctx: ToolContext | None, start: Sequence[int], end: Sequence[int]) -> dict[str, Any]:
        c = ctx or _no_ctx()

        def op() -> dict[str, Any]:
            scaler = self._scaler_now()
            p0 = scaler.to_screen(start, "start")
            p1 = scaler.to_screen(end, "end")
            self._elements = self.backend.elements()
            self._gate(c, self.gate.check_drop(element_at(self._elements, *p1), self._window_title()))
            self.backend.drag(drag_path(p0, p1))
            self._emit(c, "drag", start=list(start), end=list(end))
            return self._acted(c, f"dragged from [{start[0]}, {start[1]}] to [{end[0]}, {end[1]}]")
        return self._submit(c, op, mutating=True)

    def scroll(self, ctx: ToolContext | None, *, direction: str, amount: int = 3,
               coordinate: Sequence[int] | None = None) -> dict[str, Any]:
        c = ctx or _no_ctx()
        if direction not in DIRECTIONS:
            raise ToolError(f"direction must be one of {', '.join(DIRECTIONS)}.")
        if not 1 <= amount <= 20:
            raise ToolError("amount must be between 1 and 20.")

        def op() -> dict[str, Any]:
            if coordinate is not None:
                x, y = self._scaler_now().to_screen(coordinate)
            else:
                x, y = self.backend.cursor()
            self.backend.scroll(x, y, direction, amount)  # type: ignore[arg-type]
            self._emit(c, "scroll", direction=direction, amount=amount)
            return self._acted(c, f"scrolled {direction} {amount}")
        return self._submit(c, op, mutating=True)

    def type(self, ctx: ToolContext | None, text: str) -> dict[str, Any]:
        c = ctx or _no_ctx()
        if not isinstance(text, str) or not text:
            raise ToolError("text must be a non-empty string.")
        if len(text) > MAX_TEXT:
            raise ToolError(f"text is {len(text)} characters; at most {MAX_TEXT} per call.")

        def op() -> dict[str, Any]:
            focused = self._focused()
            window = self.backend.active_window()
            verdict = self.gate.check_type(text, focused, str(window.get("title", "") or ""))
            line = self._terminal_line(window)
            flat = text.replace("\r\n", "\n").replace("\r", "\n")
            if line is not None and "\n" in flat:
                head, _, tail = flat.rpartition("\n")
                self._confirm_command(c, window, line, line.text + head, line.unsure, "type", verdict,
                                      chars=len(text))
                line.text, line.unsure = tail, False
            else:
                self._gate(c, verdict)
                if line is not None:
                    line.text += flat
            self.backend.type_text(text)
            # The event log gets the length only: typed text can be private.
            self._emit(c, "type", chars=len(text))
            return self._acted(c, f"typed {len(text)} characters")
        return self._submit(c, op, mutating=True)

    def key(self, ctx: ToolContext | None, keys: str, repeat: int = 1) -> dict[str, Any]:
        c = ctx or _no_ctx()
        combos = parse_keys(keys)
        if not 1 <= repeat <= 100:
            raise ToolError("repeat must be between 1 and 100.")

        def op() -> dict[str, Any]:
            focused = self._focused()
            window = self.backend.active_window()
            verdict = self.gate.check_keys(combos, focused, str(window.get("title", "") or ""))
            line = self._terminal_line(window)
            if line is not None:
                self._terminal_keys(c, window, line, list(combos) * repeat, verdict)
            else:
                self._gate(c, verdict)
            self.backend.key(combos, repeat)
            text = " ".join(combo_text(k) for k in combos)
            self._emit(c, "key", keys=text, repeat=repeat)
            return self._acted(c, f"pressed {text}" + (f" x{repeat}" if repeat > 1 else ""))
        return self._submit(c, op, mutating=True)

    def hold_key(self, ctx: ToolContext | None, key: str, seconds: float) -> dict[str, Any]:
        c = ctx or _no_ctx()
        combo = parse_combo(key)
        if len(combo) != 1:
            raise ToolError("hold_key holds one key; use computer.key for combinations.")
        if not 0 < seconds <= 10:
            raise ToolError("seconds must be more than 0 and at most 10.")

        def op() -> dict[str, Any]:
            focused = self._focused()
            window = self.backend.active_window()
            verdict = self.gate.check_keys([combo], focused, str(window.get("title", "") or ""))
            line = self._terminal_line(window)
            if line is not None and is_submit(combo):   # held, Enter repeats: the line runs, then empty lines
                self._confirm_command(c, window, line, line.text, line.unsure, "hold_key", verdict, key=combo[0])
                line.text, line.unsure = "", False
            else:
                self._gate(c, verdict)
                if line is not None:
                    line.unsure = True
            self.backend.hold_key(combo[0], seconds)
            self._emit(c, "hold_key", key=combo[0], seconds=seconds)
            return self._acted(c, f"held {combo[0]} for {seconds:g} s")
        return self._submit(c, op, mutating=True)

    def open_app(self, ctx: ToolContext | None, name: str) -> dict[str, Any]:
        c = ctx or _no_ctx()
        if not isinstance(name, str) or not _APP_NAME.fullmatch(name.strip()):
            raise ToolError("name must be a program or app name (letters, digits, spaces, . _ + -), not a path.")
        app = name.strip()

        def op() -> dict[str, Any]:
            self._gate(c, self.gate.check_open_app(app))
            self.backend.open_app(app)
            self._emit(c, "open_app", name=app)
            return self._acted(c, f"opened {app}", settle=self.settle if self.mode == "dry_run" else max(self.settle, APP_SETTLE))
        return self._submit(c, op, mutating=True)


def drag_path(start: Point, end: Point, step: int = 40, max_points: int = 20) -> list[Point]:
    """Points from start to end every ``step`` pixels, so apps see the pointer travel, not jump."""
    dist = math.hypot(end[0] - start[0], end[1] - start[1])
    n = max(2, min(max_points, int(dist // step) + 2))
    return [
        (round(start[0] + (end[0] - start[0]) * i / (n - 1)), round(start[1] + (end[1] - start[1]) * i / (n - 1)))
        for i in range(n)
    ]

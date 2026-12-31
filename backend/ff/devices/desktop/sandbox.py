"""A private X display (Xvfb) for agents to work on without touching the person's own screen.

``Sandbox`` finds a free display number, starts ``Xvfb :N -screen 0 WxHx24 -nolisten tcp``, waits
until ``xdpyinfo`` can talk to it, and on ``stop()`` ends every program it launched and then the
server. Use it as a context manager.

The display is isolated from the person's screen, mouse and keyboard; it is *not* a security
boundary: programs launched on it run as the same user, so launching stays behind the safety gate.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import IO, Sequence

from .backend import BackendError

FIRST_DISPLAY = 90
LAST_DISPLAY = 299
START_TIMEOUT = 10.0


def _display_in_use(n: int) -> bool:
    return Path(f"/tmp/.X{n}-lock").exists() or Path(f"/tmp/.X11-unix/X{n}").exists()


class Sandbox:
    def __init__(self, width: int = 1280, height: int = 800, *, depth: int = 24,
                 display: int | None = None, xvfb: str = "Xvfb", xdpyinfo: str = "xdpyinfo"):
        if width < 64 or height < 64 or width > 8192 or height > 8192:
            raise ValueError(f"sandbox size {width}x{height} is out of range (64-8192)")
        if depth not in (16, 24):
            raise ValueError("depth must be 16 or 24")
        self.width, self.height, self.depth = width, height, depth
        self._requested = display
        self._xvfb = xvfb
        self._xdpyinfo = xdpyinfo
        self._server: subprocess.Popen[bytes] | None = None
        self._children: list[subprocess.Popen[bytes]] = []
        self._log: IO[bytes] | None = None
        self.number: int | None = None

    @staticmethod
    def available(xvfb: str = "Xvfb", xdpyinfo: str = "xdpyinfo") -> bool:
        return shutil.which(xvfb) is not None and shutil.which(xdpyinfo) is not None

    @property
    def display(self) -> str:
        if self.number is None:
            raise BackendError("The sandbox display is not running; call start() first.")
        return f":{self.number}"

    @property
    def running(self) -> bool:
        return self._server is not None and self._server.poll() is None

    @property
    def env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["DISPLAY"] = self.display
        # Programs on the sandbox must not reach the person's own session bus or Wayland display.
        env.pop("WAYLAND_DISPLAY", None)
        return env

    # --- lifecycle -------------------------------------------------------------------------------

    def start(self) -> "Sandbox":
        if self.running:
            return self
        if shutil.which(self._xvfb) is None:
            raise BackendError("Xvfb is not installed (apt install xvfb); the sandbox mode needs it.")
        if shutil.which(self._xdpyinfo) is None:
            raise BackendError("xdpyinfo is not installed (apt install x11-utils); it checks the sandbox is up.")
        candidates: Sequence[int] = (
            [self._requested] if self._requested is not None else range(FIRST_DISPLAY, LAST_DISPLAY + 1)
        )
        last_error = "no free display number"
        for n in candidates:
            if _display_in_use(n):
                last_error = f"display :{n} is in use"
                continue
            # Xvfb's log goes to a file, not a pipe: a full pipe nobody reads would block the server.
            log = tempfile.TemporaryFile()
            proc = subprocess.Popen(
                [self._xvfb, f":{n}", "-screen", "0", f"{self.width}x{self.height}x{self.depth}",
                 "-nolisten", "tcp", "-noreset"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log,
                start_new_session=True,
            )
            if self._wait_ready(n, proc):
                self._server, self._log, self.number = proc, log, n
                return self
            _end(proc)
            last_error = _last_line(log) or f"Xvfb on :{n} did not become ready"
            log.close()
        raise BackendError(f"Could not start an Xvfb sandbox: {last_error}")

    def _wait_ready(self, n: int, proc: subprocess.Popen[bytes]) -> bool:
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return False
            probe = subprocess.run(
                [self._xdpyinfo, "-display", f":{n}"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=5, check=False,
            )
            if probe.returncode == 0:
                return True
            time.sleep(0.05)
        return False

    def launch(self, argv: Sequence[str], *, cwd: str | None = None) -> subprocess.Popen[bytes]:
        """Start a program on the sandbox display; it is ended when the sandbox stops."""
        if not argv:
            raise ValueError("argv must name a program")
        if not self.running:
            raise BackendError("The sandbox display is not running.")
        if shutil.which(argv[0]) is None:
            raise BackendError(f"{argv[0]!r} is not installed or not on PATH.")
        proc = subprocess.Popen(
            list(argv), env=self.env, cwd=cwd, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
        self._children = [c for c in self._children if c.poll() is None]
        self._children.append(proc)
        return proc

    def stop(self) -> None:
        for proc in self._children:
            _end(proc)
        self._children.clear()
        if self._server is not None:
            _end(self._server)
            self._server = None
        if self._log is not None:
            self._log.close()
            self._log = None
        self.number = None

    def __enter__(self) -> "Sandbox":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()


def _end(proc: subprocess.Popen[bytes]) -> None:
    """Terminate a process group started with start_new_session, then kill it if it lingers."""
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        proc.wait(timeout=5)


def _last_line(log: IO[bytes]) -> str:
    log.seek(0)
    lines = log.read().decode("utf-8", "replace").strip().splitlines()
    return lines[-1] if lines else ""

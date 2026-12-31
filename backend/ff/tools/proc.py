"""Running a helper program for a tool: argument lists only (never a shell), a timeout, cancellation.

Used by the v1.01 tool groups that drive a command-line program (git, gh, docker, tesseract checks). The
child gets the environment the caller builds (never this process's whole environment by default), its own
process group, stdin closed, and stdout and stderr kept apart so porcelain output can be parsed. Each stream
is kept up to ``max_bytes``; beyond that the rest is counted, not kept, and ``truncated`` says so. On timeout
or cancel the whole process group is killed.
"""
from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .spec import ToolError

DEFAULT_MAX_BYTES = 20_000_000
#: The variables a helper may inherit when the caller does not pass its own environment.
BASE_ENV = ("PATH", "LANG", "LC_ALL", "HOME", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "USERPROFILE")


@dataclass
class Completed:
    argv: list[str]
    exit_code: int
    stdout: bytes
    stderr: bytes
    truncated: bool
    seconds: float

    @property
    def ok(self) -> bool:
        return self.exit_code == 0

    def out(self) -> str:
        return self.stdout.decode("utf-8", "replace")

    def err(self) -> str:
        return self.stderr.decode("utf-8", "replace")


def base_env(extra: dict[str, str] | None = None, keep: tuple[str, ...] = BASE_ENV) -> dict[str, str]:
    """A minimal environment: the named variables of this process (when set) plus ``extra``."""
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env.update(extra or {})
    return env


def _kill(proc: subprocess.Popen) -> None:
    if os.name != "nt":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    if proc.poll() is None:
        proc.kill()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def run(argv: list[str], *, cwd: str | Path, timeout: float, env: dict[str, str] | None = None,
        cancel: threading.Event | None = None, max_bytes: int = DEFAULT_MAX_BYTES,
        stdin: bytes | None = None, label: str | None = None) -> Completed:
    """Run ``argv`` to completion. Raises ToolError when it cannot start, times out or is cancelled."""
    if not argv or not all(isinstance(a, str) for a in argv):
        raise ToolError("internal: a command must be a non-empty list of strings")
    name = label or Path(argv[0]).name
    started = time.monotonic()
    try:
        proc = subprocess.Popen(argv, cwd=str(cwd), env=env if env is not None else base_env(),
                                stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=os.name != "nt")
    except OSError as e:
        raise ToolError(f"could not start {name}: {e.strerror or e}") from None
    kept = {"out": bytearray(), "err": bytearray()}
    over = {"out": False, "err": False}

    def pump(stream, key: str) -> None:
        try:
            while chunk := stream.read(65536):
                room = max_bytes - len(kept[key])
                if room > 0:
                    kept[key].extend(chunk[:room])
                if len(chunk) > room:
                    over[key] = True
        except (OSError, ValueError):
            pass
        finally:
            stream.close()

    threads = [threading.Thread(target=pump, args=(proc.stdout, "out"), daemon=True),
               threading.Thread(target=pump, args=(proc.stderr, "err"), daemon=True)]
    for t in threads:
        t.start()
    if stdin is not None:
        try:
            proc.stdin.write(stdin)
        except (BrokenPipeError, OSError):
            pass
        finally:
            proc.stdin.close()
    deadline = started + timeout
    try:
        while proc.poll() is None:
            if cancel is not None and cancel.is_set():
                _kill(proc)
                raise ToolError(f"{name} was cancelled")
            if time.monotonic() > deadline:
                _kill(proc)
                raise ToolError(f"{name} did not finish within {timeout:g} s and was stopped")
            time.sleep(0.02)
    finally:
        if proc.poll() is None:
            _kill(proc)
        elif os.name != "nt":   # descendants left in the group (a daemonised helper) go too
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        for t in threads:
            t.join(timeout=5)
    return Completed(list(argv), proc.returncode, bytes(kept["out"]), bytes(kept["err"]),
                     over["out"] or over["err"], time.monotonic() - started)

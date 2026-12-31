"""A persistent shell session owned by one actor thread.

The actor thread is the only code that touches the shell process: it reads output continuously (so a
noisy background job never blocks on a full terminal), appends it to the session's ring buffer for the UI,
and runs queued commands one at a time. A command is written as::

    { <command>
    }; echo "<<ff-exit:$?:<token>>>"

The brace group makes bash read the whole command before running it (so a program reading stdin never
swallows the sentinel), and keeps a trailing comment or ``&`` from eating it. Output up to the sentinel is
the command's output; the sentinel's number is its exit code; the random token per command means printed
text cannot fake an exit. On timeout or cancel the actor sends Ctrl-C, then a probe sentinel; if the shell
answers within a few seconds the session lives on (cwd and variables kept), else the shell is killed and
restarted in the workspace root, and the result says so.
"""
from __future__ import annotations

import os
import queue
import re
import secrets
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ff.tools.spec import ToolError

from .process import ShellProcess

RING_BYTES = 1_000_000          # output kept per session for the UI
MAX_COMMAND_OUTPUT = 10_000_000  # output kept per command for the model; the rest is counted, not kept
RECOVER_SECONDS = 3.0
_SENTINEL_LINE = re.compile(rb"<<ff-exit:\d+:[0-9a-f]{16}>>\r?\n?")
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")


def clean(text: str) -> str:
    """Model-facing text: no ANSI escapes, CRLF as LF, and for carriage-return progress lines the last state."""
    text = _ANSI.sub("", text).replace("\r\n", "\n")
    return "\n".join(line.rsplit("\r", 1)[-1] for line in text.split("\n"))


class RingBuffer:
    """Bytes with absolute offsets; the oldest are dropped past ``capacity``."""

    def __init__(self, capacity: int = RING_BYTES):
        self.capacity = capacity
        self._data = bytearray()
        self._start = 0
        self._lock = threading.Lock()

    def append(self, data: bytes) -> None:
        with self._lock:
            self._data.extend(data)
            excess = len(self._data) - self.capacity
            if excess > 0:
                del self._data[:excess]
                self._start += excess

    @property
    def end(self) -> int:
        with self._lock:
            return self._start + len(self._data)

    def read(self, after: int = 0, limit: int = 50 * 1024) -> dict[str, Any]:
        """Bytes from offset ``after`` (clamped to what is kept), at most ``limit``."""
        with self._lock:
            begin = max(after, self._start)
            chunk = bytes(self._data[begin - self._start:begin - self._start + limit])
            end = self._start + len(self._data)
            return {"offset": begin, "next_offset": begin + len(chunk), "end": end,
                    "dropped": after < self._start, "more": begin + len(chunk) < end,
                    "text": chunk.decode("utf-8", "replace")}


@dataclass
class _Command:
    text: str
    timeout: float
    cancel: threading.Event
    done: threading.Event = field(default_factory=threading.Event)
    result: dict[str, Any] | None = None
    error: Exception | None = None


@dataclass
class _Running:
    command: _Command
    token: str
    deadline: float
    started: float
    out: bytearray = field(default_factory=bytearray)
    tail: bytes = b""
    overflow: int = 0
    interrupted_at: float | None = None
    probe: str | None = None
    reason: str | None = None   # "timeout" or "cancelled"


class Session:
    def __init__(self, session_id: str, name: str, spawn: Callable[[Path, dict[str, str]], ShellProcess],
                 cwd: Path, base_env: dict[str, str], owner: str | None = None):
        self.id = session_id
        self.name = name
        self.owner = owner
        self.cwd = cwd
        self.created = time.time()
        self.buffer = RingBuffer()
        self.run_lock = threading.Lock()   # one command at a time per session, whichever way it runs
        self.home = Path(tempfile.mkdtemp(prefix=f"ff-term-{session_id}-"))
        self.env = {**base_env, "HOME": str(self.home), "TMPDIR": str(self.home)}
        self._spawn = spawn
        self._requests: queue.Queue[_Command | None] = queue.Queue()
        self._pending_ui = b""
        self.restarts = 0
        self.closed = False
        self.proc = self._spawn(self.cwd, self.env)
        self._thread = threading.Thread(target=self._loop, name=f"ff-term-{session_id}", daemon=True)
        self._thread.start()

    # -- caller side ---------------------------------------------------------------------------------
    def run(self, command: str, timeout: float, cancel: threading.Event) -> dict[str, Any]:
        if self.closed:
            raise ToolError(f"terminal session {self.id} is closed")
        job = _Command(command, timeout, cancel)
        self._requests.put(job)
        if not job.done.wait(timeout + RECOVER_SECONDS + 15):
            raise ToolError(f"terminal session {self.id} did not answer; close it and open a new one")
        if job.error is not None:
            raise job.error
        assert job.result is not None
        return job.result

    def note(self, text: str) -> None:
        """Add a line to the UI's view (e.g. a read-only command run outside the shell)."""
        self.buffer.append(text.encode("utf-8"))

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._requests.put(None)
        self._thread.join(timeout=10)
        shutil.rmtree(self.home, ignore_errors=True)

    def info(self) -> dict[str, Any]:
        cwd = None
        if not self.closed and os.path.isdir(f"/proc/{self.proc.pid}"):
            try:
                cwd = os.readlink(f"/proc/{self.proc.pid}/cwd")
            except OSError:
                cwd = None
        return {"session": self.id, "name": self.name, "alive": not self.closed and self.proc.alive(),
                "busy": self.run_lock.locked(), "cwd": cwd, "output_end": self.buffer.end,
                "restarts": self.restarts, "owner": self.owner}

    # -- actor side ----------------------------------------------------------------------------------
    def _to_ui(self, data: bytes) -> None:
        """Append output to the ring buffer without the sentinel lines (held back until a line is whole)."""
        data = self._pending_ui + data
        cut = data.rfind(b"\n") + 1
        whole, rest = data[:cut], data[cut:]
        if rest and not b"<<ff-exit:".startswith(rest[:10]):   # a partial line that cannot be a sentinel
            whole, rest = data, b""
        self._pending_ui = rest
        whole = _SENTINEL_LINE.sub(b"", whole)
        if whole:
            self.buffer.append(whole)

    def _restart(self, note: str) -> None:
        try:
            self.proc.kill()
        except OSError:
            pass
        self.restarts += 1
        self._pending_ui = b""
        self.buffer.append(f"\n[session restarted: {note}]\n".encode())
        self.proc = self._spawn(self.cwd, self.env)

    def _start(self, job: _Command) -> _Running:
        token = secrets.token_hex(8)
        now = time.monotonic()
        self.buffer.append(f"$ {job.text}\n".encode("utf-8", "replace"))
        self.proc.write(f'{{ {job.text}\n}}; echo "<<ff-exit:$?:{token}>>"\n'.encode())
        return _Running(job, token, now + job.timeout, now)

    @staticmethod
    def _feed(cur: _Running, data: bytes) -> re.Match[bytes] | None:
        if len(cur.out) < MAX_COMMAND_OUTPUT:
            cur.out.extend(data)
        else:
            cur.overflow += len(data)
        cur.tail = (cur.tail + data)[-512:]
        token = (cur.probe or cur.token).encode()
        return re.search(rb"<<ff-exit:(\d+):" + token + rb">>", cur.tail)

    def _finish(self, cur: _Running, match: re.Match[bytes] | None, *, restarted: bool = False,
                exited: bool = False) -> None:
        out = bytes(cur.out)
        if match is not None and not cur.overflow:
            out = out[:len(out) - (len(cur.tail) - match.start())]
        out = _SENTINEL_LINE.sub(b"", out)
        job = cur.command
        job.result = {
            "exit_code": int(match.group(1)) if match is not None else None,
            "output": out.decode("utf-8", "replace"),
            "output_bytes_dropped": cur.overflow,
            "timed_out": cur.reason == "timeout",
            "cancelled": cur.reason == "cancelled",
            "interrupted": cur.interrupted_at is not None,
            "restarted": restarted,
            "shell_exited": exited,
            "seconds": round(time.monotonic() - cur.started, 3),
        }
        job.done.set()

    def _loop(self) -> None:
        cur: _Running | None = None
        while True:
            if self.closed and cur is not None:
                cur.command.error = ToolError(f"terminal session {self.id} was closed while the command ran")
                cur.command.done.set()
                cur = None
            data = self.proc.read(0.05)
            if data is None:   # the shell exited (an `exit` command, or it was killed)
                if cur is not None:
                    self._restart("the shell exited")
                    self._finish(cur, None, restarted=True, exited=True)
                    cur = None
                elif self.closed:
                    self.proc.kill()
                    return
                else:
                    self._restart("the shell exited")
                continue
            if data:
                self._to_ui(data)
                if cur is not None:
                    match = self._feed(cur, data)
                    if match is not None:
                        self._finish(cur, match)
                        cur = None
            now = time.monotonic()
            if cur is not None and cur.interrupted_at is None and (cur.command.cancel.is_set() or now > cur.deadline):
                cur.reason = "cancelled" if cur.command.cancel.is_set() else "timeout"
                cur.interrupted_at = now
                self.proc.interrupt()
                if self.proc.interrupt_keeps_shell:
                    cur.probe = secrets.token_hex(8)
                    self.proc.write(f'echo "<<ff-exit:$?:{cur.probe}>>"\n'.encode())
            if cur is not None and cur.interrupted_at is not None and now - cur.interrupted_at > RECOVER_SECONDS:
                self._restart(f"the command did not stop after Ctrl-C ({cur.reason})")
                self._finish(cur, None, restarted=True)
                cur = None
            if cur is None:
                try:
                    job = self._requests.get_nowait()
                except queue.Empty:
                    continue
                if job is None:
                    self.proc.kill()
                    return
                try:
                    cur = self._start(job)
                except OSError as e:
                    job.error = ToolError(f"could not write to the shell: {e}")
                    job.done.set()

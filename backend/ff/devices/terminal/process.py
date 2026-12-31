"""The shell process behind a terminal session.

POSIX: an interactive bash (``--noprofile --norc --noediting -i``) on a new pseudo-terminal that is its
controlling terminal, so Ctrl-C (written as \\x03) interrupts the foreground job and the shell survives.
Echo and output CR translation are switched off on the terminal, so the output is exactly what commands
print. A five-line Python stub (``setsid``, ``TIOCSCTTY``, ``execve``) makes the terminal controlling
without ``preexec_fn``, which is unsafe in a threaded server.

Windows: bash (Git for Windows) with pipes; there is no terminal, so an interrupt stops the shell's process
group and the session restarts. Without bash on PATH, sessions cannot start on Windows.
"""
from __future__ import annotations

import os
import select
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Protocol

from ff.tools.spec import ToolError

# argv[1] says whether LC_CTYPE was in the session's environment: Python's C-locale coercion (PEP 538) may
# add it to the stub's own environment, and the shell must get exactly the environment it was given.
_CTTY_STUB = ("import os,sys,fcntl,termios\nos.setsid()\nfcntl.ioctl(0,termios.TIOCSCTTY,0)\n"
              "env=dict(os.environ)\nsys.argv[1]=='1' or env.pop('LC_CTYPE',None)\n"
              "os.execve(sys.argv[2],sys.argv[2:],env)")


def find_shell(pty: bool) -> list[str]:
    """argv of the shell: bash when installed, else $SHELL or /bin/sh. On a terminal it is interactive
    (job control, so Ctrl-C stops only the foreground job); on pipes it reads commands as a script."""
    bash = shutil.which("bash") or ("/bin/bash" if os.path.exists("/bin/bash") else None)
    if os.name == "nt":
        # WindowsApps and System32 ship WSL launchers with incompatible paths.
        if bash and os.path.basename(os.path.dirname(bash)).lower() in {"windowsapps", "system32"}:
            bash = None
        for root in (os.getenv("ProgramW6432"), os.getenv("ProgramFiles"), os.getenv("LOCALAPPDATA")):
            if not root or bash:
                continue
            for subdir in ("Git", os.path.join("Programs", "Git")):
                candidate = os.path.join(root, subdir, "bin", "bash.exe")
                if os.path.isfile(candidate):
                    bash = candidate
                    break
    if bash:
        return [bash, "--noprofile", "--norc", "--noediting", "-i"] if pty else [bash, "--noprofile", "--norc"]
    if os.name == "nt":
        raise ToolError("terminal sessions on Windows need bash (Git for Windows) on PATH")
    other = os.environ.get("SHELL") or "/bin/sh"
    return [other, "-i"] if pty else [other]


class ShellProcess(Protocol):
    """What a session needs from its shell process."""

    pid: int
    #: True when interrupt() leaves the shell running (a real terminal), False when it ends the shell.
    interrupt_keeps_shell: bool

    def write(self, data: bytes) -> None: ...
    def read(self, timeout: float) -> bytes | None: ...   # b"" when nothing arrived, None at end of output
    def interrupt(self) -> None: ...
    def kill(self) -> None: ...
    def alive(self) -> bool: ...


class PtyShell(ShellProcess):
    interrupt_keeps_shell = True

    def __init__(self, argv: list[str], cwd: Path, env: dict[str, str]):
        import termios
        master, slave = os.openpty()
        try:
            attrs = termios.tcgetattr(slave)
            attrs[3] &= ~(termios.ECHO | termios.ECHOE | termios.ECHOK | termios.ECHONL | termios.ECHOCTL)
            attrs[1] &= ~termios.ONLCR
            termios.tcsetattr(slave, termios.TCSANOW, attrs)
            self.proc = subprocess.Popen([sys.executable, "-I", "-S", "-c", _CTTY_STUB,
                                          "1" if "LC_CTYPE" in env else "0", *argv], stdin=slave,
                                         stdout=slave, stderr=slave, cwd=cwd, env=env, close_fds=True)
        except BaseException:
            os.close(master)
            raise
        finally:
            os.close(slave)
        self.master = master
        self.pid = self.proc.pid
        self._closed = False

    def write(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            try:
                n = os.write(self.master, view)
            except BlockingIOError:
                time.sleep(0.01)
                continue
            view = view[n:]

    def read(self, timeout: float) -> bytes | None:
        if self._closed:
            return None
        ready, _, _ = select.select([self.master], [], [], timeout)
        if not ready:
            return b"" if self.proc.poll() is None else self._drain()
        try:
            data = os.read(self.master, 65536)
        except OSError:   # EIO: every process holding the terminal has exited
            return None
        return data if data else None

    def _drain(self) -> bytes | None:
        try:
            ready, _, _ = select.select([self.master], [], [], 0)
            return (os.read(self.master, 65536) or None) if ready else None
        except OSError:
            return None

    def interrupt(self) -> None:
        self.write(b"\x03")

    def alive(self) -> bool:
        return self.proc.poll() is None

    def kill(self) -> None:
        """Kill the foreground job, hang up the shell (bash passes SIGHUP to its jobs), then force it."""
        if self._closed:
            return
        try:
            foreground = os.tcgetpgrp(self.master)
        except OSError:
            foreground = None
        if foreground and foreground > 0 and foreground != self.pid:
            _signal_group(foreground, signal.SIGKILL)
        _signal_group(self.pid, signal.SIGHUP)
        try:
            self.proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            _signal_group(self.pid, signal.SIGKILL)
            self.proc.wait(timeout=5)
        self._closed = True
        os.close(self.master)


def _signal_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass


class PipeShell(ShellProcess):
    interrupt_keeps_shell = False

    def __init__(self, argv: list[str], cwd: Path, env: dict[str, str]):
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, cwd=cwd, env=env, creationflags=flags,
                                     start_new_session=os.name != "nt")
        self.pid = self.proc.pid
        self._chunks: list[bytes] = []
        self._eof = False
        self._cond = threading.Condition()
        threading.Thread(target=self._pump, name=f"ff-term-pipe-{self.pid}", daemon=True).start()

    def _pump(self) -> None:
        assert self.proc.stdout is not None
        while True:
            data = self.proc.stdout.read1(65536)
            with self._cond:
                if not data:
                    self._eof = True
                    self._cond.notify_all()
                    return
                self._chunks.append(data)
                self._cond.notify_all()

    def write(self, data: bytes) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def read(self, timeout: float) -> bytes | None:
        with self._cond:
            if not self._chunks and not self._eof:
                self._cond.wait(timeout)
            if self._chunks:
                data = b"".join(self._chunks)
                self._chunks.clear()
                return data
            return None if self._eof else b""

    def interrupt(self) -> None:
        try:
            if os.name == "nt":
                self.proc.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                os.killpg(self.pid, signal.SIGINT)
        except (ProcessLookupError, OSError):
            pass

    def alive(self) -> bool:
        return self.proc.poll() is None

    def kill(self) -> None:
        if self.proc.poll() is None:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(self.pid), "/T", "/F"], capture_output=True, timeout=10,
                               check=False)
            else:
                _signal_group(self.pid, signal.SIGKILL)
            self.proc.kill()
        self.proc.wait(timeout=5)


def default_pty() -> bool:
    return os.name != "nt"


def spawn(argv: list[str], cwd: Path, env: dict[str, str], use_pty: bool) -> ShellProcess:
    return PtyShell(argv, cwd, env) if use_pty else PipeShell(argv, cwd, env)

"""DeviceHub: the devices of this server, built once at app start from the environment.

- Desktop (`FF_DESKTOP_MODE`): `dry_run` (default; a synthetic screen, nothing real is touched), `sandbox` (a
  private Xvfb display; needs Xvfb, xdpyinfo and xdotool), or `drive` (her real screen; also needs
  `FF_DESKTOP_ALLOW_DRIVE=1`). Only operators may use the desktop in sandbox or drive mode: a real display can
  run programs. `FF_DESKTOP_SIZE=1280x800`, `FF_DESKTOP_ALLOWED_APPS=gedit` (programs opened without asking).
  A terminal emulator (xterm, gnome-terminal, konsole, ...) is refused in that list unless
  `FF_DESKTOP_ALLOW_TERMINALS=1`; even then, Enter in a terminal waits for her yes on the exact line typed.
- Browser (`FF_BROWSER_BACKEND`): `playwright` (default; Chromium with the dedicated profile in
  `FF_BROWSER_PROFILE_DIR`), `cdp` (attach to her Chrome at the loopback `FF_BROWSER_CDP` endpoint, with her
  consent), `node` (the jsdom test browser over the fixture pages in `FF_BROWSER_FIXTURES`, served at
  `FF_BROWSER_FIXTURE_BASE`, default https://fixtures.test/; fixture pages run their own scripts, so only
  for test fixtures), or `off`. `FF_BROWSER_ALLOW=*.gov.in,example.com` limits navigation to those domains.
- Workspace (`FF_AGENT_WORKSPACE`, v4's setting): the file tools, terminal sessions (one shared session
  "main") and the editor (VS Code's `code` CLI when installed).
- Web: web.search and web.fetch (`FF_WEB_SEARCH_PROVIDER` as in ff.tools.web).

Every device starts lazily on first use and stops in `close()`. `status()` reports what is really available,
and why not when it is not. v4's operators gate (FF_AGENT_OPERATORS) applies to the file, terminal, editor and
browser tools and to the desktop in every mode but dry_run.

Pause belongs to the hub, not only to the actor: a pause holds before the desktop has started and across a
mode change (the new actor starts paused), and pressing Pause or Stop never starts a desktop.
"""
from __future__ import annotations

import base64
import dataclasses
import importlib.util
import logging
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, Mapping

from ff.agentsys.config import AgentConfig, ConfigError
from ff.devices.browser import BrowserActor, DomainPolicy, NodeBackend, PlaywrightBackend
from ff.devices.browser import specs as browser_specs
from ff.devices.browser.node_backend import find_jsdom, find_node
from ff.devices.desktop import DesktopActor, Sandbox
from ff.devices.desktop import specs as desktop_specs
from ff.devices.desktop.actor import MODES
from ff.devices.desktop.safety import is_terminal_app
from ff.devices.editor import Editor, find_editor
from ff.devices.terminal import SessionManager
from ff.tools.fs import FileTools
from ff.tools.spec import ToolError, ToolSpec
from ff.tools.web import tools as web_tools
from ff.tools.web.fetch import Fetcher, fetch
from ff.tools.web.search import SearchAdapter

log = logging.getLogger("ff.runtime")
BROWSER_BACKENDS = ("playwright", "cdp", "node", "off")
MAIN_SESSION = "main"


class _Lazy:
    """Stands in for an actor in the tool specs: the real actor starts on the first call."""

    def __init__(self, get: Callable[[], Any], **attrs: Any):
        self._get = get
        for k, v in attrs.items():
            setattr(self, k, v)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._get(), name)


def chromium_installed(env: Mapping[str, str] | None = None) -> bool:
    """Has Playwright downloaded a Chromium? Looks where Playwright keeps its browsers, without starting one."""
    e = os.environ if env is None else env
    custom = e.get("PLAYWRIGHT_BROWSERS_PATH")
    if custom and custom != "0":
        places = [Path(custom)]
    elif custom == "0":
        spec = importlib.util.find_spec("playwright")
        places = [Path(spec.origin).parent / "driver" / "package" / ".local-browsers"] if spec and spec.origin else []
    elif sys.platform == "darwin":
        places = [Path.home() / "Library" / "Caches" / "ms-playwright"]
    elif sys.platform.startswith("win"):
        places = [Path(e.get("LOCALAPPDATA", str(Path.home()))) / "ms-playwright"]
    else:
        places = [Path(e.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "ms-playwright"]
    return any(p.is_dir() and any(p.glob("chromium*")) for p in places)


def _size(raw: str) -> tuple[int, int]:
    try:
        w, h = (int(x) for x in raw.lower().split("x"))
    except ValueError:
        raise ConfigError("FF_DESKTOP_SIZE must look like 1280x800") from None
    if not (320 <= w <= 7680 and 240 <= h <= 4320):
        raise ConfigError("FF_DESKTOP_SIZE is out of range")
    return w, h


class DeviceHub:
    def __init__(self, config: AgentConfig, env: Mapping[str, str] | None = None, *,
                 search: SearchAdapter | None = None, fetcher: Fetcher = fetch):
        e = os.environ if env is None else env
        self.config = config
        mode = e.get("FF_DESKTOP_MODE", "dry_run").strip() or "dry_run"
        if mode not in MODES:
            raise ConfigError(f"FF_DESKTOP_MODE must be one of {', '.join(MODES)}")
        self.drive_allowed = e.get("FF_DESKTOP_ALLOW_DRIVE", "0").strip() == "1"
        if mode == "drive" and not self.drive_allowed:
            raise ConfigError("FF_DESKTOP_MODE=drive needs FF_DESKTOP_ALLOW_DRIVE=1 (it moves her real mouse)")
        self.desktop_mode = mode
        self.desktop_size = _size(e.get("FF_DESKTOP_SIZE", "1280x800"))
        self.allowed_apps = tuple(a.strip() for a in e.get("FF_DESKTOP_ALLOWED_APPS", "").split(",") if a.strip())
        terminals = e.get("FF_DESKTOP_ALLOW_TERMINALS", "0").strip()
        if terminals not in ("0", "1", ""):
            raise ConfigError("FF_DESKTOP_ALLOW_TERMINALS must be 0 or 1")
        self.allow_terminals = terminals == "1"
        named = [a for a in self.allowed_apps if is_terminal_app(a)]
        if named and not self.allow_terminals:
            raise ConfigError(f"FF_DESKTOP_ALLOWED_APPS names a terminal emulator ({', '.join(named)}): a terminal "
                              "runs any command typed into it, so it is not opened without asking unless "
                              "FF_DESKTOP_ALLOW_TERMINALS=1 (and even then every command waits for her yes)")
        backend = (e.get("FF_BROWSER_BACKEND", "playwright").strip() or "playwright").lower()
        if backend not in BROWSER_BACKENDS:
            raise ConfigError(f"FF_BROWSER_BACKEND must be one of {', '.join(BROWSER_BACKENDS)}")
        self.browser_backend = backend
        self.browser_cdp = e.get("FF_BROWSER_CDP") or None
        if backend == "cdp" and not self.browser_cdp:
            raise ConfigError("FF_BROWSER_BACKEND=cdp needs FF_BROWSER_CDP (a loopback address like http://127.0.0.1:9222)")
        self.browser_profile_dir = Path(e.get("FF_BROWSER_PROFILE_DIR") or Path.home() / ".ff" / "browser" / "default")
        allow = tuple(d.strip() for d in e.get("FF_BROWSER_ALLOW", "").split(",") if d.strip())
        fixtures = e.get("FF_BROWSER_FIXTURES")
        self.browser_fixtures = Path(fixtures).resolve() if fixtures else None
        self.fixture_base = e.get("FF_BROWSER_FIXTURE_BASE", "https://fixtures.test/")
        if backend == "node" and (self.browser_fixtures is None or not self.browser_fixtures.is_dir()):
            raise ConfigError("FF_BROWSER_BACKEND=node needs FF_BROWSER_FIXTURES, a folder of fixture pages")
        self.domains = DomainPolicy(allow=allow or None, resolver=None) if backend == "node" else \
            DomainPolicy(allow=allow or None)
        self.root = config.workspace
        self.files = FileTools(self.root) if self.root else None
        self.terminals = (SessionManager(self.root, config=config, scratch=self.files.state.scratch)
                          if self.root and self.files else None)
        self.editor = Editor(self.root, self.files.state) if self.root and self.files else None
        self._search, self._fetcher = search, fetcher
        self._lock = threading.RLock()
        self._desktop: DesktopActor | None = None
        self._desktop_error: str | None = None
        #: Why the desktop is paused (by her), or None; applied to every actor this hub starts.
        self._desktop_paused: str | None = None
        self._browser: BrowserActor | None = None
        self._browser_error: str | None = None
        self._closed = False

    # ---- desktop --------------------------------------------------------------------------------

    def desktop_available(self) -> tuple[bool, str | None]:
        mode = self.desktop_mode
        if self._desktop_error:
            return False, self._desktop_error
        if mode == "dry_run":
            return True, None
        if mode == "sandbox":
            if not Sandbox.available():
                return False, "the sandbox needs Xvfb and xdpyinfo (apt install xvfb x11-utils)"
            if shutil.which("xdotool") is None:
                return False, "the sandbox needs xdotool (apt install xdotool)"
            return True, None
        if not self.drive_allowed:
            return False, "drive mode is not allowed (FF_DESKTOP_ALLOW_DRIVE=1)"
        if sys.platform.startswith("linux"):
            if not os.environ.get("DISPLAY"):
                return False, "no X display (DISPLAY is not set)"
            if shutil.which("xdotool") is None:
                return False, "drive mode on Linux needs xdotool"
            return True, None
        if importlib.util.find_spec("pyautogui") is None:
            return False, "drive mode here needs pyautogui (pip install pyautogui)"
        return True, None

    def desktop(self) -> DesktopActor:
        with self._lock:
            if self._closed:
                raise ToolError("the server is shutting down")
            if self._desktop is not None:
                return self._desktop
            ok, reason = self.desktop_available()
            if not ok:
                raise ToolError(f"the desktop is not available: {reason}")
            opts = {"allowed_apps": self.allowed_apps, "allow_terminals": self.allow_terminals}
            try:
                if self.desktop_mode == "dry_run":
                    actor = DesktopActor.dry_run(self.desktop_size, **opts)
                elif self.desktop_mode == "sandbox":
                    actor = DesktopActor.in_sandbox(width=self.desktop_size[0], height=self.desktop_size[1], **opts)
                else:
                    actor = DesktopActor.drive(enable=self.drive_allowed, **opts)
            except Exception as exc:  # noqa: BLE001 - reported as the device's reason
                self._desktop_error = f"the desktop could not start: {exc}"
                raise ToolError(self._desktop_error) from None
            if self._desktop_paused is not None:   # she paused before it started, or before a mode change
                actor.pause(self._desktop_paused)
            self._desktop = actor
            return actor

    def set_desktop_mode(self, mode: str) -> str:
        """Switch modes: the current actor (and its sandbox) stops; the next call starts the new one. A pause
        carries over: if the desktop was paused (by her, or by her own mouse movement), the new one starts
        paused and waits for her Resume."""
        if mode not in MODES:
            raise ToolError(f"mode must be one of {', '.join(MODES)}")
        if mode == "drive" and not self.drive_allowed:
            raise ToolError("drive mode is not allowed on this server (FF_DESKTOP_ALLOW_DRIVE=1)")
        with self._lock:
            old, self._desktop = self._desktop, None
            if old is not None and old.paused and self._desktop_paused is None:
                self._desktop_paused = old.guard.reason or "paused before the mode change."
            self.desktop_mode, self._desktop_error = mode, None  # type: ignore[assignment]
        if old is not None:
            old.close()
        return mode

    def desktop_started(self) -> DesktopActor | None:
        return self._desktop

    def restart_device(self, device: str) -> bool:
        """A device session that crashed (recovery): stop it and let the next call start a fresh one, keeping a
        desktop pause. True when there was a session to restart."""
        with self._lock:
            if device == "desktop":
                old_d, self._desktop = self._desktop, None
                old_b = None
                if old_d is not None and old_d.paused and self._desktop_paused is None:
                    self._desktop_paused = old_d.guard.reason or "paused before the restart."
            elif device == "browser":
                old_b, self._browser = self._browser, None
                old_d = None
            else:
                return False
        for stop in ((old_d.close if old_d else None), (old_b.stop if old_b else None)):
            if stop is None:
                continue
            try:
                stop()
            except Exception:  # noqa: BLE001 - the session is gone anyway
                log.exception("closing a lost %s session failed", device)
        return old_d is not None or old_b is not None

    def desktop_paused(self) -> bool:
        actor = self._desktop
        return bool(actor.paused) if actor is not None else self._desktop_paused is not None

    def pause_desktop(self, reason: str, *, stop: bool = False) -> bool:
        """Pause (or stop: pause and drop queued commands). Holds whether or not the desktop has started;
        never starts it. Returns the paused state."""
        with self._lock:
            self._desktop_paused = reason
            actor = self._desktop
        if actor is not None:
            if stop:
                actor.stop(reason)
            else:
                actor.pause(reason)
        return True

    def resume_desktop(self) -> bool:
        """Resume; returns the paused state (False)."""
        with self._lock:
            self._desktop_paused = None
            actor = self._desktop
        if actor is not None:
            actor.resume()
        return self.desktop_paused()

    def latest_screenshot(self) -> bytes | None:
        actor = self._desktop
        shots = actor.recent_screenshots() if actor is not None else []
        return base64.b64decode(shots[-1]["image_png_b64"]) if shots else None

    def desktop_status(self) -> dict[str, Any]:
        ok, reason = self.desktop_available()
        actor = self._desktop
        st = actor.status() if actor is not None else None
        screen = None
        if st and st.get("screen"):
            screen = {"width": st["screen"][0], "height": st["screen"][1]}
        elif self.desktop_mode != "drive":
            screen = {"width": self.desktop_size[0], "height": self.desktop_size[1]}
        return {"available": ok, "mode": self.desktop_mode, "paused": self.desktop_paused(),
                "screen": screen, "drive_allowed": self.drive_allowed, "reason": reason,
                "started": actor is not None}

    # ---- browser --------------------------------------------------------------------------------

    def browser_available(self) -> tuple[bool, str | None]:
        if self.browser_backend == "off":
            return False, "the browser is turned off (FF_BROWSER_BACKEND=off)"
        if self._browser_error:
            return False, self._browser_error
        if self.browser_backend == "node":
            if find_node() is None:
                return False, "node is not installed"
            if find_jsdom() is None:
                return False, "jsdom was not found (FF_JSDOM_DIR)"
            return True, None
        if importlib.util.find_spec("playwright") is None:
            return False, "no browser: Playwright is not installed (pip install playwright; playwright install chromium)"
        if self.browser_backend == "playwright" and not chromium_installed():
            return False, "no Chromium found (run: playwright install chromium)"
        return True, None

    def browser(self) -> BrowserActor:
        with self._lock:
            if self._closed:
                raise ToolError("the server is shutting down")
            if self._browser is not None:
                return self._browser
            ok, reason = self.browser_available()
            if not ok:
                raise ToolError(f"the browser is not available: {reason}")
            if self.browser_backend == "node":
                backend: Any = NodeBackend(fixture_dir=self.browser_fixtures, base_url=self.fixture_base)
            elif self.browser_backend == "cdp":
                backend = PlaywrightBackend(cdp_endpoint=self.browser_cdp)
            else:
                backend = PlaywrightBackend(profile_dir=self.browser_profile_dir,
                                            downloads_dir=self.browser_profile_dir / "downloads")
            actor = BrowserActor(backend, domains=self.domains)
            try:
                actor.start()
            except Exception as exc:  # noqa: BLE001 - reported as the device's reason
                try:
                    actor.stop()
                except Exception:  # noqa: BLE001
                    pass
                self._browser_error = f"the browser could not start: {exc}"
                raise ToolError(self._browser_error) from None
            self._browser = actor
            return actor

    def browser_started(self) -> BrowserActor | None:
        return self._browser

    def browser_status(self) -> dict[str, Any]:
        ok, reason = self.browser_available()
        obs = self._browser.last_observation if self._browser is not None else None
        return {"available": ok, "reason": reason, "profile": "default", "backend": self.browser_backend,
                "url": (obs or {}).get("url")}

    # ---- terminal, editor, workspace ------------------------------------------------------------

    def workspace_available(self) -> tuple[bool, str | None]:
        return (True, None) if self.files is not None else (False, "no workspace folder (FF_AGENT_WORKSPACE)")

    def editor_available(self) -> tuple[bool, str | None]:
        if self.editor is None:
            return False, "no workspace folder (FF_AGENT_WORKSPACE)"
        try:
            cmd = find_editor()
        except ToolError as exc:
            return False, str(exc)
        return (True, None) if cmd else (False, "VS Code 'code' command not found")

    def main_session(self) -> str:
        """The shared terminal session "main" (opened on first use); its id."""
        if self.terminals is None:
            raise ToolError("no workspace folder (FF_AGENT_WORKSPACE)")
        with self._lock:
            for s in self.terminals.sessions():
                if s["name"] == MAIN_SESSION and s["alive"]:
                    return str(s["session"])
            return self.terminals.open(MAIN_SESSION, "server").id

    def terminal_status(self) -> dict[str, Any]:
        if self.terminals is None:
            return {"available": False, "sessions": [], "reason": "no workspace folder (FF_AGENT_WORKSPACE)"}
        return {"available": True, "reason": None, "sessions": [
            {"id": s["session"], "name": s["name"], "alive": s["alive"], "cwd": s["cwd"] or "."}
            for s in self.terminals.sessions()]}

    def status(self) -> dict[str, Any]:
        editor_ok, editor_reason = self.editor_available()
        cmd = None
        if editor_ok:
            try:
                cmd = " ".join(find_editor() or []) or None
            except ToolError:
                cmd = None
        return {"desktop": self.desktop_status(), "browser": self.browser_status(),
                "terminal": self.terminal_status(),
                "editor": {"available": editor_ok, "command": cmd, "reason": editor_reason},
                "workspace": {"enabled": self.root is not None, "root_name": self.root.name if self.root else None}}

    # ---- tools ----------------------------------------------------------------------------------

    def tool_entries(self) -> list[tuple[ToolSpec, dict[str, Any]]]:
        """Every device tool with its registry options (availability, operators gate, observation device).
        Tools are listed whether or not their device is up, so agent definitions and prompts stay stable."""
        out: list[tuple[ToolSpec, dict[str, Any]]] = []
        desk = _Lazy(self.desktop, resource="desktop:0")
        # A real display (sandbox or drive) can run programs, so it is for operators; dry_run touches nothing.
        drive_gate = (lambda args: self.desktop_mode != "dry_run")
        for s in desktop_specs(desk):  # type: ignore[arg-type]
            out.append((s, {"availability": self.desktop_available, "gate": drive_gate, "device": "desktop"}))
        page = _Lazy(self.browser, resource="browser:default", profile="default")
        for s in browser_specs(page):  # type: ignore[arg-type]
            out.append((s, {"availability": self.browser_available, "operators_only": True, "device": "browser"}))
        # With no workspace the tools are still listed (and refused when called); they need a folder to build.
        root = self.root or Path(tempfile.mkdtemp(prefix="ff-no-workspace-"))
        files = self.files or FileTools(root)
        for s in files.specs():
            out.append((s, {"availability": self.workspace_available, "operators_only": True}))
        terminals = self.terminals or SessionManager(root, config=self.config)
        for s in terminals.specs():
            out.append((self._with_main(s), {"availability": self.workspace_available, "operators_only": True}))
        editor = self.editor or Editor(root, files.state)
        for s in editor.specs():
            avail = self.editor_available if s.name != "editor.diagnostics" else self.workspace_available
            out.append((s, {"availability": avail, "operators_only": True}))
        for s in web_tools.specs(self._search, fetcher=self._fetcher) if self._search is not None else \
                web_tools.specs(fetcher=self._fetcher):
            out.append((s, {}))
        if not any(s.name == "web.search" for s, _ in out):
            out.append((_search_off(), {"availability": lambda: (False, "web search is off (FF_WEB_SEARCH_PROVIDER=off)")}))
        return out

    def _with_main(self, spec: ToolSpec) -> ToolSpec:
        """The terminal tool, opening the shared session "main" before its first call."""
        handler = spec.handler

        def wrapped(ctx: Any, args: dict[str, Any]) -> dict[str, Any]:
            if self.terminals is not None:
                self.main_session()
            return handler(ctx, args)
        return dataclasses.replace(spec, handler=wrapped)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            desktop, self._desktop = self._desktop, None
            browser, self._browser = self._browser, None
        for stop in ((desktop.close if desktop else None), (browser.stop if browser else None),
                     (self.terminals.close_all if self.terminals else None)):
            if stop is None:
                continue
            try:
                stop()
            except Exception:  # noqa: BLE001 - shut down the rest anyway
                log.exception("device shutdown failed")


def _search_off() -> ToolSpec:
    """web.search's catalogue entry when search is off: listed (agent definitions name it), never callable."""
    def handler(ctx: Any, args: dict[str, Any]) -> dict[str, Any]:
        raise ToolError("web search is off on this server")
    return ToolSpec("web.search", "web", "T2", "Search the web (turned off on this server).",
                    dict(web_tools.SEARCH_SCHEMA), handler)

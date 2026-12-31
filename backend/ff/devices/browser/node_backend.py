"""A test backend that runs the real ``indexer.js`` on fixture HTML in node + jsdom.

It implements ``BrowserBackend`` well enough to test the indexer, the page-state text, the policy
gates and the actor end to end without a browser binary: tabs with history, navigation to fixture
pages (with redirects), clicks that follow links, open popups, submit forms and trigger downloads,
typing with input/change events, selects, key presses with implicit form submission, scrolling
over a simple deterministic layout (see ``node_harness.js``) and dialogs. It has no renderer, so
``screenshot`` fails with a clear error.

Fixture pages run their own scripts. Use this backend only with fixture HTML written for tests.
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urldefrag, urlsplit

from .backend import (
    INDEXER_PATH,
    BackendEvent,
    BrowserError,
    TabInfo,
    Target,
    UrlGuard,
    safe_download_name,
    unique_path,
)

HARNESS_PATH = Path(__file__).with_name("node_harness.js")
REPO_ROOT = Path(__file__).resolve().parents[4]
MAX_REDIRECTS = 5


def find_jsdom(explicit: str | os.PathLike[str] | None = None) -> Path | None:
    """The node_modules folder that holds jsdom: the argument, $FF_JSDOM_DIR, or frontend/node_modules."""
    for candidate in (explicit, os.environ.get("FF_JSDOM_DIR"), REPO_ROOT / "frontend" / "node_modules"):
        if candidate and (Path(candidate) / "jsdom" / "package.json").is_file():
            return Path(candidate)
    return None


def find_node(explicit: str | None = None) -> str | None:
    return explicit or shutil.which("node")


class NodeBackend:
    def __init__(self, fixtures: Mapping[str, str] | None = None, *, fixture_dir: Path | None = None,
                 base_url: str = "https://fixtures.test/", redirects: Mapping[str, str] | None = None,
                 downloads_dir: Path | None = None, node: str | None = None,
                 jsdom_dir: str | os.PathLike[str] | None = None, timeout_s: float = 20.0):
        self.fixtures = {urldefrag(k)[0]: v for k, v in (fixtures or {}).items()}
        self.fixture_dir = fixture_dir.resolve() if fixture_dir else None
        self.base_url = base_url if base_url.endswith("/") else base_url + "/"
        self.redirects = {urldefrag(k)[0]: v for k, v in (redirects or {}).items()}
        self.downloads_dir = downloads_dir
        self.timeout_s = timeout_s
        self._node = find_node(node)
        self._jsdom = find_jsdom(jsdom_dir)
        self._proc: subprocess.Popen[str] | None = None
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._seq = 0
        self._guard: UrlGuard = lambda url: None
        self._tabs: dict[str, dict[str, Any]] = {}
        self._current: str | None = None
        self._tab_seq = 0
        self._events: list[BackendEvent] = []
        #: Every form submission the pages made, for tests to assert on.
        self.submissions: list[dict[str, Any]] = []
        #: Every file upload, as (ref, path).
        self.uploads: list[tuple[str, Path]] = []

    # ---- process ---------------------------------------------------------------------------

    def start(self, guard: UrlGuard) -> None:
        if not self._node:
            raise BrowserError("node is not installed")
        if not self._jsdom:
            raise BrowserError("jsdom was not found (set FF_JSDOM_DIR to a node_modules folder holding it)")
        self._guard = guard
        self._proc = subprocess.Popen(
            [self._node, str(HARNESS_PATH), str(self._jsdom), str(INDEXER_PATH)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
        threading.Thread(target=self._pump, args=(self._proc,), daemon=True, name="ff-node-harness").start()
        self._open_tab("about:blank")

    def _pump(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            self._lines.put(line)
        self._lines.put(None)

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
            proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            proc.kill()
            proc.wait(timeout=5)

    def _call(self, cmd: str, **kw: Any) -> Any:
        if self._proc is None or self._proc.stdin is None:
            raise BrowserError("the test browser is not running")
        self._seq += 1
        msg = {"id": self._seq, "cmd": cmd, **kw}
        try:
            self._proc.stdin.write(json.dumps(msg) + "\n")
            self._proc.stdin.flush()
        except OSError as exc:
            raise BrowserError(f"the test browser stopped: {exc}") from None
        deadline = time.monotonic() + self.timeout_s
        while True:
            try:
                line = self._lines.get(timeout=max(0.01, deadline - time.monotonic()))
            except queue.Empty:
                raise BrowserError(f"the test browser did not answer {cmd} in time") from None
            if line is None:
                raise BrowserError("the test browser exited")
            reply = json.loads(line)
            if reply.get("id") != self._seq:
                continue
            if not reply.get("ok"):
                raise BrowserError(reply.get("error", "error"))
            return reply.get("result")

    # ---- fixtures --------------------------------------------------------------------------

    def _html_for(self, url: str) -> str:
        if url == "about:blank":
            return "<html><head></head><body></body></html>"
        key = urldefrag(url)[0]
        if key in self.fixtures:
            return self.fixtures[key]
        if self.fixture_dir and key.startswith(self.base_url):
            rel = urlsplit(key).path[len(urlsplit(self.base_url).path):] or "index.html"
            path = (self.fixture_dir / rel).resolve()
            if path.is_relative_to(self.fixture_dir) and path.is_file():
                return path.read_text(encoding="utf-8")
        raise BrowserError(f"could not open {url}: no such page (net::ERR_NAME_NOT_RESOLVED)")

    def _resolve(self, url: str) -> str:
        """Follow fixture redirects, applying the guard to every hop."""
        for _ in range(MAX_REDIRECTS + 1):
            nxt = self.redirects.get(urldefrag(url)[0])
            if nxt is None:
                return url
            reason = self._guard(nxt)
            if reason:
                self._events.append(BackendEvent("blocked", {"url": nxt, "reason": reason, "via": "redirect"}))
                raise BrowserError(f"the page redirected to {nxt}, which was not opened: {reason}")
            url = nxt
        raise BrowserError("too many redirects")

    # ---- tabs ------------------------------------------------------------------------------

    def _load(self, tab_id: str, url: str, push: bool = True) -> None:
        url = self._resolve(url)
        html = self._html_for(url)
        self._call("load", tab=tab_id, url=url, html=html)
        tab = self._tabs[tab_id]
        if push:
            del tab["history"][tab["pos"] + 1:]
            tab["history"].append(url)
            tab["pos"] = len(tab["history"]) - 1

    def _open_tab(self, url: str) -> str:
        self._tab_seq += 1
        tab_id = f"t{self._tab_seq}"
        self._tabs[tab_id] = {"history": [], "pos": -1}
        self._current = tab_id
        try:
            self._load(tab_id, url)
        except BrowserError:
            self._load(tab_id, "about:blank")
            raise
        return tab_id

    def _cur(self) -> str:
        if self._current is None:
            raise BrowserError("no tab is open")
        return self._current

    def tabs(self) -> list[TabInfo]:
        out = []
        for tab_id in self._tabs:
            info = self._call("info", tab=tab_id)
            out.append(TabInfo(tab_id, info["title"], info["url"], tab_id == self._current))
        return out

    def new_tab(self, url: str | None) -> None:
        self._open_tab(url or "about:blank")

    def switch_tab(self, tab_id: str) -> None:
        if tab_id not in self._tabs:
            raise BrowserError(f"no tab {tab_id}")
        self._current = tab_id

    def close_tab(self, tab_id: str) -> None:
        if tab_id not in self._tabs:
            raise BrowserError(f"no tab {tab_id}")
        self._call("close", tab=tab_id)
        del self._tabs[tab_id]
        if not self._tabs:
            self._open_tab("about:blank")
        elif self._current == tab_id:
            self._current = list(self._tabs)[-1]

    def navigate(self, url: str) -> None:
        self._load(self._cur(), url)

    def back(self) -> None:
        tab = self._tabs[self._cur()]
        if tab["pos"] <= 0:
            raise BrowserError("there is no earlier page in this tab")
        tab["pos"] -= 1
        self._load(self._cur(), tab["history"][tab["pos"]], push=False)

    def blank(self, tab_id: str) -> None:
        self._load(tab_id, "about:blank")

    # ---- page ------------------------------------------------------------------------------

    def run_indexer(self, op: str, arg: dict[str, Any]) -> Any:
        return self._call("eval", tab=self._cur(), op=op, arg=arg)

    def settle(self) -> None:
        """Pages here have no network, so there is nothing to wait for."""

    def _after(self, result: Mapping[str, Any]) -> None:
        """Apply what an action set in motion: submissions, downloads, popups and navigation."""
        for sub in result.get("submitted", []):
            self.submissions.append(sub)
            self._events.append(BackendEvent("submitted", {"action": sub.get("action"), "method": sub.get("method")}))
        for dl in result.get("downloads", []):
            self._download(dl["url"], dl.get("name") or "")
        for url in result.get("open", []):
            reason = self._guard(url)
            if reason:
                self._events.append(BackendEvent("blocked", {"url": url, "reason": reason, "via": "new tab"}))
                continue
            self._open_tab(url)
            self._events.append(BackendEvent("tab_opened", {"tab": self._current, "url": url}))
        nav = result.get("navigate")
        if nav:
            reason = self._guard(nav)
            if reason:
                self._events.append(BackendEvent("blocked", {"url": nav, "reason": reason, "via": "link"}))
                raise BrowserError(f"the link leads to {nav}, which was not opened: {reason}")
            self._load(self._cur(), nav)

    def _download(self, url: str, name: str) -> None:
        if self.downloads_dir is None:
            self._events.append(BackendEvent("download", {"url": url, "saved": False,
                                                          "reason": "downloads are off for this profile"}))
            return
        reason = self._guard(url)
        if reason:
            self._events.append(BackendEvent("blocked", {"url": url, "reason": reason, "via": "download"}))
            return
        body = self._html_for(url).encode("utf-8")
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        path = unique_path(self.downloads_dir, safe_download_name(name, "download"))
        path.write_bytes(body)
        self._events.append(BackendEvent("download", {"url": url, "saved": True, "name": path.name,
                                                      "path": str(path), "bytes": len(body)}))

    def click(self, target: Target) -> None:
        self._after(self._call("click", tab=self._cur(), ref=target.ref))

    def type(self, target: Target, text: str, clear: bool, submit: bool) -> None:
        self._after(self._call("type", tab=self._cur(), ref=target.ref, text=text, clear=clear, submit=submit))

    def select(self, target: Target, values: list[str]) -> list[str]:
        result = self._call("select", tab=self._cur(), ref=target.ref, values=values)
        self._after(result)
        return list(result.get("selected", []))

    def press(self, key: str) -> None:
        self._after(self._call("press", tab=self._cur(), key=" " if key == "Space" else key))

    def scroll(self, direction: str, pages: float, target: Target | None) -> None:
        if direction not in ("up", "down"):
            raise BrowserError("the test browser scrolls up and down only")
        signed = pages if direction == "down" else -pages
        self._after(self._call("scroll", tab=self._cur(), pages=signed, ref=target.ref if target else None))

    def wait_text(self, text: str, timeout_s: float) -> bool:
        deadline = time.monotonic() + timeout_s
        while True:
            if self._call("has_text", tab=self._cur(), text=text)["found"]:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def screenshot(self) -> bytes:
        raise BrowserError("the jsdom test backend has no renderer; screenshots need the Playwright backend")

    def upload(self, target: Target, path: Path, is_file_input: bool) -> None:
        self.uploads.append((target.ref, path))
        self._after(self._call("upload", tab=self._cur(), ref=target.ref, name=path.name))

    def arm_dialog(self, accept: bool, prompt_text: str | None, refuse_pattern: str | None) -> None:
        for tab_id in self._tabs:
            self._call("arm", tab=tab_id, accept=accept, text=prompt_text, refuse=refuse_pattern)

    def disarm_dialog(self) -> None:
        for tab_id in self._tabs:
            self._call("disarm", tab=tab_id)

    def drain_events(self) -> list[BackendEvent]:
        events, self._events = self._events, []
        for tab_id in self._tabs:
            for e in self._call("events", tab=tab_id)["events"]:
                events.append(BackendEvent(e.pop("kind"), e))
        return events

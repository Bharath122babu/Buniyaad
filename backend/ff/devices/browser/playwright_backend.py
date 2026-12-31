"""The real browser backend: Chromium driven over CDP with Playwright's sync API.

Two ways in:
- ``PlaywrightBackend(profile_dir=...)`` launches Chromium with a dedicated persistent profile
  (its own cookies and sign-ins, never her everyday profile, passwords kept out of the OS keyring,
  service workers blocked so every navigation passes the route check);
- ``PlaywrightBackend(cdp_endpoint="http://127.0.0.1:9222")`` attaches to her own Chrome, started by
  her with ``--remote-debugging-port``, with her consent. Only loopback endpoints are accepted. The
  agent works in tabs it opens (and popups from them); her own tabs are never listed or touched, and
  closing the backend closes only the agent's tabs.

Elements are found by the refs the indexer writes: ``[data-ff-ref="e12"]``, inside
``frame_locator('[data-ff-frame="f1"]')`` for each same-origin iframe in the chain (Playwright's CSS
engine pierces open shadow roots). Navigation requests are checked against the domain policy in a
route handler and aborted when refused; redirect hops, which a route does not see, are checked on the
request event and the actor blanks any tab that ends on a refused address. Dialogs are dismissed
unless the actor armed an answer. Downloads are saved into the profile's downloads folder under a
sanitised name.

All methods run on the actor's worker thread: the sync API is bound to the thread that started it.
"""
from __future__ import annotations

import ipaddress
import re
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

from .backend import (
    BackendEvent,
    BrowserError,
    TabInfo,
    Target,
    UrlGuard,
    load_indexer_source,
    safe_download_name,
    unique_path,
)

LOOPBACK_NAMES = ("localhost",)


def validate_cdp_endpoint(endpoint: str) -> str:
    """``endpoint`` when it names a DevTools endpoint on this machine; ValueError otherwise."""
    parts = urlsplit((endpoint or "").strip())
    if parts.scheme not in ("http", "https", "ws", "wss"):
        raise ValueError("the CDP endpoint must start with http://, https://, ws:// or wss://")
    if parts.username or parts.password:
        raise ValueError("the CDP endpoint must not carry credentials")
    host = (parts.hostname or "").lower()
    if host not in LOOPBACK_NAMES:
        try:
            if not ipaddress.ip_address(host).is_loopback:
                raise ValueError
        except ValueError:
            raise ValueError("only a browser on this machine (127.0.0.1, ::1 or localhost) may be attached") from None
    try:
        port = parts.port
    except ValueError:
        raise ValueError("the CDP endpoint has a bad port") from None
    if port is None:
        raise ValueError("the CDP endpoint needs a port, e.g. http://127.0.0.1:9222")
    return endpoint.strip()


def launch_args(extra: tuple[str, ...] = ()) -> list[str]:
    """Chromium flags for the dedicated profile."""
    args = [
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-sync",
        "--password-store=basic",        # keep the profile's secrets out of her OS keyring
        "--use-mock-keychain",           # macOS: the same, without a keychain prompt
        "--disable-features=Translate,MediaRouter",
    ]
    for flag in extra:
        if not re.fullmatch(r"--[a-z0-9\-]+(=[^\s]+)?", flag):
            raise ValueError(f"bad Chromium flag {flag!r}")
        if flag.split("=")[0] in ("--remote-debugging-port", "--remote-debugging-address", "--remote-allow-origins"):
            raise ValueError("remote debugging flags are not allowed on the agent's profile")
        args.append(flag)
    return args


def selectors_for(target: Target) -> tuple[list[str], str]:
    """(frame selectors from the top document inwards, element selector) for a ref."""
    return [f'[data-ff-frame="{f}"]' for f in target.frames], f'[data-ff-ref="{target.ref}"]'


def build_locator(page: Any, target: Target) -> Any:
    frames, element = selectors_for(target)
    root = page
    for sel in frames:
        root = root.frame_locator(sel)
    return root.locator(element)


@dataclass
class _Arm:
    accept: bool
    text: str | None
    refuse: str | None


class PlaywrightBackend:
    def __init__(self, *, profile_dir: Path | None = None, cdp_endpoint: str | None = None, headless: bool = True,
                 downloads_dir: Path | None = None, executable_path: str | None = None, channel: str | None = None,
                 viewport: tuple[int, int] = (1280, 800), extra_args: tuple[str, ...] = (),
                 action_timeout_ms: int = 5000, navigation_timeout_ms: int = 30000):
        if (profile_dir is None) == (cdp_endpoint is None):
            raise ValueError("give exactly one of profile_dir (dedicated profile) or cdp_endpoint (her Chrome)")
        self.profile_dir = Path(profile_dir).expanduser().resolve() if profile_dir else None
        self.cdp_endpoint = validate_cdp_endpoint(cdp_endpoint) if cdp_endpoint else None
        self.headless = headless
        self.downloads_dir = Path(downloads_dir).expanduser().resolve() if downloads_dir else None
        self.executable_path = executable_path
        self.channel = channel
        self.viewport = viewport
        self.args = launch_args(tuple(extra_args))
        self.action_timeout_ms = action_timeout_ms
        self.navigation_timeout_ms = navigation_timeout_ms
        self._eval = f"([op, arg]) => ({load_indexer_source()})[op](arg)"
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._pages: list[Any] = []
        self._ids: dict[int, str] = {}
        self._current: Any = None
        self._seq = 0
        self._guard: UrlGuard = lambda url: None
        self._events: list[BackendEvent] = []
        self._arm: _Arm | None = None
        self._opening_own = False                   # a page event now is a tab the agent asked for

    # ---- lifecycle -------------------------------------------------------------------------

    def launch_options(self) -> dict[str, Any]:
        """Keyword arguments for ``chromium.launch_persistent_context`` (dedicated profile only)."""
        assert self.profile_dir is not None
        opts: dict[str, Any] = {
            "user_data_dir": str(self.profile_dir),
            "headless": self.headless,
            "args": self.args,
            "accept_downloads": self.downloads_dir is not None,
            "viewport": {"width": self.viewport[0], "height": self.viewport[1]},
            "service_workers": "block",
        }
        if self.executable_path:
            opts["executable_path"] = self.executable_path
        if self.channel:
            opts["channel"] = self.channel
        return opts

    def start(self, guard: UrlGuard) -> None:
        from playwright.sync_api import Error, sync_playwright

        self._guard = guard
        try:
            self._pw = sync_playwright().start()
            if self.cdp_endpoint:
                self._browser = self._pw.chromium.connect_over_cdp(self.cdp_endpoint)
                contexts = self._browser.contexts
                self._context = contexts[0] if contexts else self._browser.new_context()
                self._context.on("page", self._on_context_page)
                self._attach(self._new_page())
            else:
                assert self.profile_dir is not None
                self.profile_dir.mkdir(parents=True, exist_ok=True)
                self._context = self._pw.chromium.launch_persistent_context(**self.launch_options())
                self._context.on("page", self._on_context_page)
                for page in self._context.pages:
                    self._attach(page)
                if not self._pages:
                    self._attach(self._new_page())
            self._context.set_default_timeout(self.action_timeout_ms)
            self._context.set_default_navigation_timeout(self.navigation_timeout_ms)
        except Error as exc:
            self.close()
            raise BrowserError(f"the browser could not start: {_first_line(exc)}") from None

    def close(self) -> None:
        from playwright.sync_api import Error

        try:
            if self.cdp_endpoint:
                for page in list(self._pages):      # only the agent's tabs; her browser stays as it was
                    if not page.is_closed():
                        page.close()
            elif self._context is not None:
                self._context.close()
        except Error:
            pass
        finally:
            if self._pw is not None:
                self._pw.stop()
            self._pw = self._browser = self._context = self._current = None
            self._pages = []
            self._ids = {}

    # ---- page bookkeeping ------------------------------------------------------------------

    def _attach(self, page: Any) -> None:
        if id(page) in self._ids:
            return
        self._seq += 1
        self._ids[id(page)] = f"t{self._seq}"
        self._pages.append(page)
        self._current = page
        page.route("**/*", self._route)
        page.on("request", self._on_request)
        page.on("dialog", self._on_dialog)
        page.on("download", self._on_download)
        page.on("close", self._on_close)

    def _new_page(self) -> Any:
        self._opening_own = True
        try:
            return self._context.new_page()
        finally:
            self._opening_own = False

    def _on_context_page(self, page: Any) -> None:
        if id(page) in self._ids:
            return
        if self._opening_own:
            self._attach(page)
            return
        opener = page.opener()
        if self.cdp_endpoint and (opener is None or id(opener) not in self._ids):
            return                                  # one of her own tabs
        self._attach(page)
        self._events.append(BackendEvent("tab_opened", {"tab": self._ids[id(page)], "url": page.url}))

    def _on_close(self, page: Any) -> None:
        self._pages = [p for p in self._pages if p is not page]
        self._ids.pop(id(page), None)
        if self._current is page:
            self._current = self._pages[-1] if self._pages else None

    def _route(self, route: Any, request: Any) -> None:
        if request.is_navigation_request():
            reason = self._guard(request.url)
            if reason:
                self._events.append(BackendEvent("blocked", {"url": request.url, "reason": reason,
                                                             "via": "navigation"}))
                route.abort("blockedbyclient")
                return
        route.fallback()

    def _on_request(self, request: Any) -> None:
        if request.is_navigation_request() and request.redirected_from is not None:
            reason = self._guard(request.url)
            if reason:
                self._events.append(BackendEvent("blocked", {"url": request.url, "reason": reason,
                                                             "via": "redirect"}))

    def _on_dialog(self, dialog: Any) -> None:
        from playwright.sync_api import Error

        arm, self._arm = self._arm, None
        message = (dialog.message or "")[:500]
        accept = bool(arm and arm.accept)
        needs_approval = False
        if accept and arm and arm.refuse and re.search(arm.refuse, message, re.I):
            accept, needs_approval = False, True
        try:
            if accept:
                if dialog.type == "prompt" and arm and arm.text is not None:
                    dialog.accept(arm.text)
                else:
                    dialog.accept()
            else:
                dialog.dismiss()
        except Error:
            pass                                    # the page went away first
        self._events.append(BackendEvent("dialog", {"type": dialog.type, "message": message, "accepted": accept,
                                                    "needs_approval": needs_approval}))

    def _on_download(self, download: Any) -> None:
        from playwright.sync_api import Error

        reason = self._guard(download.url)
        if self.downloads_dir is None or reason:
            download.cancel()
            if reason:
                self._events.append(BackendEvent("blocked", {"url": download.url, "reason": reason, "via": "download"}))
            else:
                self._events.append(BackendEvent("download", {"url": download.url, "saved": False,
                                                              "reason": "downloads are off for this profile"}))
            return
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        path = unique_path(self.downloads_dir, safe_download_name(download.suggested_filename))
        try:
            download.save_as(path)
        except Error as exc:
            self._events.append(BackendEvent("download", {"url": download.url, "saved": False,
                                                          "reason": _first_line(exc)}))
            return
        self._events.append(BackendEvent("download", {"url": download.url, "saved": True, "name": path.name,
                                                      "path": str(path), "bytes": path.stat().st_size}))

    def _page(self) -> Any:
        if self._current is None or self._current.is_closed():
            open_pages = [p for p in self._pages if not p.is_closed()]
            if not open_pages:
                raise BrowserError("no tab is open")
            self._current = open_pages[-1]
        return self._current

    def _by_id(self, tab_id: str) -> Any:
        for page in self._pages:
            if self._ids.get(id(page)) == tab_id and not page.is_closed():
                return page
        raise BrowserError(f"no tab {tab_id}")

    @contextmanager
    def _errors(self, what: str) -> Iterator[None]:
        from playwright.sync_api import Error

        try:
            yield
        except Error as exc:
            raise BrowserError(f"{what} failed: {_first_line(exc)}") from None

    # ---- tabs and navigation ---------------------------------------------------------------

    def tabs(self) -> list[TabInfo]:
        from playwright.sync_api import Error

        out = []
        current = self._page() if self._pages else None
        for page in self._pages:
            if page.is_closed():
                continue
            try:
                title = page.title()
            except Error:
                title = ""                          # mid-navigation
            out.append(TabInfo(self._ids[id(page)], title, page.url, page is current))
        return out

    def new_tab(self, url: str | None) -> None:
        with self._errors("opening a tab"):
            page = self._new_page()
            self._attach(page)
            if url:
                page.goto(url, wait_until="domcontentloaded")

    def switch_tab(self, tab_id: str) -> None:
        page = self._by_id(tab_id)
        self._current = page
        with self._errors("switching tabs"):
            page.bring_to_front()

    def close_tab(self, tab_id: str) -> None:
        page = self._by_id(tab_id)
        with self._errors("closing the tab"):
            if len([p for p in self._pages if not p.is_closed()]) == 1:
                self.new_tab(None)
            page.close()

    def navigate(self, url: str) -> None:
        with self._errors(f"opening {url}"):
            self._page().goto(url, wait_until="domcontentloaded")

    def back(self) -> None:
        with self._errors("going back"):
            if self._page().go_back(wait_until="domcontentloaded") is None:
                raise BrowserError("there is no earlier page in this tab")

    def blank(self, tab_id: str) -> None:
        with self._errors("leaving the page"):
            self._by_id(tab_id).goto("about:blank")

    # ---- the page --------------------------------------------------------------------------

    def run_indexer(self, op: str, arg: dict[str, Any]) -> Any:
        from playwright.sync_api import Error

        page = self._page()
        try:
            return page.evaluate(self._eval, [op, arg])
        except Error as exc:
            if "context was destroyed" not in str(exc).lower():
                raise BrowserError(f"reading the page failed: {_first_line(exc)}") from None
        self.settle()                               # the page navigated mid-script: read the new document once
        with self._errors("reading the page"):
            return page.evaluate(self._eval, [op, arg])

    def settle(self) -> None:
        from playwright.sync_api import Error

        page = self._page()
        try:
            page.wait_for_load_state("domcontentloaded", timeout=3000)
        except Error:
            pass                                    # a slow page is still usable; the state shows what is there

    def click(self, target: Target) -> None:
        with self._errors(f"clicking {target.ref}"):
            build_locator(self._page(), target).click()

    def type(self, target: Target, text: str, clear: bool, submit: bool) -> None:
        with self._errors(f"typing into {target.ref}"):
            loc = build_locator(self._page(), target)
            if clear:
                loc.fill(text)
            else:
                loc.press_sequentially(text)
            if submit:
                loc.press("Enter")

    def select(self, target: Target, values: list[str]) -> list[str]:
        with self._errors(f"choosing in {target.ref}"):
            return list(build_locator(self._page(), target).select_option(values))

    def press(self, key: str) -> None:
        with self._errors(f"pressing {key}"):
            self._page().keyboard.press(key)

    def scroll(self, direction: str, pages: float, target: Target | None) -> None:
        dx, dy = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}[direction]
        page = self._page()
        with self._errors("scrolling"):
            if target is not None:
                build_locator(page, target).evaluate(
                    "(e, d) => e.scrollBy(d[0] * e.clientWidth, d[1] * e.clientHeight)", [dx * pages, dy * pages])
                return
            size = page.viewport_size or page.evaluate("() => ({width: innerWidth, height: innerHeight})")
            w, h = size["width"], size["height"]
            page.mouse.move(w / 2, h / 2)
            page.mouse.wheel(dx * pages * w, dy * pages * h)
            page.wait_for_timeout(200)

    def wait_text(self, text: str, timeout_s: float) -> bool:
        from playwright.sync_api import TimeoutError as PlaywrightTimeout

        with self._errors("waiting for text"):
            try:
                self._page().get_by_text(text).first.wait_for(state="visible", timeout=timeout_s * 1000)
                return True
            except PlaywrightTimeout:
                return False

    def sleep(self, seconds: float) -> None:
        with self._errors("waiting"):
            self._page().wait_for_timeout(seconds * 1000)

    def screenshot(self) -> bytes:
        with self._errors("taking a screenshot"):
            return self._page().screenshot(type="png")

    def upload(self, target: Target, path: Path, is_file_input: bool) -> None:
        page = self._page()
        with self._errors(f"uploading into {target.ref}"):
            loc = build_locator(page, target)
            if is_file_input:
                loc.set_input_files(str(path))
            else:
                with page.expect_file_chooser() as chooser:
                    loc.click()
                chooser.value.set_files(str(path))

    def arm_dialog(self, accept: bool, prompt_text: str | None, refuse_pattern: str | None) -> None:
        self._arm = _Arm(accept, prompt_text, refuse_pattern)

    def disarm_dialog(self) -> None:
        self._arm = None

    def drain_events(self) -> list[BackendEvent]:
        events, self._events = self._events, []
        return events


def _first_line(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()
    return (text[0] if text else type(exc).__name__)[:300]

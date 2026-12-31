"""PlaywrightBackend: the parts that need no browser, run against small fakes, plus one real-Chromium
test that skips when no Chromium is installed (none is in this build environment)."""
from __future__ import annotations

import functools
import http.server
import threading
from pathlib import Path
from typing import Any

import pytest

from ff.devices.browser.backend import Target
from ff.devices.browser.playwright_backend import (
    PlaywrightBackend,
    build_locator,
    launch_args,
    selectors_for,
    validate_cdp_endpoint,
)

from .helpers import FIXTURES


def test_cdp_endpoint_validation() -> None:
    for ok in ("http://127.0.0.1:9222", "ws://localhost:9222/devtools/browser/abc", "http://[::1]:9333/"):
        assert validate_cdp_endpoint(ok) == ok
    for bad, msg in (("http://192.168.1.4:9222", "this machine"), ("http://example.com:9222", "this machine"),
                     ("file:///tmp/x", "must start"), ("http://127.0.0.1", "needs a port"),
                     ("http://u:p@127.0.0.1:9222", "credentials"), ("http://127.0.0.1:99999", "bad port")):
        with pytest.raises(ValueError, match=msg):
            validate_cdp_endpoint(bad)


def test_launch_args() -> None:
    args = launch_args(("--lang=hi-IN",))
    assert "--no-first-run" in args and "--password-store=basic" in args and args[-1] == "--lang=hi-IN"
    for bad in ("--remote-debugging-port=9222", "--remote-allow-origins=*", "no-dashes", "--x; rm -rf /"):
        with pytest.raises(ValueError):
            launch_args((bad,))


def test_constructor_and_launch_options(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="exactly one"):
        PlaywrightBackend()
    with pytest.raises(ValueError, match="exactly one"):
        PlaywrightBackend(profile_dir=tmp_path, cdp_endpoint="http://127.0.0.1:9222")
    with pytest.raises(ValueError, match="this machine"):
        PlaywrightBackend(cdp_endpoint="http://10.0.0.2:9222")
    b = PlaywrightBackend(profile_dir=tmp_path / "p", downloads_dir=tmp_path / "dl", viewport=(1024, 700))
    opts = b.launch_options()
    assert opts["user_data_dir"] == str((tmp_path / "p").resolve())
    assert opts["accept_downloads"] is True and opts["service_workers"] == "block"
    assert opts["viewport"] == {"width": 1024, "height": 700} and opts["headless"] is True
    assert PlaywrightBackend(profile_dir=tmp_path).launch_options()["accept_downloads"] is False
    assert "=> (" in b._eval and "data-ff-ref" in b._eval      # the indexer is embedded in the evaluate call


class FakeRoot:
    def __init__(self, path: tuple[str, ...] = ()) -> None:
        self.path = path

    def frame_locator(self, sel: str) -> "FakeRoot":
        return FakeRoot(self.path + (f"frame:{sel}",))

    def locator(self, sel: str) -> "FakeRoot":
        return FakeRoot(self.path + (f"el:{sel}",))


def test_locators_from_refs() -> None:
    assert selectors_for(Target("e12")) == ([], '[data-ff-ref="e12"]')
    loc = build_locator(FakeRoot(), Target("e7", ("f1", "f3")))
    assert loc.path == ('frame:[data-ff-frame="f1"]', 'frame:[data-ff-frame="f3"]', 'el:[data-ff-ref="e7"]')


class FakeRequest:
    def __init__(self, url: str, nav: bool = True, redirected_from: Any = None) -> None:
        self.url, self._nav, self.redirected_from = url, nav, redirected_from

    def is_navigation_request(self) -> bool:
        return self._nav


class FakeRoute:
    def __init__(self) -> None:
        self.done = ""

    def abort(self, code: str) -> None:
        self.done = f"abort:{code}"

    def fallback(self) -> None:
        self.done = "fallback"


def _backend(tmp_path: Path) -> PlaywrightBackend:
    b = PlaywrightBackend(profile_dir=tmp_path, downloads_dir=tmp_path / "dl")
    b._guard = lambda u: "evil.example is on the deny list" if "evil.example" in u else None
    return b


def test_route_aborts_refused_navigations_only(tmp_path: Path) -> None:
    b = _backend(tmp_path)
    r = FakeRoute()
    b._route(r, FakeRequest("https://evil.example/x"))
    assert r.done == "abort:blockedbyclient"
    r = FakeRoute()
    b._route(r, FakeRequest("https://evil.example/pixel.png", nav=False))   # subresources are not domain-gated
    assert r.done == "fallback"
    r = FakeRoute()
    b._route(r, FakeRequest("https://ok.example/"))
    assert r.done == "fallback"
    b._on_request(FakeRequest("https://evil.example/after-redirect", redirected_from=object()))
    events = b.drain_events()
    assert [(e.kind, e.data["via"]) for e in events] == [("blocked", "navigation"), ("blocked", "redirect")]
    assert b.drain_events() == []


class FakeDialog:
    def __init__(self, message: str, kind: str = "confirm") -> None:
        self.message, self.type, self.answer = message, kind, ""

    def accept(self, text: str | None = None) -> None:
        self.answer = f"accept:{text}" if text is not None else "accept"

    def dismiss(self) -> None:
        self.answer = "dismiss"


def test_dialogs_dismissed_unless_armed_and_risky_ones_held(tmp_path: Path) -> None:
    from ff.devices.browser.policy import DIALOG_RISK_PATTERN

    b = _backend(tmp_path)
    d = FakeDialog("Continue?")
    b._on_dialog(d)
    assert d.answer == "dismiss"
    b.arm_dialog(True, None, DIALOG_RISK_PATTERN)
    d = FakeDialog("Delete everything?")
    b._on_dialog(d)
    assert d.answer == "dismiss"
    b.arm_dialog(True, "Gwalior", DIALOG_RISK_PATTERN)
    d = FakeDialog("Your city?", "prompt")
    b._on_dialog(d)
    assert d.answer == "accept:Gwalior"
    d = FakeDialog("Again?")
    b._on_dialog(d)                     # an arm answers one dialog only
    assert d.answer == "dismiss"
    events = [e.data for e in b.drain_events()]
    assert [(e["accepted"], e["needs_approval"]) for e in events] == [(False, False), (False, True), (True, False),
                                                                      (False, False)]


class FakeDownload:
    def __init__(self, url: str, name: str) -> None:
        self.url, self.suggested_filename, self.saved, self.cancelled = url, name, None, False

    def save_as(self, path: Path) -> None:
        Path(path).write_bytes(b"data")
        self.saved = Path(path)

    def cancel(self) -> None:
        self.cancelled = True


def test_downloads_sanitised_and_refused_origins_cancelled(tmp_path: Path) -> None:
    b = _backend(tmp_path)
    d = FakeDownload("https://ok.example/r", "../../.bashrc")
    b._on_download(d)
    assert d.saved == (tmp_path / "dl" / "bashrc").resolve()
    d2 = FakeDownload("https://ok.example/r", "../../.bashrc")
    b._on_download(d2)
    assert d2.saved and d2.saved.name == "bashrc-2"
    bad = FakeDownload("https://evil.example/x.exe", "x.exe")
    b._on_download(bad)
    assert bad.cancelled and bad.saved is None
    kinds = [(e.kind, e.data.get("saved")) for e in b.drain_events()]
    assert kinds == [("download", True), ("download", True), ("blocked", None)]
    off = PlaywrightBackend(profile_dir=tmp_path)
    off._guard = lambda u: None
    dl = FakeDownload("https://ok.example/r", "r.pdf")
    off._on_download(dl)
    assert dl.cancelled and off.drain_events()[0].data["saved"] is False


class FakePage:
    def __init__(self, opener: Any = None) -> None:
        self._opener, self.url, self.routes, self.handlers = opener, "about:blank", [], {}

    def opener(self) -> Any:
        return self._opener

    def route(self, pattern: str, handler: Any) -> None:
        self.routes.append(pattern)

    def on(self, event: str, handler: Any) -> None:
        self.handlers[event] = handler


def test_attached_to_her_chrome_only_agent_tabs_are_taken(tmp_path: Path) -> None:
    b = PlaywrightBackend(cdp_endpoint="http://127.0.0.1:9222")
    mine = FakePage()
    b._attach(mine)
    assert mine.routes == ["**/*"] and set(mine.handlers) == {"request", "dialog", "download", "close"}
    hers = FakePage(opener=None)
    b._on_context_page(hers)
    popup = FakePage(opener=mine)
    b._on_context_page(popup)
    assert b._pages == [mine, popup]
    assert b.drain_events()[0].data["tab"] == "t2"
    b._on_close(popup)
    assert b._pages == [mine] and b._current is mine


def test_tabs_the_agent_opens_are_not_reported_as_popups(tmp_path: Path) -> None:
    b = PlaywrightBackend(profile_dir=tmp_path)

    class Context:
        def new_page(self) -> FakePage:
            page = FakePage()
            b._on_context_page(page)          # Playwright fires the page event before new_page returns
            return page

    b._context = Context()
    page = b._new_page()
    b._attach(page)
    assert b._pages == [page] and b.drain_events() == []


def _chromium_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            return Path(p.chromium.executable_path).exists()
    except Exception:  # noqa: BLE001 - any failure means there is no usable browser here
        return False


@pytest.mark.skipif(not _chromium_available(), reason="no Chromium installed (browser downloads are blocked here)")
def test_real_chromium_end_to_end(tmp_path: Path) -> None:
    from ff.devices.browser.actor import BrowserActor
    from ff.devices.browser.policy import DomainPolicy

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(FIXTURES))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}/"
    actor = BrowserActor(PlaywrightBackend(profile_dir=tmp_path / "profile", downloads_dir=tmp_path / "dl"),
                         domains=DomainPolicy(allow_private=True, deny=("evil.example",), resolver=None),
                         require_fence=False).start()
    try:
        obs = actor.navigate(base + "shadow.html")
        assert '"Shadow button"' in obs["state_text"] and '"Frame button"' in obs["state_text"]
        obs = actor.navigate(base + "dynamic.html")
        ref = next(line for line in obs["state_text"].splitlines() if '"Add item"' in line)
        obs = actor.click(ref.split("[ref=")[1].split("]")[0], "add")
        assert obs["changed"] and '"Added 1"' in obs["state_text"]
        assert actor.screenshot()["screenshot_b64"]
    finally:
        actor.stop()
        server.shutdown()

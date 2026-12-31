"""The 24-hour search cache (memory and SQLite) and the SearXNG adapter against a local fake instance."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import ClassVar
from urllib.parse import parse_qs, urlsplit

import pytest

from ff.tools.spec import ToolError
from ff.tools.web.cache import CachedSearch, cache_key, cached_adapter_from_env
from ff.tools.web.search import DuckDuckGoHTML, adapter_from_env
from ff.tools.web.searxng import SearXNG


class CountingAdapter:
    name = "fake"

    def __init__(self):
        self.calls = []

    def search(self, query, limit=5, site=None):
        self.calls.append((query, limit, site))
        if query == "fail":
            raise ToolError("provider down")
        return [{"title": f"{query} {i}", "url": f"https://example.com/{i}", "snippet": ""} for i in range(limit)]


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


@pytest.mark.parametrize("on_disk", [False, True])
def test_cache_hits_expiry_and_limits(on_disk, tmp_path):
    adapter, clock = CountingAdapter(), Clock()
    cache = CachedSearch(adapter, tmp_path / "search.sqlite" if on_disk else None, clock=clock)
    first = cache.search("GST  registration ", 3)
    assert len(first) == 3 and adapter.calls == [("GST  registration ", 10, None)]
    again = cache.search("gst registration", 5)       # same query after normalising case and spaces
    assert len(again) == 5 and len(adapter.calls) == 1 and cache.stats == {"hits": 1, "misses": 1}
    cache.search("gst registration", 5, site="gst.gov.in")   # another site is another entry
    assert len(adapter.calls) == 2
    clock.t += 24 * 3600 + 1
    cache.search("gst registration", 5)
    assert len(adapter.calls) == 3
    with pytest.raises(ToolError):
        cache.search("fail")
    with pytest.raises(ToolError):
        cache.search("fail")
    assert [c[0] for c in adapter.calls].count("fail") == 2      # failures are never cached
    assert cache.name == "fake"


def test_disk_cache_survives_a_restart(tmp_path):
    adapter = CountingAdapter()
    CachedSearch(adapter, tmp_path / "s.sqlite").search("mudra loan", 2)
    fresh = CachedSearch(adapter, tmp_path / "s.sqlite")
    assert fresh.search("mudra loan", 2)[0]["title"] == "mudra loan 0" and len(adapter.calls) == 1


def test_memory_cache_is_bounded():
    adapter = CountingAdapter()
    cache = CachedSearch(adapter, max_entries=20)
    for i in range(50):
        cache.search(f"query {i}", 1)
    assert len(cache._memory) <= 21


def test_cache_key():
    assert cache_key("ddg", "A  b", None) == cache_key("ddg", "a b", "")
    assert cache_key("ddg", "a b", None) != cache_key("searxng", "a b", None)


def test_cached_adapter_from_env(tmp_path):
    wrapped = cached_adapter_from_env({})
    assert isinstance(wrapped, CachedSearch) and isinstance(wrapped.adapter, DuckDuckGoHTML) and wrapped.path is None
    assert isinstance(cached_adapter_from_env({"FF_WEB_SEARCH_CACHE": "off"}), DuckDuckGoHTML)
    disk = cached_adapter_from_env({"FF_WEB_SEARCH_CACHE": str(tmp_path / "c.sqlite")})
    assert disk.path == tmp_path / "c.sqlite" and (tmp_path / "c.sqlite").exists()
    assert cached_adapter_from_env({"FF_WEB_SEARCH_PROVIDER": "off"}) is None


RESULTS = {"results": [
    {"url": "https://www.mudra.org.in/", "title": "MUDRA", "content": "Micro Units Development"},
    {"url": "https://www.mudra.org.in", "title": "MUDRA again", "content": "dup"},
    {"url": "javascript:alert(1)", "title": "bad", "content": ""},
    {"url": "https://pib.gov.in/x", "title": "PIB", "content": "Press release " * 100},
]}


class _Searx(BaseHTTPRequestHandler):
    seen: ClassVar[list[str]] = []
    mode: ClassVar[str] = "ok"

    def do_GET(self):
        type(self).seen.append(self.path)
        if type(self).mode == "forbidden":
            self.send_response(403)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html" if type(self).mode == "html" else "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(RESULTS).encode())

    def log_message(self, *a):
        pass


@pytest.fixture
def searx():
    _Searx.seen, _Searx.mode = [], "ok"
    httpd = HTTPServer(("127.0.0.1", 0), _Searx)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


def test_searxng_search(searx):
    hits = SearXNG(searx + "/").search("mudra loan", 5, site="mudra.org.in")
    assert [h["title"] for h in hits] == ["MUDRA", "PIB"] and len(hits[1]["snippet"]) == 400
    query = parse_qs(urlsplit(_Searx.seen[0]).query)
    assert query["q"] == ["mudra loan site:mudra.org.in"] and query["format"] == ["json"]
    assert len(SearXNG(searx).search("mudra loan", 1)) == 1


def test_searxng_errors(searx):
    _Searx.mode = "forbidden"
    with pytest.raises(ToolError, match="HTTP 403.*json format"):
        SearXNG(searx).search("anything")
    _Searx.mode = "html"
    with pytest.raises(ToolError, match="did not answer with JSON"):
        SearXNG(searx).search("anything")
    with pytest.raises(ToolError, match="http"):
        SearXNG("ftp://x")
    with pytest.raises(ToolError, match="user name or password"):
        SearXNG("https://u:p@search.local")
    with pytest.raises(ToolError, match="could not be reached"):
        SearXNG("http://127.0.0.1:9").search("anything")


def test_searxng_from_env(searx):
    adapter = adapter_from_env({"FF_WEB_SEARCH_PROVIDER": "searxng", "FF_SEARXNG_URL": searx})
    assert isinstance(adapter, SearXNG) and adapter.name == "searxng"
    with pytest.raises(ToolError, match="needs FF_SEARXNG_URL"):
        adapter_from_env({"FF_WEB_SEARCH_PROVIDER": "searxng"})
    cached = cached_adapter_from_env({"FF_WEB_SEARCH_PROVIDER": "searxng", "FF_SEARXNG_URL": searx})
    cached.search("mudra loan")
    cached.search("mudra loan")
    assert len(_Searx.seen) == 1

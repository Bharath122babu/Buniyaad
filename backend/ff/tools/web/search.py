"""Web search through an adapter. The default is DuckDuckGo's keyless HTML endpoint.

``FF_WEB_SEARCH_PROVIDER`` picks the adapter:
- unset or ``duckduckgo``: ``DuckDuckGoHTML``;
- ``searxng``: a SearXNG instance she hosts, at ``FF_SEARXNG_URL`` (``ff.tools.web.searxng``);
- ``off``: no search (the web.search tool is not offered);
- ``module:factory``: a plug-in, as in v4 (the factory returns an object with ``name`` and
  ``search(query, limit, site=None)``).

v4 reads the same variable and accepts only ``module:factory``; to give v4 this adapter, set it to
``ff.tools.web.search:DuckDuckGoHTML``, which v5 reads the same way.

Results are dicts with ``title``, ``url`` and ``snippet`` (v4's shape). Ads are dropped,
DuckDuckGo's redirect links are unwrapped to the real address, duplicates are removed, and only
http(s) results are kept. A page that is DuckDuckGo's bot check is reported, never worked around.
"""
from __future__ import annotations

import html.parser
import importlib
import os
import re
from typing import Mapping, Protocol
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from ff.tools.spec import ToolError

from .fetch import Fetcher, decode, fetch

ENV_VAR = "FF_WEB_SEARCH_PROVIDER"
SITE_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


class SearchAdapter(Protocol):
    name: str

    def search(self, query: str, limit: int = 5, site: str | None = None) -> list[dict[str, str]]: ...


def unwrap(href: str) -> str | None:
    """The real address behind a DuckDuckGo result link, or None for ads and non-web links."""
    href = (href or "").strip()
    if href.startswith("//"):
        href = "https:" + href
    parts = urlsplit(href)
    host = (parts.hostname or "").lower()
    if host.endswith("duckduckgo.com"):
        if parts.path.startswith("/y.js"):          # an ad
            return None
        if parts.path.startswith("/l/"):
            target = parse_qs(parts.query).get("uddg", [""])[0]
            return unwrap(target) if target else None
        return None
    if parts.scheme not in ("http", "https") or not host:
        return None
    return href


def _dedupe_key(url: str) -> str:
    p = urlsplit(url)
    return urlunsplit((p.scheme.lower(), (p.hostname or "").lower(), p.path.rstrip("/") or "/", p.query, ""))


class _ResultParser(html.parser.HTMLParser):
    """Pulls (title, href, snippet, is_ad) out of html.duckduckgo.com's result markup."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict[str, object]] = []
        self._div_ads: list[bool] = []
        self._capture: str | None = None       # "title" or "snippet"
        self._capture_tag = ""
        self._depth = 0
        self._buf: list[str] = []

    def _in_ad(self) -> bool:
        return any(self._div_ads)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: (v or "") for k, v in attrs}
        classes = a.get("class", "").split()
        if tag == "div":
            self._div_ads.append("result--ad" in classes or "result--ad--small" in classes)
        if self._capture:
            if tag == self._capture_tag:
                self._depth += 1
            return
        if tag == "a" and "result__a" in classes:
            self.results.append({"title": "", "href": a.get("href", ""), "snippet": "", "ad": self._in_ad()})
            self._start("title", tag)
        elif "result__snippet" in classes and self.results:
            self._start("snippet", tag)

    def _start(self, what: str, tag: str) -> None:
        self._capture, self._capture_tag, self._depth, self._buf = what, tag, 1, []

    def handle_endtag(self, tag: str) -> None:
        if self._capture and tag == self._capture_tag:
            self._depth -= 1
            if self._depth == 0:
                text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
                self.results[-1][self._capture] = text
                self._capture = None
        if tag == "div" and self._div_ads:
            self._div_ads.pop()

    def handle_data(self, data: str) -> None:
        if self._capture:
            self._buf.append(data)


def parse_results(page: str, limit: int = 10) -> list[dict[str, str]]:
    p = _ResultParser()
    p.feed(page)
    p.close()
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for r in p.results:
        if r["ad"]:
            continue
        url = unwrap(str(r["href"]))
        if not url or not r["title"]:
            continue
        key = _dedupe_key(url)
        if key in seen:
            continue
        seen.add(key)
        out.append({"title": str(r["title"])[:200], "url": url, "snippet": str(r["snippet"])[:400]})
        if len(out) >= limit:
            break
    return out


def is_bot_check(page: str) -> bool:
    return bool(re.search(r"anomaly-modal|challenge-form|anomaly_detected|botnet", page, re.I))


class DuckDuckGoHTML:
    """Keyless search through https://html.duckduckgo.com/html/ (GET, parsed with html.parser)."""

    name = "duckduckgo"
    endpoint = "https://html.duckduckgo.com/html/"

    def __init__(self, fetcher: Fetcher = fetch):
        self._fetch = fetcher

    def search(self, query: str, limit: int = 5, site: str | None = None) -> list[dict[str, str]]:
        query = re.sub(r"\s+", " ", query or "").strip()
        if len(query) < 2:
            raise ToolError("the search query is too short")
        if site:
            site = site.lower().strip()
            if not SITE_RE.match(site):
                raise ToolError("site must be a domain like mudra.org.in")
            query = f"{query} site:{site}"
        ctype, body = self._fetch(f"{self.endpoint}?{urlencode({'q': query, 'kl': 'wt-wt'})}")
        page = decode(body, ctype)
        results = parse_results(page, max(1, min(limit, 10)))
        if not results and is_bot_check(page):
            raise ToolError("DuckDuckGo answered with a bot check instead of results; search is unavailable "
                            "for now (try later, or set FF_WEB_SEARCH_PROVIDER to another adapter)")
        return results


def adapter_from_env(env: Mapping[str, str] | None = None) -> SearchAdapter | None:
    """The adapter FF_WEB_SEARCH_PROVIDER names; None when search is off."""
    spec = (os.environ if env is None else env).get(ENV_VAR, "").strip()
    if spec in ("", "duckduckgo"):
        return DuckDuckGoHTML()
    if spec == "off":
        return None
    if spec == "searxng":
        from .searxng import SearXNG
        url = (os.environ if env is None else env).get("FF_SEARXNG_URL", "").strip()
        if not url:
            raise ToolError(f"{ENV_VAR}=searxng needs FF_SEARXNG_URL (the address of her SearXNG instance)")
        return SearXNG(url)
    module_name, _, attr = spec.partition(":")
    if not module_name or not attr:
        raise ToolError(f"{ENV_VAR} must be duckduckgo, off or module:factory (or searxng with FF_SEARXNG_URL)")
    return getattr(importlib.import_module(module_name), attr)()

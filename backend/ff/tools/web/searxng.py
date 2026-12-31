"""Web search through a SearXNG instance the founder hosts (free, keyless, no tracking).

``FF_WEB_SEARCH_PROVIDER=searxng`` and ``FF_SEARXNG_URL`` (e.g. ``http://127.0.0.1:8888``) select it. The
instance must have the JSON output format turned on (``search.formats: [html, json]`` in its settings.yml).

Because she configured the address herself, it may be on this computer or her network, which the general
``web.fetch`` rules refuse; in exchange the request goes only to that one address: http or https, no
credentials in the URL, redirects only within the same host, at most 1 MB, JSON only, no proxy for a
loopback address. Results have v4's shape (title, url, snippet), http(s) only, duplicates removed.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode, urlsplit

from ff.tools.spec import ToolError

from .search import SITE_RE, _dedupe_key

MAX_BYTES = 1_000_000
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}

#: get(url) -> (content type, body)
Getter = Callable[[str], tuple[str, bytes]]


class _SameHost(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if (urlsplit(newurl).hostname or "").lower() != (urlsplit(req.full_url).hostname or "").lower():
            raise ToolError("the SearXNG instance redirected to another host; check FF_SEARXNG_URL")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def configured_get(url: str, timeout_s: float = 15.0) -> tuple[str, bytes]:
    host = (urlsplit(url).hostname or "").lower()
    handlers: list[Any] = [_SameHost()]
    if host in _LOOPBACK:
        handlers.append(urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "FoundersFactory/1.01"})
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            ctype = resp.headers.get("Content-Type", "").lower()
            body = resp.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        hint = " (is the json format enabled in its settings.yml?)" if e.code == 403 else ""
        raise ToolError(f"the SearXNG instance answered HTTP {e.code}{hint}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ToolError(f"the SearXNG instance could not be reached: {type(getattr(e, 'reason', e)).__name__}") from None
    if len(body) > MAX_BYTES:
        raise ToolError("the SearXNG answer is larger than 1 MB")
    return ctype, body


class SearXNG:
    name = "searxng"

    def __init__(self, base_url: str, getter: Getter = configured_get, *, language: str = "all"):
        parts = urlsplit(base_url.strip())
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ToolError("FF_SEARXNG_URL must be an http(s) address like http://127.0.0.1:8888")
        if parts.username or parts.password:
            raise ToolError("FF_SEARXNG_URL must not contain a user name or password")
        self.base = base_url.strip().rstrip("/")
        self._get = getter
        self.language = language

    def search(self, query: str, limit: int = 5, site: str | None = None) -> list[dict[str, str]]:
        query = re.sub(r"\s+", " ", query or "").strip()
        if len(query) < 2:
            raise ToolError("the search query is too short")
        if site:
            site = site.lower().strip()
            if not SITE_RE.match(site):
                raise ToolError("site must be a domain like mudra.org.in")
            query = f"{query} site:{site}"
        ctype, body = self._get(f"{self.base}/search?{urlencode({'q': query, 'format': 'json', 'language': self.language, 'safesearch': 1})}")
        if "json" not in ctype:
            raise ToolError("the SearXNG instance did not answer with JSON (enable the json format in its "
                            "settings.yml)")
        try:
            data = json.loads(body.decode("utf-8", "replace"))
        except ValueError:
            raise ToolError("the SearXNG answer is not valid JSON") from None
        out: list[dict[str, str]] = []
        seen: set[str] = set()
        for item in data.get("results") or []:
            url = str(item.get("url") or "")
            if urlsplit(url).scheme not in ("http", "https") or not item.get("title"):
                continue
            key = _dedupe_key(url)
            if key in seen:
                continue
            seen.add(key)
            out.append({"title": str(item["title"])[:200], "url": url, "snippet": str(item.get("content") or "")[:400]})
            if len(out) >= max(1, min(limit, 10)):
                break
        return out

"""Tool specs for browser.* and web.*: names, tiers, schemas, resources, handlers."""
from __future__ import annotations

from typing import Any

import jsonschema
import pytest

from ff.devices.browser import tools as browser_tools
from ff.devices.browser.actor import BrowserActor
from ff.tools.spec import NeedsApproval, ToolContext, ToolError, ToolSpec
from ff.tools.web import tools as web_tools

from .helpers import needs_node, ref_of, url

EXPECTED_TIERS = {
    "browser.navigate": "T1", "browser.back": "T1", "browser.snapshot": "T0", "browser.click": "T1",
    "browser.type": "T1", "browser.select": "T1", "browser.press": "T1", "browser.scroll": "T0",
    "browser.wait": "T0", "browser.tabs": "T1", "browser.screenshot": "T0", "browser.find": "T0",
    "browser.extract": "T0", "browser.upload": "T2", "browser.dialog": "T1",
}


def _closed(schema: dict[str, Any]) -> None:
    assert schema["type"] == "object" and schema["additionalProperties"] is False
    assert set(schema["required"]) <= set(schema["properties"])
    jsonschema.Draft202012Validator.check_schema(schema)


def _browser_specs() -> list[ToolSpec]:
    # Specs are pure data plus closures over the actor; building them needs no running browser.
    return browser_tools.specs(BrowserActor(backend=None, profile="work"))  # type: ignore[arg-type]


def test_browser_specs_names_tiers_schemas_resources() -> None:
    specs = _browser_specs()
    assert {s.name: s.tier for s in specs} == EXPECTED_TIERS
    for s in specs:
        _closed(s.input_schema)
        assert s.group == "browser" and s.resource_ids({}) == ("browser:work",)
        assert s.description
    by = {s.name: s for s in specs}
    assert by["browser.snapshot"].hints.read_only and not by["browser.click"].hints.read_only
    v = jsonschema.Draft202012Validator(by["browser.click"].input_schema)
    assert v.is_valid({"ref": "e12", "element": "Submit button"})
    assert not v.is_valid({"ref": "12", "element": "x"})
    assert not v.is_valid({"ref": "e12"})
    assert not v.is_valid({"ref": "e12", "element": "x", "force": True})
    assert not jsonschema.Draft202012Validator(by["browser.wait"].input_schema).is_valid({"seconds": 11})
    assert not jsonschema.Draft202012Validator(by["browser.tabs"].input_schema).is_valid({"action": "kill"})


def test_web_specs() -> None:
    class Stub:
        name = "stub"

        def __init__(self) -> None:
            self.calls: list[tuple[str, int, str | None]] = []

        def search(self, query: str, limit: int = 5, site: str | None = None) -> list[dict[str, str]]:
            self.calls.append((query, limit, site))
            return [{"title": "MUDRA", "url": "https://www.mudra.org.in/", "snippet": "Shishu loans"}]

    stub = Stub()
    specs = web_tools.specs(stub, fetcher=lambda u: ("text/html", b"<p>Shishu loans up to Rs 50,000</p>"))
    assert {s.name: s.tier for s in specs} == {"web.search": "T2", "web.fetch": "T2"}
    for s in specs:
        _closed(s.input_schema)
    search, fetch = specs
    ctx = ToolContext("r", "t", "Researcher")
    with pytest.raises(NeedsApproval) as asked:
        search.handler(ctx, {"query": "mudra shishu loan", "site": "mudra.org.in"})
    assert asked.value.detail == "Search (stub): mudra shishu loan (only mudra.org.in)"
    assert stub.calls == []
    ok = ToolContext("r", "t", "Researcher", approved=True)
    out = search.handler(ok, {"query": "mudra shishu loan", "limit": 3})
    assert out["results"][0]["url"] == "https://www.mudra.org.in/" and stub.calls == [("mudra shishu loan", 3, None)]
    with pytest.raises(ToolError, match="https URLs only"):
        fetch.handler(ok, {"url": "http://example.org/", "extract": "anything"})
    with pytest.raises(ToolError, match="private"):
        fetch.handler(ok, {"url": "https://127.0.0.1/", "extract": "anything"})


def test_web_search_off_drops_the_tool() -> None:
    assert [s.name for s in web_tools.specs(env={"FF_WEB_SEARCH_PROVIDER": "off"})] == ["web.fetch"]
    assert [s.name for s in web_tools.specs(env={})] == ["web.search", "web.fetch"]


@needs_node
def test_browser_handlers_pass_fence_and_approval(make_actor: Any) -> None:
    actor = make_actor(require_fence=True)
    by = {s.name: s for s in browser_tools.specs(actor)}
    events: list[tuple[str, dict[str, Any]]] = []
    ctx = ToolContext("r", "t", "Browser", fences={actor.resource: 7}, emit=lambda k, d: events.append((k, d)))
    obs = by["browser.navigate"].handler(ctx, {"url": url("form.html")})
    assert events[-1][0] == "browser.state" and events[-1][1]["url"] == url("form.html")
    assert actor.fence == 7
    ref = ref_of(obs, "Register")
    with pytest.raises(NeedsApproval):
        by["browser.click"].handler(ctx, {"ref": ref, "element": "Register"})
    out = by["browser.find"].handler(ctx, {"text": "Register your business"})
    assert out["total"] == 1
    no_lease = ToolContext("r", "t", "Browser")
    with pytest.raises(ToolError, match="must be leased"):
        by["browser.snapshot"].handler(no_lease, {})
    stale = ToolContext("r", "t", "Browser", fences={actor.resource: 2})
    with pytest.raises(ToolError, match="stale lease"):
        by["browser.snapshot"].handler(stale, {})

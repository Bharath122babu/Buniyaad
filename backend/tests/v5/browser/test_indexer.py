"""The real indexer.js, run in node + jsdom on fixture pages."""
from __future__ import annotations

from typing import Any

import pytest

from ff.devices.browser.backend import Target

from .helpers import element, needs_node, url

pytestmark = needs_node


def _open(backend_factory: Any, page: str, **kw: Any) -> Any:
    b = backend_factory(**kw)
    b.start(lambda u: None)
    b.navigate(url(page))
    return b


def _names(state: dict[str, Any]) -> list[str]:
    return [e["name"] for e in state["elements"]]


def test_accessible_names_from_every_source(backend_factory: Any) -> None:
    b = _open(backend_factory, "form.html")
    s = b.run_indexer("index", {"all": True})
    assert element(s, "Email address")["role"] == "textbox"              # label[for]
    assert element(s, "Email address")["type"] == "email"
    assert element(s, "Email address")["required"] is True
    assert element(s, "Business name")["value"] == "Sunita Tiffins"      # wrapping label
    assert element(s, "Mobile number")["type"] == "tel"                  # aria-label
    assert "Area PIN code" in _names(s)                                  # aria-labelledby
    assert "District" in _names(s)                                       # placeholder
    assert "GST number if any" in _names(s)                              # title
    assert element(s, "Password").get("password") is True                # value never read
    assert "value" not in element(s, "Password")
    sel = element(s, "")  # the select has no label
    assert sel["role"] == "combobox" and sel["value"] == "Uttar Pradesh"
    assert sel["options"] == ["Madhya Pradesh", "Uttar Pradesh"]
    assert element(s, "I agree to the terms")["role"] == "checkbox"
    assert element(s, "I agree to the terms")["checked"] is False
    assert element(s, "About the business")["tag"] == "textarea"
    assert element(s, "Go to page two")["role"] == "link"                # img alt inside a link
    assert element(s, "Submit")["tag"] == "input"                        # empty submit gets the default name


def test_hidden_controls_are_skipped_and_disabled_ones_flagged(backend_factory: Any) -> None:
    s = _open(backend_factory, "form.html").run_indexer("index", {"all": True})
    names = _names(s)
    for hidden in ("Hidden button", "Aria hidden button", "Inside display none", "Invisible button"):
        assert hidden not in names
    assert element(s, "Disabled button")["disabled"] is True
    assert "token" not in " ".join(names)


def test_interactive_detection_by_handler_tabindex_role_and_cursor(backend_factory: Any) -> None:
    s = _open(backend_factory, "form.html").run_indexer("index", {"all": True})
    assert element(s, "Onclick div")["tag"] == "div"
    assert element(s, "Focusable div")["tag"] == "div"
    assert element(s, "Role button")["role"] == "button"
    card = element(s, "Tiffin plan card")
    assert card["tag"] == "div" and card["role"] == "generic"
    # the span inside the pointer card inherits cursor:pointer but is not a second element
    assert sum(1 for e in s["elements"] if e["name"] == "Tiffin plan card") == 1
    assert s["stats"]["links"] == 1


def test_shadow_dom_iframe_and_contenteditable(backend_factory: Any) -> None:
    b = _open(backend_factory, "shadow.html")
    s = b.run_indexer("index", {})
    assert element(s, "Shadow button")["role"] == "button"
    frame_btn = element(s, "Frame button")
    assert frame_btn["frame"] == ["f1"]
    assert element(s, "Frame link")["frame"] == ["f1"]
    assert element(s, "Notes")["role"] == "textbox"
    assert s["stats"]["iframes"] == 1 and s["stats"]["shadow_roots"] == 1
    # a ref inside the shadow root and the iframe can be described and clicked
    desc = b.run_indexer("describe", {"ref": element(s, "Shadow button")["ref"]})
    assert desc["found"] and desc["tag"] == "button"
    assert b.run_indexer("describe", {"ref": frame_btn["ref"]})["found"]
    b.click(Target(frame_btn["ref"], ("f1",)))


def test_long_page_reports_pages_below_and_offscreen_elements(backend_factory: Any) -> None:
    b = _open(backend_factory, "long.html")
    s = b.run_indexer("index", {})
    assert s["scroll"]["pages_above"] == 0
    assert s["scroll"]["pages_below"] == 3.0          # (3060 - 768) / 768 of fixed layout
    assert "Top button" in _names(s) and "Bottom button" not in _names(s)
    assert s["offscreen"]["below"] == 1
    b.scroll("down", 10, None)
    s = b.run_indexer("index", {})
    assert s["scroll"]["pages_above"] == 3.0 and s["scroll"]["pages_below"] == 0
    assert "Bottom button" in _names(s) and "Top button" not in _names(s)
    assert s["offscreen"]["above"] == 1
    assert len(b.run_indexer("index", {"all": True})["elements"]) == 2


def test_refs_stable_across_reindex_and_new_elements_marked(backend_factory: Any) -> None:
    b = _open(backend_factory, "dynamic.html")
    first = b.run_indexer("index", {})
    assert not any(e["new"] for e in first["elements"])          # nothing is new on the first state
    again = b.run_indexer("index", {})
    assert [(e["ref"], e["name"]) for e in again["elements"]] == [(e["ref"], e["name"]) for e in first["elements"]]
    assert again["fingerprint"] == first["fingerprint"]
    add = element(again, "Add item")
    b.click(Target(add["ref"]))
    after = b.run_indexer("index", {})
    added = element(after, "Added 1")
    assert added["new"] is True
    assert element(after, "Add item")["ref"] == add["ref"] and element(after, "Add item")["new"] is False
    assert after["fingerprint"] != again["fingerprint"]
    # the next state no longer marks it new
    assert element(b.run_indexer("index", {}), "Added 1")["new"] is False


def test_renamed_element_gets_a_new_ref_and_hidden_one_loses_its_ref(backend_factory: Any) -> None:
    b = _open(backend_factory, "dynamic.html")
    s = b.run_indexer("index", {})
    toggle, victim = element(s, "Show more"), element(s, "Victim")
    b.click(Target(toggle["ref"]))
    s2 = b.run_indexer("index", {})
    renamed = element(s2, "Show less")
    assert renamed["ref"] != toggle["ref"] and renamed["new"] is True
    assert not b.run_indexer("describe", {"ref": toggle["ref"]})["found"]   # the old ref names nothing
    b.click(Target(element(s2, "Hide victim")["ref"]))
    s3 = b.run_indexer("index", {})
    assert "Victim" not in _names(s3)
    assert not b.run_indexer("describe", {"ref": victim["ref"]})["found"]


def test_describe_reports_form_facts(backend_factory: Any) -> None:
    b = _open(backend_factory, "form.html")
    s = b.run_indexer("index", {"all": True})
    reg = b.run_indexer("describe", {"ref": element(s, "Register")["ref"]})
    assert reg["is_submit"] and reg["in_form"] and reg["form_method"] == "post" and reg["form_has_password"]
    check = b.run_indexer("describe", {"ref": element(s, "Check name")["ref"]})
    assert check["in_form"] and not check["is_submit"]
    search = b.run_indexer("describe", {"ref": element(s, "Search")["ref"]})
    assert search["is_submit"] and search["form_is_search"] and search["form_method"] == "get"
    pw = b.run_indexer("describe", {"ref": element(s, "Password")["ref"]})
    assert pw["is_password"] and pw["editable"]
    assert b.run_indexer("describe", {"ref": "e9999"}) == {"found": False}
    assert b.run_indexer("describe", {"ref": "e1\"]"}) == {"found": False}     # not a ref: no selector injection


def test_find_and_text(backend_factory: Any) -> None:
    b = _open(backend_factory, "long.html")
    b.run_indexer("index", {})
    found = b.run_indexer("find", {"text": "subsidy amount"})
    assert found["total"] == 1
    m = found["matches"][0]
    assert "Rs 50,000" in m["snippet"] and m["in_viewport"] is False and m["page"] > 3
    b2 = _open(backend_factory, "page2.html")
    text = b2.run_indexer("text", {"max_chars": 5000})
    assert "## Second page" in text["text"]
    assert "Back to links <https://fixtures.test/links.html>" in text["text"]
    assert text["truncated"] is False
    short = b2.run_indexer("text", {"max_chars": 100})
    assert len(short["text"]) <= 100


@pytest.mark.parametrize("cap", [3, 5])
def test_element_cap(backend_factory: Any, cap: int) -> None:
    s = _open(backend_factory, "form.html").run_indexer("index", {"all": True, "max_elements": cap})
    assert len(s["elements"]) == cap
    assert s["truncated_elements"] == s["stats"]["interactive"] - cap

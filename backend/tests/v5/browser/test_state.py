"""Page-state text: a pure function of the indexer's JSON."""
from __future__ import annotations

from typing import Any

from ff.devices.browser.backend import TabInfo
from ff.devices.browser.state import TRUNCATED, element_line, format_state, format_tabs, tab_line


def page(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "url": "https://shop.example/cart", "title": "Your cart",
        "scroll": {"pages_above": 0, "pages_below": 1.46},
        "stats": {"links": 12, "interactive": 3, "iframes": 1, "cross_origin_iframes": 0, "empty": False},
        "elements": [
            {"ref": "e3", "role": "textbox", "name": "Email", "tag": "input", "type": "email", "value": "a@b.in",
             "required": True, "new": False},
            {"ref": "e9", "role": "button", "name": "Apply coupon", "tag": "button", "new": True},
            {"ref": "e14", "role": "checkbox", "name": "Gift wrap", "tag": "input", "checked": True, "frame": ["f1"],
             "new": False},
        ],
        "offscreen": {"above": 0, "below": 18},
    }
    base.update(kw)
    return base


TABS = [TabInfo("t1", "Shop", "https://shop.example/cart", True), TabInfo("t2", "", "https://docs.example/")]


def test_full_state_text() -> None:
    text = format_state(page(), TABS)
    assert text.splitlines() == [
        "Tabs:",
        "[t1] Shop – https://shop.example/cart (current)",
        "[t2] (untitled) – https://docs.example/",
        "Page: https://shop.example/cart",
        "Title: Your cart",
        "Scroll: 0.0 pages above, 1.5 pages below",
        "Stats: 12 links, 3 interactive, 1 iframe",
        "Interactive elements in the viewport (* = new since the last state):",
        '[ref=e3] textbox "Email" {type=email, value="a@b.in", required}',
        '*[ref=e9] button "Apply coupon"',
        '(iframe f1) [ref=e14] checkbox "Gift wrap" {checked}',
        "… 18 more below the viewport: scroll, or snapshot with all=true",
    ]


def test_element_line_flags() -> None:
    assert element_line({"ref": "e1", "role": "generic", "tag": "div", "name": "Card"}) == '[ref=e1] div "Card"'
    assert element_line({"ref": "e2", "role": "button", "name": "", "disabled": True}) == "[ref=e2] button {disabled}"
    sel = {"ref": "e3", "role": "combobox", "name": "State", "value": "UP", "options": ["MP", "UP"], "more_options": 30}
    assert element_line(sel) == '[ref=e3] combobox "State" {value="UP", options: "MP" | "UP" | +30 more}'
    assert element_line({"ref": "e4", "role": "button", "name": "Menu", "expanded": False}) == \
        '[ref=e4] button "Menu" {collapsed}'
    assert element_line({"ref": "e5", "role": "link", "name": "Docs", "href": "/docs"}) == \
        '[ref=e5] link "Docs" {href=/docs}'
    assert element_line({"ref": "e6", "role": "textbox", "name": "Say \"hi\""}) == r'[ref=e6] textbox "Say \"hi\""'


def test_empty_page_and_cross_origin_note() -> None:
    p = page(elements=[], offscreen={}, stats={"links": 1, "interactive": 0, "iframes": 2, "cross_origin_iframes": 2,
                                                 "empty": True})
    text = format_state(p, [], notes=["A download finished."])
    assert "Stats: 1 link, 0 interactive, 2 iframes (2 cross-origin, not indexed); page appears empty" in text
    assert "No interactive elements in the viewport." in text
    assert "Note: A download finished." in text
    assert "Tabs:" not in text


def test_all_elements_mode_hides_offscreen_hints() -> None:
    text = format_state(page(), TABS, all_elements=True)
    assert "Interactive elements on the page" in text and "more below" not in text


def test_char_cap_cuts_at_a_line_and_says_so() -> None:
    many = [{"ref": f"e{i}", "role": "button", "name": f"Button number {i}", "new": False} for i in range(500)]
    text = format_state(page(elements=many), TABS, max_chars=1000)
    assert len(text) <= 1000
    assert text.endswith(TRUNCATED)
    assert all(line.startswith(("[", "Tabs", "Page", "Title", "Scroll", "Stats", "Interactive", TRUNCATED))
               for line in text.splitlines())


def test_tab_lines() -> None:
    assert tab_line(TABS[0]) == "[t1] Shop – https://shop.example/cart (current)"
    assert format_tabs(TABS).count("\n") == 1

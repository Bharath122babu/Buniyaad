"""The page state the browser agent reads: the indexer's JSON turned into compact text.

Format (after browser-use 0.11 and Playwright MCP refs)::

    Tabs:
    [t1] Shop – https://shop.example/cart (current)
    [t2] Docs – https://docs.example/
    Page: https://shop.example/cart
    Title: Your cart
    Scroll: 0.0 pages above, 1.5 pages below
    Stats: 12 links, 30 interactive, 1 iframe
    Interactive elements in the viewport (* = new since the last state):
    [ref=e3] textbox "Email" {type=email, value="a@b.in", required}
    *[ref=e9] button "Apply coupon"
    (iframe f1) [ref=e14] checkbox "Gift wrap" {checked}
    … 18 more below the viewport: scroll, or snapshot with all=true
    …truncated, use find or scroll

Everything on the page is untrusted text; the agent layer marks it so in the prompt.
"""
from __future__ import annotations

import json
from typing import Any, Iterable, Mapping

from .backend import TabInfo

TRUNCATED = "…truncated, use find or scroll"


def _q(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def tab_line(tab: TabInfo) -> str:
    title = tab.title or "(untitled)"
    return f"[{tab.id}] {title} – {tab.url}" + (" (current)" if tab.current else "")


def format_tabs(tabs: Iterable[TabInfo]) -> str:
    return "\n".join(tab_line(t) for t in tabs)


def element_line(e: Mapping[str, Any]) -> str:
    role = e.get("role") or "generic"
    shown = e.get("tag", "element") if role == "generic" else role
    line = f"[ref={e['ref']}] {shown}"
    if e.get("name"):
        line += f" {_q(e['name'])}"
    attrs: list[str] = []
    if e.get("type"):
        attrs.append(f"type={e['type']}")
    if "value" in e and e["value"] not in (None, ""):
        attrs.append(f"value={_q(str(e['value']))}")
    if e.get("password"):
        attrs.append("password")
    if e.get("placeholder"):
        attrs.append(f"placeholder={_q(e['placeholder'])}")
    if e.get("options"):
        opts = " | ".join(_q(o) for o in e["options"])
        if e.get("more_options"):
            opts += f" | +{e['more_options']} more"
        attrs.append(f"options: {opts}")
    if e.get("checked") is True:
        attrs.append("checked")
    elif e.get("checked") == "mixed":
        attrs.append("mixed")
    for flag in ("disabled", "required", "readonly", "selected"):
        if e.get(flag):
            attrs.append(flag)
    if "expanded" in e:
        attrs.append("expanded" if e["expanded"] else "collapsed")
    if "pressed" in e:
        attrs.append("pressed" if e["pressed"] else "not pressed")
    if e.get("href"):
        attrs.append(f"href={e['href']}")
    if attrs:
        line += " {" + ", ".join(attrs) + "}"
    if e.get("frame"):
        line = f"(iframe {'/'.join(e['frame'])}) " + line
    return ("*" if e.get("new") else "") + line


def format_state(page: Mapping[str, Any], tabs: Iterable[TabInfo] = (), notes: Iterable[str] = (),
                 max_chars: int = 12000, all_elements: bool = False) -> str:
    """The text page state for the model, at most ``max_chars`` long."""
    lines: list[str] = []
    tab_list = list(tabs)
    if tab_list:
        lines.append("Tabs:")
        lines.extend(tab_line(t) for t in tab_list)
    lines.append(f"Page: {page.get('url', '')}")
    lines.append(f"Title: {page.get('title') or '(untitled)'}")
    scroll = page.get("scroll") or {}
    lines.append(f"Scroll: {float(scroll.get('pages_above', 0)):.1f} pages above, "
                 f"{float(scroll.get('pages_below', 0)):.1f} pages below")
    stats = page.get("stats") or {}
    links, iframes = int(stats.get("links", 0)), int(stats.get("iframes", 0))
    stat = (f"Stats: {links} link{'s' if links != 1 else ''}, {stats.get('interactive', 0)} interactive, "
            f"{iframes} iframe{'s' if iframes != 1 else ''}")
    if stats.get("cross_origin_iframes"):
        stat += f" ({stats['cross_origin_iframes']} cross-origin, not indexed)"
    if stats.get("empty"):
        stat += "; page appears empty"
    lines.append(stat)
    for note in notes:
        lines.append(f"Note: {note}")
    elements = page.get("elements") or []
    where = "on the page" if all_elements else "in the viewport"
    if elements:
        lines.append(f"Interactive elements {where} (* = new since the last state):")
        lines.extend(element_line(e) for e in elements)
    else:
        lines.append(f"No interactive elements {where}.")
    off = page.get("offscreen") or {}
    if not all_elements:
        if off.get("above"):
            lines.append(f"… {off['above']} more above the viewport: scroll up, or snapshot with all=true")
        if off.get("below"):
            lines.append(f"… {off['below']} more below the viewport: scroll, or snapshot with all=true")
    if page.get("truncated_elements"):
        lines.append(f"… {page['truncated_elements']} more elements not indexed (element cap reached)")
    return cap(lines, max_chars)


def cap(lines: list[str], max_chars: int) -> str:
    """Join ``lines``; when longer than ``max_chars``, cut at a line boundary and say so."""
    text = "\n".join(lines)
    if len(text) <= max_chars:
        return text
    budget = max(0, max_chars - len(TRUNCATED) - 1)
    out: list[str] = []
    size = 0
    for line in lines:
        if size + len(line) + 1 > budget:
            break
        out.append(line)
        size += len(line) + 1
    out.append(TRUNCATED)
    return "\n".join(out)

"""Deterministic checks: step success criteria, and filling the founder's answer.

Invariants:
- Code checks run before any model judges anything; the Verifier only sees
  criteria that are plain sentences.
- `numbers_from_tools` runs on every work step, chosen by the plan or not:
  each number in the step's output must appear, with its sign, in a tool
  result of the step's current attempt or in her own words (the goal text
  and her answers). The Planner's instruction and inputs are not sources.
  A minus is a sign only where it starts a token ("5-7 thali" is 5 and 7;
  U+2212 counts as a minus); "lakh"/"crore" (also लाख/करोड़) multiply; a
  date (ISO or d/m/y) is a date, never three numbers, and must be a date
  of the sources, today or the goal's own date. A tool field ending in
  `_paise` or `_bp` may also be written in rupees or percent (value / 100).
- `no_identity_numbers` strips only the share or app link itself (a wa.me
  number, a mailto address, a /v1/ path) and checks everything else,
  including a mailto or wa.me message body.
- Every number in the founder's answer is filled in by code from a verified
  step result, and every filled value's numbers must again appear in a tool
  result of the goal or in her own words; a template with a bare digit, an
  unknown placeholder or an unresolvable reference never becomes an answer.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any
from urllib.parse import unquote

from .. import render
from ..checker import BANNED
from ..state.invariants import find_pii

CODE_CHECK = re.compile(r"^(tool|field|approval):([A-Za-z0-9_.\-]+)$|^(numbers_from_tools|no_promises|no_identity_numbers)$")
# A minus is a sign only at the start of a token: not after a letter, digit or "." ("5-7", "v-2", "1.-").
_UNITS = r"lakhs?|lacs?|crores?|cr|\u0932\u093e\u0916|\u0915\u0930\u094b(?:\u095c|\u0921\u093c|\u0921)"   # also लाख, करोड़
NUMBER = re.compile(r"(?:(?<![\w.])-)?\d+(?:\.\d+)?(?:\s*(" + _UNITS + r")(?!\w))?", re.I)
MULTIPLIER = {"lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5, "\u0932\u093e\u0916": 1e5}   # anything else that matched: crore
ISO_DATE = re.compile(r"(?<![\w.])(\d{4})-(\d{2})-(\d{2})(?![\w])")
DMY_DATE = re.compile(r"(?<![\w.])(\d{1,2})([/.-])(\d{1,2})\2(\d{4})(?![\w])")
BACKTICK = re.compile(r"`([A-Za-z0-9_.\-]+)`")
LINK = re.compile(r"^(https://wa\.me/|mailto:|/v1/)")
LINK_PARTS = re.compile(r"https://wa\.me/\d+|mailto:[^?\s]*|/v1/\S+")   # what a share or app link may hold
SCALED = ("_paise", "_bp")   # tool fields that may also be written divided by 100 (rupees, percent)
SYSTEM_ID = re.compile(r"\b[a-z]{1,3}_[0-9a-f]{8,32}\b")   # our own ids: random hex can look like an Aadhaar number


def is_code_check(criterion: str) -> bool:
    return bool(CODE_CHECK.match(criterion.strip()))


def split_criteria(success: list[str]) -> tuple[list[str], list[str]]:
    code = [c.strip() for c in success if is_code_check(c)]
    return code, [c for c in success if not is_code_check(c)]


def work_checks(success: list[str]) -> list[str]:
    """The code checks of a work step: the plan's, plus numbers_from_tools always."""
    code, _ = split_criteria(success)
    return code if "numbers_from_tools" in code else [*code, "numbers_from_tools"]


def resolve(obj: Any, path: str) -> Any:
    """Value at a dotted path (list indexes allowed); None when absent."""
    cur = obj
    for token in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(token)
        elif isinstance(cur, list) and token.isdigit() and int(token) < len(cur):
            cur = cur[int(token)]
        else:
            return None
    return cur


def _iso(y: str, m: str, d: str) -> str | None:
    try:
        return date(int(y), int(m), int(d)).isoformat()
    except ValueError:
        return None


def _split_dates(text: str) -> tuple[str, set[str]]:
    """(text with every real date blanked out, the dates as ISO strings). 28/12/2026 is day/month/year."""
    found: set[str] = set()

    def take(iso: str | None, m: re.Match[str]) -> str:
        if iso is None:
            return m.group(0)
        found.add(iso)
        return " "
    text = ISO_DATE.sub(lambda m: take(_iso(m[1], m[2], m[3]), m), text)
    text = DMY_DATE.sub(lambda m: take(_iso(m[4], m[3], m[1]), m), text)
    return text, found


def _text_numbers(text: str) -> set[float]:
    text = re.sub(r"(?<=\d),(?=\d)", "", text.replace("\u2212", "-"))
    out: set[float] = set()
    for m in NUMBER.finditer(_split_dates(text)[0]):
        value, unit = m.group(0), m.group(1)
        if unit:
            value = value[:m.start(1) - m.start(0)].strip()
            out.add(round(float(value) * MULTIPLIER.get(unit.lower(), 1e7), 6))
        else:
            out.add(float(value))
    return out


def numbers(obj: Any) -> set[float]:
    """Every number in a JSON value, sign kept: numeric values and numbers written in strings (commas between
    digits ignored, lakh and crore applied, dates left out), so "-3000" written in a summary matches a -3000
    from a tool and "3000" does not."""
    out: set[float] = set()
    if isinstance(obj, bool) or obj is None:
        return out
    if isinstance(obj, (int, float)):
        out.add(float(obj))
    elif isinstance(obj, str):
        out |= _text_numbers(obj)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            out |= numbers(k) | numbers(v)
    elif isinstance(obj, list):
        for v in obj:
            out |= numbers(v)
    return out


def source_numbers(obj: Any) -> set[float]:
    """The numbers a source allows: numbers(obj), plus value / 100 of every number under a key ending in
    _paise (rupees) or _bp (percent)."""
    out = numbers(obj)
    if isinstance(obj, dict):
        for k, v in obj.items():
            out |= source_numbers(v)
            if isinstance(k, str) and k.endswith(SCALED):
                out |= {round(n / 100, 6) for n in numbers(v)}
    elif isinstance(obj, list):
        for v in obj:
            out |= source_numbers(v)
    return out


def dates(obj: Any) -> set[str]:
    """Every date written in the strings of a JSON value, as ISO strings."""
    return {d for s in strings(obj) for d in _split_dates(s)[1]}


def without_links(text: str) -> str:
    """The text with only the links themselves taken out (a wa.me number, a mailto address, a /v1/ path); what
    is left, a link's message body included, is URL-decoded so that it can be checked."""
    return unquote(LINK_PARTS.sub(" ", text))


def strings(obj: Any) -> list[str]:
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        return [s for v in obj.values() for s in strings(v)]
    if isinstance(obj, list):
        return [s for v in obj for s in strings(v)]
    return []


def code_checks(criteria: list[str], output: dict[str, Any], evidence: dict[str, Any]) -> list[dict[str, Any]]:
    """Run each code check against the step output and its evidence (tools, approvals, allowed texts)."""
    data = output.get("data") or {}
    ok_tools = {t["tool"] for t in evidence["tools"] if t["ok"]}
    results = []
    for c in criteria:
        kind, _, arg = c.partition(":")
        if kind == "tool":
            passed, detail = arg in ok_tools, f"{arg} {'succeeded' if arg in ok_tools else 'was not called successfully'}"
        elif kind == "field":
            value = resolve(data, arg)
            passed = value is not None and value != [] and value != ""
            detail = f"{arg} is {'present' if passed else 'missing'}"
        elif kind == "approval":
            passed = arg in evidence["approvals"]
            detail = f"{'asked' if passed else 'did not ask'} for {arg} approval"
        elif c == "numbers_from_tools":
            tool_results = [t["result"] for t in evidence["tools"]]
            allowed = source_numbers(tool_results) | source_numbers(evidence["texts"]) | {0.0, 1.0}
            written = [output.get("summary"), data]
            stray = sorted(n for n in numbers(written) if n not in allowed)
            known = dates(tool_results) | dates(evidence["texts"]) | set(evidence.get("dates", ()))
            stray_dates = sorted(dates(written) - known)
            passed = not stray and not stray_dates
            detail = "; ".join([*([f"numbers not found in tool results: {stray[:5]}"] if stray else []),
                                *([f"dates not found in tool results: {stray_dates[:5]}"] if stray_dates else [])]
                               ) or "every number came from a tool"
        elif c == "no_promises":
            text = " ".join(strings(output)).lower()
            banned = [b for b in BANNED if b in text]
            passed, detail = not banned, "no promises" if not banned else f"promises: {', '.join(banned)}"
        else:   # share links carry her recipient's phone number; ids are ours; neither is an identity number
            pii = find_pii(" ".join(SYSTEM_ID.sub(" ", without_links(x)) for x in strings(output)))
            passed, detail = not pii, "no identity numbers" if not pii else f"looks like: {', '.join(pii)}"
        results.append({"name": c, "passed": passed, "detail": detail})
    return results


# ---- the founder's answer ---------------------------------------------------------------

def _format(value: Any, fmt: str, lang: str) -> str:
    if fmt in ("money", "signed_money"):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("money needs whole paise")
        text = render.money(value, lang)
        return ("+" + text) if fmt == "signed_money" and value > 0 else text
    if fmt == "count":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("count needs a number")
        return render.indian_grouping(int(value)) if float(value).is_integer() else f"{value:g}"
    if fmt == "percent_bp":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("percent_bp needs whole basis points")
        return f"{value / 100:g}%"
    if fmt == "list":
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ValueError("list needs a list of strings")
        return ", ".join(value)
    if fmt == "link":
        if not isinstance(value, str) or not LINK.match(value):
            raise ValueError("link must be a wa.me, mailto or app link")
        return value
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise ValueError("text needs a string")
    return str(value)


def fill_answer(out: dict[str, Any], results: dict[str, Any], lang: str,
                sources: Any = None) -> tuple[str, list[str]]:
    """(filled text, problems). Problems mean the Composer's output is refused.

    With `sources` (the goal's tool results and her own words), a filled value whose numbers are not all in
    the sources is a problem too."""
    allowed = source_numbers(sources) | {0.0, 1.0} if sources is not None else None
    template, values = out.get("text", ""), out.get("values", {})
    problems = []
    if render.bare_digits(template):
        problems.append("the text has digits; put every number in a placeholder")
    used = set(render.used_placeholders(template))
    problems += [f"placeholder {{{{{n}}}}} has no value" for n in sorted(used - set(values))]
    filled: dict[str, tuple[str, Any]] = {}
    checkable = render.strip_placeholders(template)
    for name in sorted(used & set(values)):
        spec = values[name]
        value = resolve(results, spec["ref"])
        if value is None:
            problems.append(f"{spec['ref']} is not in the verified results")
            continue
        try:
            filled[name] = (_format(value, spec["format"], lang), value)
        except ValueError as exc:
            problems.append(f"{name}: {exc}")
            continue
        if allowed is not None and (stray := sorted(n for n in numbers(value) if n not in allowed)):
            problems.append(f"{name}: {stray[:3]} is not in any tool result of this goal")
        checkable += " " + (without_links(filled[name][0]) if spec["format"] == "link" else filled[name][0])
    low = checkable.lower()
    problems += [f"remove the promise '{b}'" for b in BANNED if b in low]
    if find_pii(checkable):
        problems.append("the answer contains what looks like an identity or bank number")
    return render.fill(template, filled), problems

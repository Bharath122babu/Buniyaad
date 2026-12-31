"""Scripted work agents: each reads its step, calls the real tools its job needs and
finishes with a result built only from what those tools returned.

Invariants: deterministic (same messages, same reply); a scripted agent never
writes a number it did not read from a tool result, the goal text or its step
inputs; when the goal does not say enough, it asks with founder.ask instead
of guessing.
"""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import date, timedelta
from typing import Any, Callable

from ..ai.parsing import first_number
from .providers import ChatResult, ToolCall

# ---- the scripted framework (shared with scripted.py) -------------------------------------


class Seen:
    """What a scripted agent can see: its step blocks and the tool calls made so far."""

    def __init__(self, step: dict[str, Any], blocks: dict[str, Any], calls: list[dict[str, Any]], feedback: list[str]):
        self.step, self.blocks, self.calls, self.feedback = step, blocks, calls, feedback

    @property
    def inputs(self) -> dict[str, Any]:
        return self.step.get("inputs") or {}

    @property
    def lang(self) -> str:
        return self.step.get("language", "hi")

    @property
    def state(self) -> dict[str, Any]:
        return self.blocks.get("state") or {}

    @property
    def data(self) -> dict[str, Any]:
        return self.blocks.get("data") or {}

    def last(self, name: str, **match: Any) -> dict[str, Any] | None:
        for c in reversed(self.calls):
            if c["name"] == name and all(c["args"].get(k) == v for k, v in match.items()):
                return c
        return None

    def result(self, name: str, **match: Any) -> dict[str, Any] | None:
        c = self.last(name, **match)
        return c["result"] if c and c["ok"] else None

    def answer(self) -> str | None:
        r = self.result("founder.ask")
        return r.get("answer") if r else None


def call(name: str, **args: Any) -> ChatResult:
    return ChatResult(content=None, tool_calls=[ToolCall(id="scripted", name=name, arguments=args)])


def finish(obj: dict[str, Any]) -> ChatResult:
    return ChatResult(content=json.dumps(obj, ensure_ascii=False))


def work(summary: str, data: dict[str, Any], status: str = "complete") -> ChatResult:
    return finish({"summary": summary, "data": data, "status": status})


def hi_en(seen: Seen, hi: str, en: str) -> str:
    return hi if seen.lang == "hi" else en


def norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).translate(str.maketrans("०१२३४५६७८९", "0123456789")).lower()


# ---- text understanding ---------------------------------------------------------------------

APPLY = re.compile(r"(apply|register|registration|karwa|करवा|आवेदन|अप्लाई|अपना ल|adopt|badal do|बदल दो|update my plan)")
# A question ("Which schemes can I apply for?", "kya main apply kar sakti hoon?") asks about eligibility.
_QUESTION = re.compile(r"\?\s*$|^\s*(which|what|can|could|am|do|does|is|are|how|kaun|kaunsi|kaunse|kya|क्या|कौन)\b")
# Unless it says outright that she wants to go ahead now.
_EXPLICIT_APPLY = re.compile(r"(help me (to )?apply|apply now|start (my|the) application|adopt it|"
                             r"(apply|register|adopt) (for|to) (it|this|that)\b|aavedan kar(wa)? do|आवेदन कर(वा)? (दो|दें|दीजिए))")


def wants_apply(text: str) -> bool:
    """Does she ask us to act (hand an application to her, propose a change), not just ask what is possible?"""
    low = norm(text)
    if _EXPLICIT_APPLY.search(low):
        return True
    return bool(APPLY.search(low)) and not _QUESTION.search(low)
_NUM = r"(\d[\d,]*|[^\s\d,.!?।]+)"
_EXPENSE_ITEMS = r"(gas|cylinder|सिलेंडर|गैस|sabzi|सब्ज़ी|सब्जी|doodh|दूध|tel|तेल|saman|सामान|kharcha|ख़र्चा|खर्चा|rent|kiraya|किराया|aata|आटा)"
_RUPEE = r"(?:₹|rs\.?|rupaye|rupees|rupay|रुपये|रुपए)"


def _number(token: str) -> int | None:
    token = token.replace(",", "")
    if token.isdigit():
        return int(token)
    n = first_number(token)
    return int(n) if n is not None and float(n).is_integer() else None


def parse_ledger(text: str, products: list[dict[str, Any]]) -> dict[str, Any]:
    """Units per product id, sales and expenses in paise, from what she said ("aaj 25 thali biki, 300 ka gas")."""
    low = norm(text)
    units: dict[str, int] = {}
    for p in products:
        names = sorted({p["id"].lower(), *(n.lower() for n in (p.get("name") or {}).values())}, key=len, reverse=True)
        for name in names:
            m = re.search(_NUM + r"\s+" + re.escape(name), low) or re.search(re.escape(name) + r"\s+" + _NUM, low)
            if m and (n := _number(m.group(1))) is not None:
                units[p["id"]] = n
                break
    expenses = 0
    for m in re.finditer(r"(\d[\d,]*)\s*" + _RUPEE + r"?\s*(?:ka|ki|ke|का|की|के)\s+" + _EXPENSE_ITEMS, low):
        expenses += int(m.group(1).replace(",", "")) * 100
    for m in re.finditer(r"(?:kharcha|ख़र्चा|खर्चा|expenses?|spent)\D{0,12}(\d[\d,]*)", low):
        expenses += int(m.group(1).replace(",", "")) * 100
    sales = None
    m = re.search(r"(\d[\d,]*)\s*" + _RUPEE + r"?\s*(?:ki|की)?\s*(?:bikri|बिक्री|sale|sales)", low) or \
        re.search(r"(?:bikri|बिक्री|sales?)\D{0,12}" + _RUPEE + r"?\s*(\d[\d,]*)", low)
    if m:
        sales = int(m.group(1).replace(",", "")) * 100
    out: dict[str, Any] = {}
    if units:
        out["units"] = units
    if sales is not None:
        out["sales_paise"] = sales
    if expenses:
        out["expenses_paise"] = expenses
    return out


_PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?([6-9]\d{9})(?!\d)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_ROLE = r"(?:supplier|customer|grahak|ग्राहक|सप्लायर|ji|जी|bhaiya|भैया|didi|दीदी)"
_STOP = {"message", "msg", "whatsapp", "email", "mail", "ek", "a", "the", "is", "isko", "unko", "inko"}


def parse_message(text: str) -> dict[str, Any]:
    """Recipient, contact, channel and body of a message she asked for, from her own words."""
    phone, email = _PHONE.search(text), _EMAIL.search(text)
    channel = "email" if email or re.search(r"\b(e-?mail|mail)\b", text, re.I) else "whatsapp"
    contact = email.group(0) if channel == "email" and email else (phone.group(1) if phone else None)
    rest = _EMAIL.sub("", _PHONE.sub("", text))
    name = None
    m = re.search(r"([A-Za-z\u0900-\u097F]+)(?:\s+" + _ROLE + r")?\s+(?:ko|को)\b", rest)
    if m and m.group(1).lower() not in _STOP:
        name = m.group(1)
    elif (m := re.search(r"\bto\s+(?:my\s+)?(?:supplier\s+|customer\s+)?([A-Z][a-z]+)", rest)):
        name = m.group(1)
    audience = "customer" if re.search(r"(customer|grahak|ग्राहक|client)", text, re.I) else "other"
    if name is None:
        name = {"customer": "Customer"}.get(audience) or ("Supplier" if re.search(r"supplier|सप्लायर", text, re.I)
                                                          else None)
    body = None
    m = re.search(r"(?:\bki\b|\bकि\b|\bthat\b|:|\bsaying\b|\bbolo\b|\bkeh do\b)\s*(.+)$", rest, re.I | re.S)
    if m and m.group(1).strip(" .।"):
        body = m.group(1).strip(" .।")
    return {"to_name": name, "to_contact": contact, "channel": channel, "body": body, "audience": audience}


def parse_edit(text: str) -> dict[str, str] | None:
    """`replace "<old>" with "<new>" in <path>` (quotes ' " or `), the only edit spec the scripted Coder trusts."""
    m = re.search(r"replace\s+([\"'`])(.+?)\1\s+with\s+([\"'`])(.*?)\3\s+in\s+([\w./-]+)", text, re.I | re.S)
    return {"old": m.group(2), "new": m.group(4), "path": m.group(5).rstrip(".")} if m else None


def parse_reminder(text: str, today: date) -> dict[str, str]:
    low = norm(text)
    m = re.search(r"(\d{4}-\d{2}-\d{2})", low)
    if m:
        due = date.fromisoformat(m.group(1))
    elif re.search(r"(parso|परसों|day after tomorrow)", low):
        due = today + timedelta(days=2)
    elif re.search(r"(aaj|आज|today)", low) and not re.search(r"(kal|कल|tomorrow)", low):
        due = today
    elif (m := re.search(r"in (\d+) days|(\d+) din (?:baad|mein)", low)):
        due = today + timedelta(days=int(m.group(1) or m.group(2)))
    else:
        due = today + timedelta(days=1)
    what = re.sub(r"(remind me( to)?|yaad dila(na|o|ना|ओ)?|याद दिला(ना|ओ|एँ)?|reminder|kal|कल|tomorrow|parso|परसों)",
                  " ", text, flags=re.I)
    what = re.sub(r"\s+", " ", what).strip(" ,.।") or text
    return {"text": what[:200], "due_date": due.isoformat()}


# ---- agents ----------------------------------------------------------------------------------

def analyst(seen: Seen) -> ChatResult:
    mode = seen.inputs.get("mode")
    if mode == "review":
        return _analyst_review(seen)
    if mode == "adopt":
        return _analyst_adopt(seen)
    return _analyst_what_if(seen)


def _analyst_what_if(seen: Seen) -> ChatResult:
    template = seen.inputs.get("template")
    w = seen.last("compiler.what_if")
    if w is None:
        return call("compiler.what_if", template=template)
    if not w["ok"]:
        return work(f"The what-if could not run: {w['error']}", {"template": template}, "blocked")
    r = w["result"]
    dry = seen.last("compiler.dry_run")
    if dry is None:
        return call("compiler.dry_run", ops=r["ops"])
    data: dict[str, Any] = {k: r[k] for k in ("template", "label", "fork_id", "current", "what_if", "deltas", "ops")}
    after = (dry["result"] or {}).get("after", {}) if dry["ok"] else {}
    data["cross_check"] = {"dry_run_monthly_profit": after.get("monthly_profit"),
                           "matches": after.get("monthly_profit") == r["what_if"]["monthly_profit"]}
    if template == "raise_price":
        nxt = _price_margin(seen, r, data)
    elif template == "small_loan":
        nxt = _loan(seen, r, data)
    else:
        nxt = None
    if nxt is not None:
        return nxt
    profit = r["what_if"]["monthly_profit"]
    return work(f"What-if {template}: monthly profit {r['current']['monthly_profit']} -> {profit} paise "
                f"(change {r['deltas']['monthly_profit']}); the dry run "
                f"{'agrees' if data['cross_check']['matches'] else 'disagrees'}.", data)


def _price_margin(seen: Seen, r: dict[str, Any], data: dict[str, Any]) -> ChatResult | None:
    ue = seen.result("state.read")
    if ue is None:
        return call("state.read", paths=["/derived/unit_economics"])
    op = next((o for o in r["ops"] if o["path"].endswith("/price/value")), None)
    econ = ue["values"].get("/derived/unit_economics") or {}
    if op is None or not econ:
        return None
    pid = next(iter(econ))
    m = seen.result("finance.calc", op="margin")
    if m is None:
        return call("finance.calc", op="margin", price_paise=op["value"], unit_cost_paise=econ[pid]["unit_cost"])
    data["margin"] = {"product_id": pid, "new_price_paise": op["value"], "margin_paise": m["margin_paise"],
                      "margin_bp": m["margin_bp"]}
    return None


def _loan(seen: Seen, r: dict[str, Any], data: dict[str, Any]) -> ChatResult | None:
    savings_op = next(o for o in r["ops"] if o["path"] == "/money/savings")
    old = ((seen.state.get("/money") or {}).get("savings") or {}).get("value")
    if old is None:
        return None
    principal = savings_op["value"]["value"] - old
    e = seen.result("finance.calc", op="emi")
    if e is None:
        return call("finance.calc", op="emi", principal_paise=principal, annual_rate_bp=1200, months=24)
    a = seen.result("finance.calc", op="loan_affordable")
    if a is None:
        return call("finance.calc", op="loan_affordable", emi_paise=e["emi_paise"],
                    monthly_profit_paise=max(0, r["what_if"]["monthly_profit"]))
    d = seen.last("agent.delegate")
    if d is None:
        return call("agent.delegate", agent="Compliance", instruction="Check which loan schemes her plan matches.",
                    tools=["schemes.match"], inputs={"mode": "match"})
    data["loan"] = {"principal_paise": principal, "annual_rate_bp": 1200, "months": 24, "emi_paise": e["emi_paise"],
                    "total_interest_paise": e["total_interest_paise"], "affordable": a["affordable"]}
    child = ((d["result"] or {}).get("output") or {}).get("data") or {} if d["ok"] else {}
    data["schemes"] = {"count": child.get("count", 0), "names": child.get("names", [])}
    return None


def _analyst_review(seen: Seen) -> ChatResult:
    tests = seen.result("ledger.query", kind="tests")
    if tests is None:
        return call("ledger.query", kind="tests")
    fc = seen.result("forecast.sales")
    if fc is None:
        return call("forecast.sales", days_ahead=7)
    c = tests["counts"]
    return work(f"Tests: {c['green']} green, {c['red']} red, {c['insufficient_data']} without enough data.",
                {"counts": c, "tests": tests["tests"], "forecast": fc, "scale_unlocked": tests["scale_unlocked"]})


def _analyst_adopt(seen: Seen) -> ChatResult:
    source = next((v["data"] for v in seen.data.values() if "ops" in (v.get("data") or {})), None)
    if source is None:
        return work("No what-if ops were given to adopt.", {}, "blocked")
    p = seen.last("state.propose_patch")
    if p is None:
        return call("state.propose_patch", ops=source["ops"], rationale=f"Adopt the what-if: {source['label']['en']}")
    if not p["ok"]:
        return work(f"The change could not be proposed: {p['error']}", {}, "blocked")
    r = p["result"]
    return work(f"Proposed patch {r['patch_id']}; she {r['status']} it.",
                {"patch_id": r["patch_id"], "status": r["status"], "applied_version": r.get("applied_version")})


def bookkeeper(seen: Seen) -> ChatResult:
    mode = seen.inputs.get("mode", "record")
    if mode == "review":
        s = seen.result("ledger.query", kind="summary")
        if s is None:
            return call("ledger.query", kind="summary", days=seen.inputs.get("days", 7))
        return work(f"{s['entry_days']} days with entries in the last {s['days']} days.",
                    {k: s[k] for k in ("days", "entry_days", "entries", "sales_paise", "expenses_paise", "units",
                                       "best_day")})
    if mode == "reminder":
        r = seen.last("reminder.create")
        if r is None:
            return call("reminder.create", text=seen.inputs["text"], due_date=seen.inputs["due_date"])
        if not r["ok"]:
            return work(f"Reminder not saved: {r['error']}", {}, "blocked")
        return work(f"Reminder saved for {r['result']['due_date']}.", r["result"])
    return _record(seen)


def _record(seen: Seen) -> ChatResult:
    d = seen.last("ledger.draft_entry")
    if d is None:
        products = ((seen.state.get("/products")) or [])
        text = seen.step["goal"] + " " + (seen.answer() or "")
        fields = parse_ledger(text, products)
        if not fields.get("units") and "sales_paise" not in fields:
            if seen.last("founder.ask") is None:
                names = ", ".join((p.get("name") or {}).get(seen.lang) or p["id"] for p in products)
                return call("founder.ask", question=hi_en(seen, f"आज कितना बिका? ({names})",
                                                          f"How many did you sell today? ({names})"))
            return work("She did not say what she sold.", {}, "needs_founder")
        return call("ledger.draft_entry", **fields, note=seen.step["goal"][:200])
    if not d["ok"]:
        return work(f"The entry could not be drafted: {d['error']}", {}, "blocked")
    r = d["result"]
    data = {k: r.get(k) for k in ("entry_id", "date", "units", "sales_paise", "expenses_paise")}
    data["status"] = r.get("status")
    return work(f"Drafted entry {r['entry_id']}; she {r.get('status')} it.", data)


def messenger(seen: Seen) -> ChatResult:
    """Writer and Customer desk: draft in her voice, ask to send, report the link."""
    i = seen.inputs
    body = i.get("body") or seen.answer()
    if body is None:
        if seen.last("founder.ask") is None:
            return call("founder.ask", question=hi_en(seen, "संदेश में क्या लिखना है?", "What should the message say?"))
        return work("She did not say what the message should say.", {}, "needs_founder")
    name = i.get("to_name") or hi_en(seen, "आप", "there")
    key = "contact:" + re.sub(r"[^a-z0-9]+", "-", norm(name)).strip("-")[:50]
    contact = i.get("to_contact")
    if contact is None and key != "contact:":   # names in Devanagari have no ASCII key; nothing to look up
        mem = seen.last("memory.read")
        if mem is None:
            return call("memory.read", key=key)
        contact = (mem["result"] or {}).get("value") if mem["ok"] else None
    draft = seen.last("message.draft")
    if draft is None:
        alias = (seen.state.get("/founder/alias") or "").strip()
        text = hi_en(seen, f"नमस्ते {name} जी, {body}। धन्यवाद" + (f", {alias}" if alias else ""),
                     f"Hello {name}, {body}. Thank you" + (f", {alias}" if alias else ""))
        args: dict[str, Any] = {"channel": i.get("channel", "whatsapp"), "to_name": name, "text": text}
        if contact:
            args["to_contact"] = contact
        return call("message.draft", **args)
    if not draft["ok"]:
        return work(f"The draft was refused: {draft['error']}", {}, "blocked")
    sent = seen.last("message.send")
    if sent is None:
        return call("message.send", draft_id=draft["result"]["draft_id"])
    if i.get("to_contact") and seen.last("memory.write") is None:
        return call("memory.write", key=key, value=i["to_contact"])
    r = sent["result"] if sent["ok"] else {"status": "failed"}
    data = {"draft_id": draft["result"]["draft_id"], "channel": draft["result"]["channel"], "to_name": name,
            "text": draft["result"]["text"], "sent_status": r.get("status")}
    if r.get("link"):
        data["link"] = r["link"]
    return work(f"Draft {data['draft_id']} is {data['sent_status']}.", data)


def compliance(seen: Seen) -> ChatResult:
    m = seen.result("schemes.match")
    if m is None:
        return call("schemes.match")
    matches = [{k: s[k] for k in ("id", "name", "level", "documents", "source_name", "verified")} | {"why": len(s["why"])}
               for s in m["matches"]]
    data: dict[str, Any] = {"matches": matches, "count": m["count"], "names": [s["name"] for s in matches],
                            "verified_all": m["verified_all"], "data_version": m["data_version"]}
    if seen.inputs.get("mode") == "apply" and matches:
        h = seen.last("handoff.to_founder")
        if h is None:
            top = m["matches"][0]
            steps = [hi_en(seen, f"सरकारी जानकारी देखें: {top['source_name']}", f"Read the official source: {top['source_name']}"),
                     hi_en(seen, "ये काग़ज़ तैयार रखें: " + ", ".join(top["documents"]),
                           "Keep these documents ready: " + ", ".join(top["documents"])),
                     hi_en(seen, "आवेदन आप ख़ुद पोर्टल या बैंक में कर सकते हैं; हम कोई फ़ॉर्म जमा नहीं करते।",
                           "Apply yourself on the portal or at the bank; we never submit forms.")]
            return call("handoff.to_founder", title=hi_en(seen, f"{top['name']}: आवेदन आपको करना है",
                                                          f"{top['name']}: the application is yours to do"),
                        steps=steps, reason=hi_en(seen, "आवेदन और दस्तख़त सिर्फ़ आप कर सकते हैं।",
                                                  "Only you may apply and sign."))
        data["handoff_done"] = bool(h["ok"] and (h["result"] or {}).get("done"))
    return work(f"{m['count']} schemes match her plan; verified data: {m['verified_all']}.", data)


def coder(seen: Seen) -> ChatResult:
    edit = seen.inputs.get("edit") or (parse_edit(seen.answer() or ""))
    if edit is None:
        if seen.last("founder.ask") is None:
            return call("founder.ask", question='Which exact change should I make? Write: replace "old" with "new" '
                                                'in path/to/file.py')
        return work("The change was not specified.", {}, "needs_founder")
    if seen.last("plan.todo") is None:
        return call("plan.todo", items=[{"text": f"Read {edit['path']}", "done": False},
                                        {"text": "Make the edit", "done": False}, {"text": "Run tests", "done": False}])
    view = seen.last("workspace.view", path=edit["path"])
    if view is None:
        return call("workspace.view", path=edit["path"])
    if not view["ok"]:
        return work(f"Could not read {edit['path']}: {view['error']}", {}, "blocked")
    e = seen.last("workspace.edit")
    if e is None:
        return call("workspace.edit", path=edit["path"], expected_revision=view["result"]["revision"],
                    old_text=edit["old"], new_text=edit["new"])
    if not e["ok"]:
        return work(f"The edit failed: {e['error']}", {"files_changed": []}, "blocked")
    t = seen.last("terminal.run")
    if t is None:   # waits for her approval of this exact command, then runs
        command = seen.inputs.get("test_command")
        if not command:
            listing = seen.last("workspace.view", path=".")
            if listing is None:
                return call("workspace.view", path=".")
            command = targeted_test_command(edit["path"], _entries(listing))
        return call("terminal.run", command=command)
    ran = bool(t["ok"]) and "exit_code" in (t["result"] or {})
    tests = {"exit_code": t["result"]["exit_code"], "passed": bool(t["result"]["passed"])} if ran else \
        {"exit_code": None, "passed": False}
    outcome = "passed" if tests["passed"] else ("failed" if ran else "not run")
    return work(f"Edited {edit['path']}; tests {outcome}.",
                {"files_changed": [e["result"]["path"]], "tests": tests, "tests_result": outcome})


#: Quiet, and no .pytest_cache written, so two runs in one workspace do not race on it.
PYTEST = "python -m pytest -q -p no:cacheprovider"


def _entries(listing: dict[str, Any]) -> list[str]:
    if not listing.get("ok"):
        return []
    out = []
    for e in (listing.get("result") or {}).get("entries", []):
        p = e if isinstance(e, str) else (e.get("path") if isinstance(e, dict) else None)
        if p:
            out.append(str(p).removeprefix("./"))
    return out


def targeted_test_command(path: str, files: list[str]) -> str:
    """The edited module's own test file (test_<name>.py or <name>_test.py), so concurrent code goals never run,
    and break, each other's whole suite; the whole suite only when no test file matches."""
    name = path.split("/")[-1]
    stem = name.rsplit(".", 1)[0]
    if name.startswith("test_") or name.endswith("_test.py"):
        return f"{PYTEST} {path}"
    wanted = {f"test_{stem}.py", f"{stem}_test.py"}
    found = sorted((f for f in files if f.split("/")[-1] in wanted), key=lambda f: (f.count("/"), f))
    return f"{PYTEST} {found[0]}" if found else PYTEST


_RISKS = [(re.compile(r"^\+.*\bprint\("), "adds a print() call"), (re.compile(r"^\+.*\b(TODO|FIXME)\b"), "adds a TODO"),
          (re.compile(r"^\+.*\b(breakpoint\(\)|import pdb)"), "adds a debugger"),
          (re.compile(r"^\+.*(api[_-]?key|secret|password)\s*=\s*['\"]", re.I), "adds a secret-looking value")]


def code_reviewer(seen: Seen) -> ChatResult:
    """Reviews the diff and the test runs she approved for the Coder (from <evidence>); runs no tests itself."""
    d = seen.result("workspace.diff")
    if d is None:
        return call("workspace.diff")
    runs = (seen.blocks.get("evidence") or {}).get("test_runs") or []
    last = runs[-1] if runs else None
    passed = bool(last and last["ok"] and last.get("passed"))
    lines = [ln for ln in d["diff"].splitlines() if not ln.startswith("+++")]
    findings = sorted({msg for ln in lines for rx, msg in _RISKS if rx.search(ln)})
    if not d["files"]:
        findings.append("no change to review")
    if last is None:
        findings.append("the tests were not run")
    elif not passed:
        findings.append("tests do not pass")
    verdict = "approve" if not findings else "request_changes"
    return work(f"Reviewed {len(d['files'])} changed files: {verdict}.",
                {"verdict": verdict, "findings": findings, "tests_passed": passed, "files": d["files"]})


def project_reviewer(seen: Seen) -> ChatResult:
    v = seen.result("workspace.view")
    if v is None:
        return call("workspace.view", path=".")
    s = seen.result("workspace.search")
    if s is None:
        return call("workspace.search", query="TODO")
    findings = [f"{m['path']}:{m['line']} {m['preview'].strip()[:120]}" for m in s["matches"][:5]]
    return work(f"{v['count']} files; {s['count']} TODO notes.",
                {"files": v["count"], "todo_count": s["count"], "findings": findings})


def sourcing(seen: Seen) -> ChatResult:
    st = seen.result("state.read")
    if st is None:
        return call("state.read", paths=["/plan/daily_units"])
    s = seen.result("ledger.query", kind="summary")
    if s is None:
        return call("ledger.query", kind="summary", days=7)
    planned = {pid: u.get("value") for pid, u in (st["values"].get("/plan/daily_units") or {}).items()}
    return work("Planned daily units and last week's sales read.", {"planned_daily_units": planned,
                                                                    "units_last_week": s["units"]})


def researcher(seen: Seen) -> ChatResult:
    s = seen.last("web.search")
    if s is None:
        return call("web.search", query=seen.step["goal"][:200], limit=3)
    hits = (s["result"] or {}).get("results", []) if s["ok"] else []
    f = seen.last("web.fetch")
    if f is None and hits:
        return call("web.fetch", url=hits[0]["url"], question=seen.step["goal"][:300])
    sources = [{"url": f["result"]["url"], "passages": f["result"]["passages"],
                "suspected_injection": f["result"]["suspected_injection"]}] if f and f["ok"] else []
    return work(f"{len(hits)} results, {len(sources)} page read.", {"sources": sources, "results": hits},
                "complete" if sources else "blocked")


WORK: dict[str, Callable[[Seen], ChatResult]] = {
    "Analyst": analyst, "Bookkeeper": bookkeeper, "Writer": messenger, "Customer desk": messenger,
    "Compliance": compliance, "Coder": coder, "Code reviewer": code_reviewer, "Project reviewer": project_reviewer,
    "Sourcing": sourcing, "Researcher": researcher,
}

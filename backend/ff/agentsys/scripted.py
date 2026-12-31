"""Scripted system agents (Router, Planner, Verifier, Composer, Reader) and the dispatcher.

Each reads the same messages a model would: the tagged blocks of the step's
user message, its earlier tool calls and their results. Invariants: pure
functions of the messages; numbers in founder text are placeholders mapped
to verified results, never written out.
"""
from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from .checks import BACKTICK, numbers, resolve
from .providers import ChatResult
from .scripted_work import (WORK, Seen, call, finish, norm, parse_edit, parse_message, parse_reminder, wants_apply,
                            work)
from .tools.web import injection_signals

TAG = re.compile(r"<(step|state|memory|data|evidence|fetched|feedback)>(.*?)</\1>", re.S)


def parse(messages: list[dict[str, Any]]) -> Seen:
    """The step blocks of the first user message, the tool calls with their results, and any feedback."""
    blocks: dict[str, Any] = {}
    users = [m for m in messages if m["role"] == "user"]
    for tag, body in TAG.findall(users[0]["content"] if users else ""):
        blocks[tag] = body if tag in ("fetched", "feedback") else json.loads(body)
    feedback = [m["content"] for m in users[1:]]
    names = {c["id"]: c for m in messages if m["role"] == "assistant" for c in m.get("tool_calls") or []}
    calls = []
    for m in messages:
        if m["role"] != "tool" or m["tool_call_id"] not in names:
            continue
        c, body = names[m["tool_call_id"]], json.loads(m["content"])
        calls.append({"name": c["name"], "args": c["arguments"], "ok": bool(body.get("ok")),
                      "result": body.get("result"), "error": body.get("error")})
    return Seen(blocks.get("step") or {}, blocks, calls, feedback)


def respond(agent: str, messages: list[dict[str, Any]], tools: set[str]) -> ChatResult:
    seen = parse(messages)
    fn = SYSTEM.get(agent) or WORK.get(agent)
    if fn is None:
        return work(f"No scripted behaviour for {agent}.", {}, "blocked")
    return fn(seen)


# ---- Router ----------------------------------------------------------------------------------

_RULES: list[tuple[str, str | None, str]] = [
    ("draft_message", None, r"(message|msg|whatsapp|sandesh|संदेश|मैसेज|e-?mail|\breply\b|जवाब)"),
    ("reminder", None, r"(remind|yaad dila|याद दिला|reminder|रिमाइंडर)"),
    ("record_ledger", None, r"(\d|एक|दो|पाँच|दस|बीस|पच्चीस|तीस).{0,40}(biki|bika|bike|bikri|sold|bech|बिक|बेच|kharch|ख़र्च|खर्च|"
                            r"expense|spent|ka gas|का गैस)"),
    ("schemes", None, r"(scheme|yojana|योजना|mudra|मुद्रा|subsidy|सब्सिडी|eligib|पात्र|sarkari|सरकारी|udyam|उद्यम)"),
    ("what_if", "raise_price", r"((price|prices|daam|दाम|rate|keemat|क़ीमत|कीमत).{0,30}(badha|बढ़ा|increase|raise|\bup\b|"
                               r"zyada)|(raise|increase|badha|बढ़ा).{0,20}(price|prices|daam|दाम|rate))"),
    ("what_if", "add_product", r"((add|naya|nayi|नया|नई|new).{0,30}(product|item|cheez|चीज़|dish)|(product|item).{0,20}"
                               r"(add|jod|जोड़))"),
    ("what_if", "small_loan", r"(loan|लोन|udhaar|उधार|karz|क़र्ज़|कर्ज)"),
    ("what_if", "rent_stall", r"(stall|thela|thela|ठेला|स्टॉल|dukaan|दुकान|kiraye par|rent a)"),
    ("weekly_review", None, r"(week|hafte|hafta|हफ़्ते|हफ्ते|हफ़्ता|weekly|review|summary|kaisa chal|कैसा चल|hisaab|हिसाब)"),
    ("record_ledger", None, r"(biki|bika|bikri|sold|बिक|बेच|kharcha|ख़र्चा|खर्चा|expense)"),
]
_CODE = r"\b(code|bug|tests?|function|refactor|repo|workspace)\b|\.(py|ts|tsx|js)\b"


def classify(text: str, workspace: bool) -> tuple[str, str | None, str]:
    low = norm(text)
    if workspace and re.search(_CODE, low):
        if re.search(r"\b(review|audit)\b", low) and not re.search(r"\b(replace|fix|change|edit)\b", low):
            return "project_review", None, "asks to review the workspace code"
        return "code_task", None, "asks for a code change in the workspace"
    for family, template, rx in _RULES:
        if re.search(rx, low):
            return family, template, f"matched {family}" + (f" ({template})" if template else "")
    return "unknown", None, "no family matched"


def router(seen: Seen) -> ChatResult:
    workspace = bool((seen.step.get("features") or {}).get("workspace"))
    family, template, reason = classify(seen.step["goal"], workspace)
    if family == "unknown":
        answer = seen.answer()
        if answer is None and seen.last("founder.ask") is None:
            return call("founder.ask", question=_hi_en(seen, "आप किस काम में मदद चाहते हैं?",
                                                       "What would you like help with?"),
                        options=_options(seen))
        if answer:
            family, template, reason = classify(seen.step["goal"] + " " + answer, workspace)
            reason += " after her answer"
    confidence = 0.9 if family != "unknown" else 0.2
    return finish({"family": family, "template": template, "confidence": confidence, "reason": reason})


def _options(seen: Seen) -> list[str]:
    return [_hi_en(seen, "किसी फ़ैसले का हिसाब (स्टॉल, दाम, लोन)", "Check a decision (stall, price, loan)"),
            _hi_en(seen, "आज की बिक्री दर्ज करना", "Record today's sales"),
            _hi_en(seen, "सरकारी योजनाएँ देखना", "See government schemes"),
            _hi_en(seen, "ग्राहक या सप्लायर को संदेश", "Message a customer or supplier"),
            _hi_en(seen, "हफ़्ते का हिसाब", "Weekly review")]


def _hi_en(seen: Seen, hi: str, en: str) -> str:
    return hi if seen.lang == "hi" else en


# ---- Planner ---------------------------------------------------------------------------------

def _step(sid: str, agent: str, instruction: str, success: list[str], reads: list[str] | None = None,
          depends_on: list[str] | None = None, inputs: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"id": sid, "agent": agent, "instruction": instruction, "depends_on": depends_on or [],
            "success": success, "reads": reads or [], "inputs": inputs or {}}


def plan_for(goal: str, family: str, template: str | None, today: date) -> list[dict[str, Any]]:
    apply = wants_apply(goal)
    if family == "what_if":
        success = ["tool:compiler.what_if", "tool:compiler.dry_run", "field:deltas.monthly_profit",
                   "numbers_from_tools", "States the new monthly profit (`what_if.monthly_profit`)"]
        if template == "small_loan":
            success.insert(2, "field:loan.emi_paise")
        steps = [_step("s1", "Analyst", f"Run the {template} what-if on a copy of her plan, compare the key numbers "
                       "with her current plan and cross-check them with a dry run.", success,
                       ["/products", "/plan", "/money"], inputs={"mode": "what_if", "template": template})]
        if apply:
            steps.append(_step("s2", "Analyst", "Propose the what-if change to her real plan for her approval.",
                               ["tool:state.propose_patch", "approval:apply_patch", "field:status"],
                               depends_on=["s1"], inputs={"mode": "adopt"}))
        return steps
    if family == "record_ledger":
        return [_step("s1", "Bookkeeper", "Turn what she said into a ledger draft and get her confirmation.",
                      ["tool:ledger.draft_entry", "approval:confirm_entry", "field:entry_id", "field:status",
                       "numbers_from_tools"], ["/products"], inputs={"mode": "record"})]
    if family == "schemes":
        success = ["tool:schemes.match", "field:count", "no_promises", "Names the source of each match (`matches`)"]
        if apply:
            success.append("approval:handoff")
        return [_step("s1", "Compliance", "Check which government schemes her plan matches"
                      + (" and hand the application to her." if apply else "."), success,
                      ["/money", "/idea", "/founder/location"], inputs={"mode": "apply" if apply else "match"})]
    if family == "draft_message":
        m = parse_message(goal)
        agent = "Customer desk" if m["audience"] == "customer" else "Writer"
        inputs = {k: m[k] for k in ("to_name", "to_contact", "channel", "body") if m[k]}
        return [_step("s1", agent, "Draft the message in her voice and ask her approval to send it.",
                      ["tool:message.draft", "approval:send_message", "field:sent_status", "no_identity_numbers",
                       "no_promises"], ["/founder/alias"], inputs=inputs)]
    if family == "weekly_review":
        return [_step("s1", "Bookkeeper", "Summarise her confirmed ledger for the last 7 days.",
                      ["tool:ledger.query", "field:sales_paise", "numbers_from_tools"], inputs={"mode": "review", "days": 7}),
                _step("s2", "Analyst", "Read her plan tests and estimate next week's sales.",
                      ["tool:ledger.query", "tool:forecast.sales", "field:counts", "numbers_from_tools"],
                      inputs={"mode": "review"})]
    if family == "reminder":
        return [_step("s1", "Bookkeeper", "Save the reminder she asked for.", ["tool:reminder.create", "field:reminder_id"],
                      inputs={"mode": "reminder", **parse_reminder(goal, today)})]
    if family == "code_task":
        # No fixed test command: the Coder runs the edited module's own test file (see scripted_work.coder).
        inputs: dict[str, Any] = {}
        if (edit := parse_edit(goal)) is not None:
            inputs["edit"] = edit
        return [_step("s1", "Coder", "Make the requested change, then run the tests.",
                      ["tool:workspace.edit", "tool:terminal.run", "field:tests_result",
                       "Reports the changed files (`files_changed`)"], inputs=inputs),
                _step("s2", "Code reviewer", "Review the change and the test run she approved.",
                      ["tool:workspace.diff", "field:verdict"], depends_on=["s1"])]
    if family == "project_review":
        return [_step("s1", "Project reviewer", "Audit the workspace read-only.",
                      ["tool:workspace.view", "tool:workspace.search", "field:files"])]
    return []


def planner(seen: Seen) -> ChatResult:
    last = seen.last("plan.submit")
    if last is not None and last["ok"] and last["result"]["accepted"]:
        return finish({"submitted": True, "step_count": last["result"]["step_count"]})
    if last is not None:
        return finish({"submitted": False, "step_count": 0})
    route = seen.step.get("route") or {}
    steps = plan_for(seen.step["goal"], route.get("family", "unknown"), route.get("template"),
                     date.fromisoformat(seen.step["today"]))
    return call("plan.submit", summary=f"Plan for {route.get('family')}", steps=steps)


# ---- Verifier --------------------------------------------------------------------------------

def verifier(seen: Seen) -> ChatResult:
    sid = seen.step["step_id"]
    ev = seen.result("evidence.get", step_id=sid)
    if ev is None:
        if seen.last("evidence.get") is None:
            return call("evidence.get", step_id=sid)
        ev = {"tools": [], "result": None}
    data = (seen.step.get("result") or {}).get("data") or {}
    known = numbers([t["result"] for t in ev["tools"]])
    checks = []
    for criterion in seen.step.get("criteria", []):
        paths = BACKTICK.findall(criterion)
        if not paths:
            checks.append({"name": criterion, "passed": False, "detail": "names no field to check"})
            continue
        problems = []
        for p in paths:
            value = resolve(data, p)
            if value in (None, [], ""):
                problems.append(f"{p} is missing")
            elif isinstance(value, (int, float)) and not isinstance(value, bool) and float(value) not in known:
                problems.append(f"{p} = {value} is not in any tool result")
            elif isinstance(value, list) and not ev["tools"]:
                problems.append(f"{p} has no tool evidence")
        checks.append({"name": criterion, "passed": not problems,
                       "detail": "; ".join(problems) or f"{', '.join(paths)} backed by the step's tool results"})
    return finish({"passed": all(c["passed"] for c in checks), "checks": checks})


# ---- Reader ----------------------------------------------------------------------------------

_STOPWORDS = {"what", "which", "where", "when", "with", "this", "that", "from", "have", "does", "about", "their",
              "there", "kya", "kitna", "hai"}


def reader(seen: Seen) -> ChatResult:
    question = seen.step.get("question", "")
    words = {w for w in re.findall(r"\w{4,}", norm(question)) if w not in _STOPWORDS}
    sentences = [s.strip() for s in re.split(r"(?<=[.!?।])\s+|\n+", seen.blocks.get("fetched", "")) if s.strip()]
    scored = []
    for i, s in enumerate(sentences):
        if injection_signals(s):
            continue
        score = len(words & set(re.findall(r"\w{4,}", norm(s))))
        if score:
            scored.append((-score, i, s[:400]))
    top = [s for _, _, s in sorted(scored)[:5]]
    return finish({"passages": top, "answer_found": bool(top)})


# ---- Composer --------------------------------------------------------------------------------

def _v(ref: str, fmt: str) -> dict[str, str]:
    return {"ref": ref, "format": fmt}


def composer(seen: Seen) -> ChatResult:
    route = seen.step.get("route") or {}
    hi = seen.lang == "hi"
    text, values = COMPOSE.get(route.get("family", "unknown"), _compose_unknown)(seen.data, hi)
    return finish({"text": text, "values": values})


def _compose_unknown(data: dict[str, Any], hi: bool) -> tuple[str, dict[str, Any]]:
    if hi:
        return ("यहाँ आप ये काम करवा सकते हैं: किसी फ़ैसले का हिसाब (जैसे स्टॉल लगाना, दाम बढ़ाना या छोटा लोन), आज की बिक्री "
                "दर्ज करना, सरकारी योजनाएँ देखना, ग्राहक या सप्लायर को संदेश, हफ़्ते का हिसाब और रिमाइंडर। "
                "इनमें से कोई एक काम लिखकर बताएँ।", {})
    return ("I can help with: checking a decision (renting a stall, raising prices or a small loan), recording "
            "today's sales, finding government schemes, messaging a customer or supplier, a weekly review and "
            "reminders. Tell me one of these.", {})


def _compose_what_if(data: dict[str, Any], hi: bool) -> tuple[str, dict[str, Any]]:
    d = data["s1"]["data"]
    lang = "hi" if hi else "en"
    values = {"label": _v(f"s1.data.label.{lang}", "text"), "profit_now": _v("s1.data.current.monthly_profit", "money"),
              "profit_new": _v("s1.data.what_if.monthly_profit", "money"),
              "profit_delta": _v("s1.data.deltas.monthly_profit", "signed_money")}
    if d["deltas"].get("monthly_profit") == 0:
        del values["profit_new"], values["profit_delta"]
        text = ("“{{label}}” पर: महीने का मुनाफ़ा {{profit_now}} ही रहेगा।" if hi else
                "For “{{label}}”: monthly profit stays {{profit_now}}.")
    else:
        text = ("“{{label}}” पर: महीने का मुनाफ़ा अभी {{profit_now}} है, बदलाव के बाद {{profit_new}} हो सकता है "
                "({{profit_delta}})।" if hi else
                "For “{{label}}”: monthly profit is {{profit_now}} now and could be {{profit_new}} ({{profit_delta}}).")
    if d["what_if"].get("breakeven_units") is not None:
        values["be_new"] = _v("s1.data.what_if.breakeven_units", "count")
        text += " रोज़ कम से कम {{be_new}} बिक्री चाहिए होगी।" if hi else " You would need at least {{be_new}} sales a day."
    if d["deltas"].get("startup_total"):
        values["startup_new"] = _v("s1.data.what_if.startup_total", "money")
        text += " शुरू करने का ख़र्चा {{startup_new}} होगा।" if hi else " Starting cost would be {{startup_new}}."
    if "loan" in d:
        values |= {"principal": _v("s1.data.loan.principal_paise", "money"), "emi": _v("s1.data.loan.emi_paise", "money"),
                   "rate": _v("s1.data.loan.annual_rate_bp", "percent_bp"), "months": _v("s1.data.loan.months", "count")}
        text += (" {{principal}} के लोन की मासिक किस्त लगभग {{emi}} होगी ({{rate}} सालाना ब्याज और {{months}} महीने मानकर)।"
                 if hi else " A {{principal}} loan would cost about {{emi}} a month (assuming {{rate}} a year over "
                 "{{months}} months).")
        afford = d["loan"]["affordable"]
        text += ((" यह किस्त आपके अनुमानित मुनाफ़े में संभल सकती है।" if afford else
                  " यह किस्त आपके अनुमानित मुनाफ़े के मुकाबले भारी हो सकती है।") if hi else
                 (" That fits within the estimated profit." if afford else
                  " That may be heavy against the estimated profit."))
        if d.get("schemes", {}).get("count"):
            values["schemes"] = _v("s1.data.schemes.count", "count")
            text += (" {{schemes}} सरकारी योजनाएँ भी मेल खा सकती हैं।" if hi else
                     " {{schemes}} government schemes may also match.")
    if "s2" in data:
        approved = data["s2"]["data"].get("status") == "approved"
        text += ((" आपने बदलाव मंज़ूर किया, आपका प्लान अपडेट हो गया।" if approved else
                  " आपने बदलाव नहीं अपनाया, आपका प्लान वैसा ही है।") if hi else
                 (" You approved the change; your plan is updated." if approved else
                  " You kept your plan as it was."))
    text += (" ये अंक आपके प्लान से निकले अनुमान हैं; What-if में आप इन्हें बदल सकते हैं।" if hi else
             " These are estimates from your plan; you can edit them in the What-if.")
    return text, values


def _compose_ledger(data: dict[str, Any], hi: bool) -> tuple[str, dict[str, Any]]:
    d = data["s1"]["data"]
    if d.get("status") != "confirmed":
        return ("आपने एंट्री रद्द की, कुछ दर्ज नहीं हुआ।" if hi else "You discarded the entry; nothing was recorded."), {}
    values = {"sales": _v("s1.data.sales_paise", "money")}
    text = "एंट्री पक्की हो गई: बिक्री {{sales}}" if hi else "Entry confirmed: sales {{sales}}"
    if d.get("expenses_paise"):
        values["expenses"] = _v("s1.data.expenses_paise", "money")
        text += ", ख़र्चा {{expenses}}" if hi else ", expenses {{expenses}}"
    return text + ("।" if hi else "."), values


def _compose_schemes(data: dict[str, Any], hi: bool) -> tuple[str, dict[str, Any]]:
    d = data["s1"]["data"]
    if not d.get("count"):
        return ("अभी कोई योजना आपके प्लान से मेल नहीं खाती।" if hi else "No scheme matches your plan right now."), {}
    values = {"count": _v("s1.data.count", "count"), "names": _v("s1.data.names", "list")}
    text = ("आपके प्लान के हिसाब से {{count}} योजनाएँ मेल खा सकती हैं: {{names}}।" if hi else
            "{{count}} schemes may match your plan: {{names}}.")
    if not d.get("verified_all"):
        text += (" यह जानकारी अभी जाँची हुई नहीं है, आवेदन से पहले सरकारी पेज ज़रूर देखें।" if hi else
                 " This data is not verified yet; check the official page before applying.")
    if "handoff_done" in d:
        text += ((" आपने आवेदन का काम पूरा बताया।" if d["handoff_done"] else " आवेदन का काम अभी आपकी सूची में है।") if hi
                 else (" You marked the application done." if d["handoff_done"] else " The application is still on your list."))
    return text, values


def _compose_message(data: dict[str, Any], hi: bool) -> tuple[str, dict[str, Any]]:
    d = data["s1"]["data"]
    if d.get("sent_status") != "ready_to_send":
        return ("आपने यह संदेश नहीं भेजने का फ़ैसला किया।" if hi else "You decided not to send this message."), {}
    return ("{{name}} के लिए संदेश तैयार है। भेजने के लिए यह लिंक खोलें: {{link}}" if hi else
            "The message for {{name}} is ready. Open this link to send it: {{link}}",
            {"name": _v("s1.data.to_name", "text"), "link": _v("s1.data.link", "link")})


def _compose_review(data: dict[str, Any], hi: bool) -> tuple[str, dict[str, Any]]:
    values = {"days": _v("s1.data.days", "count"), "entry_days": _v("s1.data.entry_days", "count"),
              "sales": _v("s1.data.sales_paise", "money"), "expenses": _v("s1.data.expenses_paise", "money"),
              "green": _v("s2.data.counts.green", "count"), "red": _v("s2.data.counts.red", "count"),
              "thin": _v("s2.data.counts.insufficient_data", "count")}
    text = ("पिछले {{days}} दिनों में {{entry_days}} दिन की एंट्री है: बिक्री {{sales}}, ख़र्चा {{expenses}}। प्लान के टेस्ट: "
            "{{green}} ठीक, {{red}} पीछे, {{thin}} में अभी डेटा कम है।" if hi else
            "In the last {{days}} days you have entries on {{entry_days}} days: sales {{sales}}, expenses {{expenses}}. "
            "Plan tests: {{green}} on track, {{red}} behind, {{thin}} without enough data yet.")
    fc = data["s2"]["data"]["forecast"]
    if fc.get("enough_data"):
        values |= {"ahead": _v("s2.data.forecast.days_ahead", "count"), "low": _v("s2.data.forecast.low_paise", "money"),
                   "high": _v("s2.data.forecast.high_paise", "money")}
        text += (" अगले {{ahead}} दिनों की बिक्री का अंदाज़ा {{low}} से {{high}} है; यह सिर्फ़ अनुमान है।" if hi else
                 " Sales for the next {{ahead}} days may be {{low}} to {{high}}; this is only an estimate.")
    else:
        values["needs"] = _v("s2.data.forecast.needs_days", "count")
        text += (" अनुमान के लिए कम से कम {{needs}} दिन की एंट्री चाहिए।" if hi else
                 " An estimate needs entries on at least {{needs}} days.")
    return text, values


def _compose_reminder(data: dict[str, Any], hi: bool) -> tuple[str, dict[str, Any]]:
    return ("रिमाइंडर बन गया: “{{what}}”, तारीख़ {{due}}।" if hi else "Reminder saved: “{{what}}” on {{due}}.",
            {"what": _v("s1.data.text", "text"), "due": _v("s1.data.due_date", "text")})


def _compose_code(data: dict[str, Any], hi: bool) -> tuple[str, dict[str, Any]]:
    return ("Changed {{files}}. Tests {{tests}}. Review verdict: {{verdict}}.",
            {"files": _v("s1.data.files_changed", "list"), "tests": _v("s1.data.tests_result", "text"),
             "verdict": _v("s2.data.verdict", "text")})


def _compose_project(data: dict[str, Any], hi: bool) -> tuple[str, dict[str, Any]]:
    return ("Reviewed {{files}} files and found {{todos}} TODO notes.",
            {"files": _v("s1.data.files", "count"), "todos": _v("s1.data.todo_count", "count")})


COMPOSE = {"what_if": _compose_what_if, "record_ledger": _compose_ledger, "schemes": _compose_schemes,
           "draft_message": _compose_message, "weekly_review": _compose_review, "reminder": _compose_reminder,
           "code_task": _compose_code, "project_review": _compose_project, "unknown": _compose_unknown}
SYSTEM = {"Router": router, "Planner": planner, "Verifier": verifier, "Composer": composer, "Reader": reader}

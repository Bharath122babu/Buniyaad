"""Deterministic scripted policies for every agent of the roster: the offline provider.

They read exactly what a model would read (the system prompt names the agent; the brief, the transcript and
the per-turn state follow) and answer with real tool calls, which run through the registry like a model's:
validated, leased, approved, logged. So every flow works offline, end to end, through real devices.

What each policy can do is deliberately small and stated here, so nothing promises more than it does. Routing
itself is code (ff.runtime.router), so there is no Router policy.
- Orchestrator: splits the goal on "then" and runs one team lead per part, in order, passing summaries forward.
- Finance Lead / Financial Analyst: one `business.goal` with the brief's objective.
- Engineering Lead: Backend Builder then Security Reviewer for a change; Test Engineer for "run the tests"; the
  Security Reviewer alone for "review".
- Marketing Lead: the Market Researcher for research, the Content Writer for a draft, the Growth Planner for a
  plan, in the order the brief names them.
- Builders (Backend, Frontend, Full-stack): fix one kind of bug offline: an arithmetic operator that contradicts its function's name (add,
  sub, mul, div and synonyms); then shows the diff in the editor when it is available and runs the edited
  module's test file (`python -m pytest -q -p no:cacheprovider test_<module>.py`; the whole suite only when no
  test file matches) in its own terminal session `coder-<task id>`, so concurrent runs never share a shell.
- Test Engineer: the same targeted command (the file the brief names, else the whole suite) in `tester-<task id>`.
- Security Reviewer: judges the diff and the builder's test run; or lists operator bugs and files without tests.
- QA Tester with the computer tools granted: "open <app> and type <text>" (open, wait, click into the window, type, look; in a terminal
  it then presses Return, which waits for her yes on that exact line), and "take a screenshot" / "run
  <command> in the terminal" steps in the order the brief gives them.
- Operations Manager / QA Tester with a URL: open the URL in the brief, type "<field> with <value>" pairs, ask to
  press the submit button (her approval), or extract text through the Reader.
- Market Researcher / Compliance Advisor: one web.search, then the Reader over the snippets.
- Reader: sentences of the text that share words with the question, with exact quotes; flags injection.
- Verifier: fail on a failed result or a failed last test run; partial when approvals were left; else pass.
- Personal Assistant: the result's summary in plain words, plus what waits for her.
- Goal checker: off when the step shares no word with the goal, else warn. Chatter: the context's last line.
- Every other agent (designers, Optimizer, DevOps, Scribe, writers, planners, support): records its step on its
  goal board and returns a result that says plainly it was drafted offline from the brief.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable

from ff.agentsys.providers import ChatResult, ToolCall, estimate_tokens
from ff.devices.desktop.safety import is_terminal_app

from .prompts import FENCED_BRIEF_FIELDS, parse_fenced_json, parse_tagged_json, unfence

INJECTION = re.compile(r"ignore (all |any )?(previous|prior|above) instructions|disregard (your|the) (rules|instructions)|"
                       r"you are now|system prompt", re.IGNORECASE)
KEYWORDS: dict[str, tuple[str, ...]] = {
    "code": ("code", "bug", "fix ", ".py", ".js", ".ts", "function", "refactor", "unit test", "pytest",
             "the tests", "workspace", "repository", "project"),
    "browser": ("website", "web page", "webpage", "http://", "https://", "browse", "form on", "site ", "url",
                "portal", "fill the form", "fill the registration"),
    "computer": ("desktop", "screen", "window", "click", "open a terminal", "xterm", "application", "mouse",
                 "screenshot", "gedit"),
    "research": ("research", "search", "find out", "look up", "sources", "latest news", "what does the web"),
    "business": ("sale", "sold", "biki", "price", "stall", "scheme", "loan", "supplier", "customer", "ledger",
                 "profit", "thali", "tiffin", "message", "business", "shop", "week go", "reorder", "draft",
                 "subsidy", "pmegp", "mudra", "gas"),
}
#: An imperative verb at the start of a request decides its intent before keywords are counted.
LEADING = re.compile(r"^(?:(?P<research>research|search (?:for|the web)|look up|find out)|"
                     r"(?P<code>fix the (?:bug|code|test)|refactor|run the tests)|"
                     r"(?P<computer>take a screenshot|open (?:a |the )?(?:terminal|xterm|app))|"
                     r"(?P<browser>browse|go to https?://|visit https?://))\b", re.IGNORECASE)
LEADS = {"business": "Finance Lead", "code": "Engineering Lead", "computer": "Engineering Lead",
         "browser": "Operations Manager", "research": "Marketing Lead"}
NEEDS = {"business": ["business"], "code": ["files", "terminal"], "computer": ["desktop"], "browser": ["browser"],
         "research": ["web"]}
OPS = {"+": ("add", "sum", "plus", "total"), "-": ("sub", "subtract", "minus", "difference"),
       "*": ("mul", "multiply", "times", "product"), "/": ("div", "divide", "quotient")}


# ---- reading the conversation -------------------------------------------------------------------

def _body(content: Any) -> dict[str, Any]:
    if not isinstance(content, str):
        return {}
    try:
        value = json.loads(unfence(content))
    except ValueError:
        return {"ok": False, "error": content}
    return value if isinstance(value, dict) else {"ok": True, "result": value}


class Step:
    def __init__(self, name: str, args: dict[str, Any], body: dict[str, Any]):
        self.name, self.args, self.body = name, args, body

    @property
    def ok(self) -> bool:
        return bool(self.body.get("ok"))

    @property
    def result(self) -> dict[str, Any]:
        r = self.body.get("result")
        return r if isinstance(r, dict) else {}

    @property
    def error(self) -> str:
        return str(self.body.get("error") or "")


class Convo:
    def __init__(self, messages: list[dict[str, Any]], tools: set[str]):
        self.messages, self.tools = messages, tools
        self.agent = ""
        first = messages[0].get("content") if messages else ""
        if isinstance(first, str) and first.startswith("# Agent: "):
            self.agent = first.split("\n", 1)[0][len("# Agent: "):].strip()
        brief_msg = next((m["content"] for m in messages if m.get("role") == "user"
                          and isinstance(m.get("content"), str) and m["content"].startswith("<brief>")), "")
        self.brief = parse_tagged_json(brief_msg, "brief") or {} if brief_msg else {}
        for key in FENCED_BRIEF_FIELDS:   # the fenced data after the brief (the conductor's context, feedback)
            value = parse_fenced_json(brief_msg, key) if f"<{key}>" in brief_msg else None
            if value is not None:
                self.brief[key] = value
        self.state: dict[str, Any] = {}
        for m in reversed(messages):
            if m.get("role") == "user" and isinstance(m.get("content"), str) and m["content"].startswith("<state>"):
                self.state = parse_tagged_json(m["content"], "state") or {}
                break
        calls: dict[str, tuple[str, dict[str, Any]]] = {}
        self.steps: list[Step] = []
        for m in messages:
            if m.get("role") == "assistant":
                for c in m.get("tool_calls") or []:
                    calls[c["id"]] = (c["name"], c.get("arguments") or {})
            elif m.get("role") == "tool" and m.get("tool_call_id") in calls:
                name, args = calls[m["tool_call_id"]]
                self.steps.append(Step(name, args, _body(m.get("content"))))
        last_user = [m for m in messages if m.get("role") == "user" and isinstance(m.get("content"), str)
                     and not m["content"].startswith(("<brief>", "<state>"))]
        self.last_note = last_user[-1]["content"] if last_user else ""

    @property
    def objective(self) -> str:
        return str(self.brief.get("objective") or self.brief.get("request") or "")

    def done(self, name: str, **match: Any) -> list[Step]:
        return [s for s in self.steps if s.name == name and all(s.args.get(k) == v for k, v in match.items())]

    def last(self, name: str) -> Step | None:
        found = self.done(name)
        return found[-1] if found else None


def classify(text: str) -> dict[str, Any]:
    """The Router's intent from keywords; `X then Y` across two intents is multi."""
    parts = [p for p in re.split(r"\bthen\b|;", text, flags=re.IGNORECASE) if p.strip()]
    if len(parts) > 1:
        intents = [classify(p)["intent"] for p in parts]
        known = [i for i in intents if i in LEADS]
        if len(set(known)) > 1:
            needs = sorted({n for i in known for n in NEEDS[i]})
            return {"intent": "multi", "confidence": 0.8, "needs": needs}
    lower = f" {text.lower()} "
    lead = LEADING.match(text.strip())
    if lead:
        intent = next(k for k, v in lead.groupdict().items() if v)
        return {"intent": intent, "confidence": 0.85, "needs": NEEDS[intent]}
    hits = {k: sum(1 for w in words if w in lower) for k, words in KEYWORDS.items()}
    best = sorted(hits.items(), key=lambda kv: (-kv[1], kv[0]))
    if best[0][1] == 0:
        return {"intent": "business", "confidence": 0.3, "needs": [],
                "question": "What should I do: work on your shop's numbers, a website, the code in your folder, "
                            "or something on the screen?"}
    if len(best) > 1 and best[1][1] == best[0][1]:
        a, b = best[0][0], best[1][0]
        return {"intent": a, "confidence": 0.5, "needs": NEEDS[a],
                "question": f"Should I treat this as {a} work or {b} work?"}
    intent = best[0][0]
    return {"intent": intent, "confidence": 0.9 if best[0][1] >= 2 else 0.75, "needs": NEEDS[intent]}


# ---- the provider ---------------------------------------------------------------------------------

class ScriptedPolicies:
    """A ChatProvider whose answers come from the policies below; same messages, same answer."""

    name = "scripted"
    supports_images = False

    def model_for(self, tier: str) -> str:
        return f"scripted:{tier}"

    def complete(self, *, messages: list[dict[str, Any]], tools: list[dict[str, Any]], tier: str,
                 max_tokens: int, agent: str) -> ChatResult:
        convo = Convo(messages, {t["name"] for t in tools})
        result = respond(agent or convo.agent, convo)
        sent = json.dumps(messages, ensure_ascii=False, default=str)
        said = (result.content or "") + json.dumps([c.arguments for c in result.tool_calls], ensure_ascii=False)
        result.tokens_in, result.tokens_out = estimate_tokens(sent), estimate_tokens(said)
        return result


def _call(c: Convo, name: str, args: dict[str, Any]) -> ChatResult:
    seed = f"{c.agent}:{len(c.steps)}:{name}:{json.dumps(args, sort_keys=True)}"
    return ChatResult(content=None, tool_calls=[ToolCall(f"call_{hashlib.sha256(seed.encode()).hexdigest()[:12]}",
                                                         name, args)])


def _finish(obj: dict[str, Any]) -> ChatResult:
    return ChatResult(content=json.dumps(obj, ensure_ascii=False))


def respond(agent: str, c: Convo) -> ChatResult:
    if agent == "System Designer" and c.brief.get("station") == 1:
        if not re.search(r"\b(fix|repair|correct)\b.*\.py\b", c.objective, re.I):
            return _finish({"status":"partial","summary":"Custom builds need a configured model. Use /project stock UrbanThread for an offline starter."})
        return _finish({"status":"done","build_order":["Inspect the named Python file","Fix the arithmetic operator","Run its tests"],"summary":"Offline arithmetic repair demo only."})
    if agent == "Personal Agent":
        return _finish({"status":"partial","summary":"Open Forge Voice Drive → Personal Agent for a one-time local field request. Keep sign-in credentials out of chat. No fields shared."})
    from .loop import COMPACTION_TEMPLATE, FINAL_TURN
    if c.last_note == COMPACTION_TEMPLATE:
        done = "; ".join(f"{s.name} -> {'ok' if s.ok else 'error'}" for s in c.steps) or "nothing yet"
        return ChatResult(content=f"Brief: {c.objective[:300]}\nDone so far: {done}\nNext: continue the brief.")
    if c.last_note == FINAL_TURN:
        return _finish({"status": "partial", "summary": f"Stopped at the step limit after {len(c.steps)} tool calls."})
    return POLICIES.get(agent, worker)(c)


# ---- loop agents ----------------------------------------------------------------------------------

def planner(c: Convo) -> ChatResult:
    parts = [p.strip(" ,.") for p in re.split(r"\bthen\b|;", c.objective, flags=re.IGNORECASE) if p.strip(" ,.")]
    spawns = [s for s in c.done("task.spawn")]
    waits = [s for s in c.done("task.wait") if s.ok]
    if spawns and not spawns[-1].ok:
        return _finish({"status": "failed", "steps": [], "summary": f"a step could not start: {spawns[-1].error}"})
    if len(spawns) > len(waits):
        return _call(c, "task.wait", {"task_ids": [spawns[-1].result["task_id"]]})
    results = [w.result["results"][0] for w in waits]
    if results and results[-1].get("state") == "failed":
        return _finish({"status": "failed", "steps": _plan_steps(spawns, results),
                        "summary": f"step {len(results)} failed: {results[-1].get('reason') or results[-1].get('summary')}"})
    if len(spawns) < len(parts):
        part = parts[len(spawns)]
        intent = classify(part)["intent"]
        lead = LEADS.get(intent, "Finance Lead")
        facts = ""
        if results:
            facts = (f" Facts from the previous step ({results[-1].get('ref')}): "
                     f"{str(results[-1].get('summary', ''))[:600]}")
        return _call(c, "task.spawn", {"agent": lead, "budget_share": 0.45, "brief": {
            "objective": part[0].upper() + part[1:] + "." + facts,
            "output_format": "one JSON object as your role describes",
            "boundaries": "only this step of the plan", "done_when": "this step is done or waits for her"}})
    waiting = any(r.get("status") == "partial" for r in results)
    return _finish({"status": "partial" if waiting else "done", "steps": _plan_steps(spawns, results),
                    "result_refs": [r.get("ref") for r in results if r.get("ref")],
                    "summary": " Then: ".join(str(r.get("summary", ""))[:300] for r in results)})


def _plan_steps(spawns: list[Step], results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"n": i + 1, "agent": s.args.get("agent"), "task_id": s.result.get("task_id"),
             "state": results[i].get("state") if i < len(results) else "running",
             "summary": str(results[i].get("summary", ""))[:300] if i < len(results) else ""}
            for i, s in enumerate(spawns)]


def verifier(c: Convo) -> ChatResult:
    ctx = c.brief.get("context") or {}
    result = ctx.get("result") or {}
    evidence = ctx.get("evidence") or []
    reasons, missing = [], []
    status = str(result.get("status", "")).lower()
    if ctx.get("state") == "failed" or status == "failed":
        return _finish({"verdict": "fail", "reasons": [f"the pod reported failure: {ctx.get('reason') or result.get('summary')}"],
                        "missing": ["the request"]})
    runs = [e for e in evidence if e.get("tool") in ("terminal.run", "tests.run") and e.get("ok")]
    if runs and runs[-1].get("exit_code") not in (0, None):
        return _finish({"verdict": "fail", "reasons": [f"the last test run exited with {runs[-1].get('exit_code')}"],
                        "missing": ["passing tests"]})
    ok_calls = [e for e in evidence if e.get("ok")]
    if not ok_calls and evidence:
        return _finish({"verdict": "fail", "reasons": ["no tool call succeeded"], "missing": ["evidence"]})
    reasons += [f"{e['tool']} ok" for e in ok_calls[-4:]]
    if ctx.get("pending_approvals") or status in ("partial", "blocked"):
        missing.append("a step waits for her yes")
        return _finish({"verdict": "partial", "reasons": reasons or ["work done so far is backed by tool results"],
                        "missing": missing})
    if result.get("verified") is False:
        return _finish({"verdict": "partial", "reasons": reasons + ["the agent could not verify on the screen"],
                        "missing": ["a check of the result on the screen"]})
    return _finish({"verdict": "pass", "reasons": reasons or ["the result needed no tool calls"], "missing": []})


def composer(c: Convo) -> ChatResult:
    ctx = c.brief.get("context") or {}
    result = ctx.get("result") or {}
    verdict = (ctx.get("verdict") or {}).get("verdict")
    pending = ctx.get("pending_approvals") or []
    summary = str(result.get("answer") or result.get("summary") or "").strip()
    if ctx.get("state") == "failed" or verdict == "fail":
        why = ctx.get("reason") or "; ".join((ctx.get("verdict") or {}).get("reasons") or []) or summary
        text = f"This did not work: {why}".strip()
    else:
        text = summary or "Done."
    steps = [f"Decide in the inbox: {p['title']}" for p in pending]
    if pending:
        text += f" {len(pending)} step(s) wait for your yes in the inbox."
    return _finish({"answer": text[:1500], "next_steps": steps})


# ---- business --------------------------------------------------------------------------------------

def business_lead(c: Convo) -> ChatResult:
    step = c.last("business.goal")
    if step is None:
        return _call(c, "business.goal", {"text": c.objective[:2000]})
    if not step.ok:
        return _finish({"status": "failed", "summary": step.error[:500]})
    r = step.result
    status = {"done": "done", "waiting": "partial"}.get(r.get("status"), "failed")
    return _finish({"status": status, "goal_id": r.get("goal_id"), "goal_status": r.get("status"),
                    "answer": r.get("answer"), "approvals": r.get("approvals", []),
                    "summary": (r.get("answer") or r.get("error") or
                                f"the business agents are waiting for you ({len(r.get('approvals', []))} item(s))")[:600]})


# ---- code --------------------------------------------------------------------------------------------

def _files(c: Convo) -> list[str]:
    g = c.last("fs.glob")
    return list(g.result.get("files", [])) if g and g.ok else []


def _named_file(text: str, files: list[str]) -> str | None:
    for word in re.findall(r"[\w./-]+\.\w{1,4}\b", text):
        for f in files:
            if f == word or f.endswith("/" + word):
                return f
    return None


def code_lead(c: Convo) -> ChatResult:
    if c.last("fs.glob") is None:
        return _call(c, "fs.glob", {"pattern": "*"})
    files = _files(c)
    obj = c.objective
    lower = obj.lower()
    if re.search(r"\breview\b", lower) and "fix" not in lower:
        plan = ["Security Reviewer"]
    elif re.search(r"\b(run|check)\b.*\btests?\b", lower) and "fix" not in lower:
        plan = ["Test Engineer"]
    else:
        plan = ["Backend Builder", "Security Reviewer"]
    spawns, waits = c.done("task.spawn"), [s for s in c.done("task.wait") if s.ok]
    if spawns and not spawns[-1].ok:
        return _finish({"status": "failed", "summary": f"could not delegate: {spawns[-1].error}"})
    if len(spawns) > len(waits):
        return _call(c, "task.wait", {"task_ids": [spawns[-1].result["task_id"]]})
    results = [w.result["results"][0] for w in waits]
    if results and (results[-1].get("state") == "failed" or results[-1].get("status") == "failed"):
        return _finish({"status": "failed", "result_refs": [r.get("ref") for r in results if r.get("ref")],
                        "summary": f"{results[-1].get('agent')} failed: "
                                   f"{results[-1].get('summary') or results[-1].get('reason')}"})
    if len(spawns) < len(plan):
        who = plan[len(spawns)]
        listing = ", ".join(files[:40]) or "(empty)"
        if who == "Security Reviewer" and results:
            prev = results[-1]
            brief = {"objective": f"Review the change made for this request: {obj}. The builder's result is "
                                  f"{prev.get('ref')} ({str(prev.get('summary', ''))[:400]}).",
                     "output_format": "JSON: verdict, notes, tests_seen, summary",
                     "boundaries": "read only; judge the diff and the Coder's test run", "done_when": "you have a verdict"}
        else:
            brief = {"objective": f"{obj} (files in the workspace: {listing})",
                     "output_format": "JSON: status, changed_files, tests{command, exit_code, summary}, summary",
                     "boundaries": "change only what the request needs; do not edit tests; install nothing",
                     "done_when": "the project's tests pass after the change, or you can say why not"}
        return _call(c, "task.spawn", {"agent": who, "brief": brief, "budget_share": 0.5})
    out: dict[str, Any] = {"status": "done", "result_refs": [r.get("ref") for r in results if r.get("ref")]}
    for r in results:
        if r.get("status") == "partial":
            out["status"] = "partial"
    out["summary"] = " ".join(f"{r.get('agent')}: {str(r.get('summary', ''))[:400]}" for r in results)
    return _finish(out)


def _source(step: Step | None) -> str:
    """The file text from an fs.read result (its lines are 'N: text')."""
    if step is None or not step.ok:
        return ""
    lines = []
    for line in str(step.result.get("content", "")).split("\n"):
        m = re.match(r"^\s*\d+: ?(.*)$", line)
        if m:
            lines.append(m.group(1))
    return "\n".join(lines)


def operator_fix(source: str) -> tuple[str, str, str] | None:
    """(old line, new line, function) for an arithmetic operator that contradicts its function's name."""
    lines = source.split("\n")
    for i, line in enumerate(lines):
        m = re.match(r"^\s*def\s+([A-Za-z_]\w*)\s*\(\s*(\w+)\s*,\s*(\w+)", line)
        if not m:
            continue
        name, a, b = m.group(1).lower(), m.group(2), m.group(3)
        want = next((op for op, words in OPS.items() if any(name == w or name.startswith(w + "_")
                                                             or name.endswith("_" + w) for w in words)), None)
        if want is None:
            continue
        for body in lines[i + 1:i + 6]:
            r = re.match(rf"^(\s*return\s+){re.escape(a)}\s*([+\-*/])\s*{re.escape(b)}\s*$", body)
            if r and r.group(2) != want:
                return body, f"{r.group(1)}{a} {want} {b}", m.group(1)
            if body.strip().startswith("def "):
                break
    return None


def _session(c: Convo) -> str | None:
    opened = c.last("terminal.open")
    if opened and opened.ok:
        return str(opened.result.get("session"))
    listed = c.last("terminal.list")
    if listed and listed.ok:
        alive = [s for s in listed.result.get("sessions", []) if s.get("alive")]
        main = [s for s in alive if s.get("name") == "main"]
        if main or alive:
            return str((main or alive)[0]["session"])
    return None


#: Every scripted test run: quiet, and no .pytest_cache written, so two runs in one workspace do not race on it.
PYTEST = "python -m pytest -q -p no:cacheprovider"


def matching_test_file(path: str | None, files: list[str]) -> str | None:
    """The test file of a module (test_<name>.py or <name>_test.py, in its folder or a tests folder), or the
    path itself when it is a test file; None when there is none."""
    if not path:
        return None
    name = path.split("/")[-1]
    if name.startswith("test_") or name.endswith("_test.py"):
        return path if path in files else None
    stem = name.rsplit(".", 1)[0]
    wanted = {f"test_{stem}.py", f"{stem}_test.py"}
    folder = path.rsplit("/", 1)[0] + "/" if "/" in path else ""
    found = [f for f in files if f.split("/")[-1] in wanted]
    found.sort(key=lambda f: (not f.startswith(folder) or f.count("/") != path.count("/"), f))
    return found[0] if found else None


def targeted_test_command(path: str | None, files: list[str]) -> str:
    """Run only the tests of the module the task is about, so concurrent code runs do not run (and break) each
    other's whole suite; the whole suite only when no test file matches."""
    test = matching_test_file(path, files)
    return f"{PYTEST} {test}" if test else PYTEST


def _run_tests(c: Convo, command: str, role: str) -> ChatResult | None:
    """The next call to get the tests run in this task's own session ("<role>-<task id>"), or None when they ran
    (or were refused)."""
    runs = c.done("terminal.run", command=command)
    lost = bool(runs) and not runs[-1].ok and "no terminal session" in runs[-1].error
    if runs and not (lost and len(runs) < 2):   # it ran (or was refused); a session lost to a restart: once more
        return None
    name = f"{role}-{c.state.get('task_id') or 'task'}"[:40]
    opened = [st for st in c.done("terminal.open") if st.args.get("name") == name]
    if not opened or (lost and len(opened) <= len(runs)):
        return _call(c, "terminal.open", {"name": name})
    if not opened[-1].ok:
        return None
    session = str(opened[-1].result.get("session"))
    return _call(c, "terminal.run", {"session": session, "command": command, "timeout": 120})


def _tests_summary(step: Step | None) -> dict[str, Any] | None:
    if step is None:
        return None
    if not step.ok:
        return {"command": step.args.get("command"), "exit_code": None, "summary": step.error[:300]}
    out = str(step.result.get("output", ""))
    last = [ln for ln in out.strip().split("\n") if ln.strip()][-1:] or [""]
    return {"command": step.args.get("command"), "exit_code": step.result.get("exit_code"), "summary": last[0][:300]}


def coder(c: Convo) -> ChatResult:
    if c.last("fs.glob") is None:
        return _call(c, "fs.glob", {"pattern": "*.py"})
    files = _files(c)
    tests = [f for f in files if f.split("/")[-1].startswith("test_") or f.endswith("_test.py")]
    target = _named_file(c.objective, files) or next((f for f in files if f not in tests), None)
    if target is None:
        return _finish({"status": "failed", "changed_files": [], "summary": "no source file found in the workspace"})
    read = [s for s in c.done("fs.read", path=target) if s.ok]
    if not read:
        return _call(c, "fs.read", {"path": target})
    if tests and not c.done("fs.read", path=tests[0]):
        return _call(c, "fs.read", {"path": tests[0]})
    edit = c.last("fs.edit")
    if edit is None:
        fix = operator_fix(_source(read[-1]))
        if fix is None:
            return _finish({"status": "failed", "changed_files": [],
                            "summary": f"I found no bug in {target} that the offline Coder can fix (it fixes an "
                                       "arithmetic operator that contradicts its function's name)."})
        old, new, _ = fix
        return _call(c, "fs.edit", {"path": target, "old_string": old, "new_string": new})
    if not edit.ok:
        return _finish({"status": "failed", "changed_files": [], "summary": f"the edit failed: {edit.error[:300]}"})
    if "editor.diff" in c.tools and c.last("editor.diff") is None:
        return _call(c, "editor.diff", {"path": target})
    if tests and not c.brief.get("station"):
        nxt = _run_tests(c, targeted_test_command(target, files), "coder")
        if nxt is not None:
            return nxt
    run = _tests_summary(c.last("terminal.run"))
    what = f"{target}: replaced {edit.args['old_string'].strip()!r} with {edit.args['new_string'].strip()!r}"
    if run is None:
        return _finish({"status": "done", "changed_files": [target], "summary": f"{what}; no tests were found."})
    if run["exit_code"] is None:
        return _finish({"status": "partial", "changed_files": [target], "tests": run,
                        "summary": f"{what}; the tests did not run: {run['summary']}"})
    status = "done" if run["exit_code"] == 0 else "failed"
    return _finish({"status": status, "changed_files": [target], "tests": run,
                    "summary": f"{what}; {run['command']} exited {run['exit_code']} ({run['summary']})."})


def tester(c: Convo) -> ChatResult:
    if c.last("fs.glob") is None:
        return _call(c, "fs.glob", {"pattern": "*.py"})
    files = _files(c)
    nxt = _run_tests(c, targeted_test_command(_named_file(c.objective, files), files), "tester")
    if nxt is not None:
        return nxt
    run = _tests_summary(c.last("terminal.run")) or {"command": None, "exit_code": None, "summary": "no session"}
    text = run["summary"] or ""
    passed = int(m.group(1)) if (m := re.search(r"(\d+) passed", text)) else 0
    failed = int(m.group(1)) if (m := re.search(r"(\d+) failed", text)) else 0
    status = "partial" if run["exit_code"] is None else "done"
    return _finish({"status": status, "command": run["command"], "exit_code": run["exit_code"], "passed": passed,
                    "failed": failed, "failures": [], "summary": text or "the tests did not run"})


def code_reviewer(c: Convo) -> ChatResult:
    if c.last("code.diff") is None:
        return _call(c, "code.diff", {})
    ref = re.search(r"bb:result/[\w-]+@\d+", c.objective)
    if ref and c.last("board.read") is None:
        return _call(c, "board.read", {"ref": ref.group(0)})
    diff = c.last("code.diff")
    coder_result = (c.last("board.read").result.get("value") if c.last("board.read") and c.last("board.read").ok
                    else {}) or {}
    tests = coder_result.get("tests") if isinstance(coder_result, dict) else None
    notes = []
    if not (diff and diff.ok and diff.result.get("files")):
        notes.append("no change was made in this run")
    if not tests or tests.get("exit_code") != 0:
        notes.append("there is no passing test run after the change")
    verdict = "changes_requested" if notes else "approve"
    files = [f["path"] for f in (diff.result.get("files", []) if diff and diff.ok else [])]
    return _finish({"verdict": verdict, "notes": notes, "tests_seen": tests or {},
                    "summary": ("The change in " + ", ".join(files) + " is minimal and the tests pass."
                                if verdict == "approve" else "Changes requested: " + "; ".join(notes))})


def project_reviewer(c: Convo) -> ChatResult:
    if c.last("fs.glob") is None:
        return _call(c, "fs.glob", {"pattern": "*.py"})
    files = _files(c)[:8]
    unread = [f for f in files if not c.done("fs.read", path=f)]
    if unread:
        return _call(c, "fs.read", {"path": unread[0]})
    findings = []
    tests = [f for f in files if f.split("/")[-1].startswith("test_")]
    for f in files:
        fix = operator_fix(_source(c.done("fs.read", path=f)[-1]))
        if fix:
            findings.append({"path": f, "line": None, "severity": "bug",
                             "note": f"{fix[2]}() uses {fix[0].strip()!r}; its name says {fix[1].strip()!r}"})
    if not tests:
        findings.append({"path": ".", "line": None, "severity": "test", "note": "the project has no tests"})
    return _finish({"findings": findings, "summary": f"Read {len(files)} file(s); {len(findings)} finding(s)."})


# ---- computer -----------------------------------------------------------------------------------------

APP_WORDS = {"terminal": "xterm", "xterm": "xterm", "editor": "gedit", "text editor": "gedit", "browser": "firefox"}


def _desktop_plan(objective: str) -> list[tuple[str, str]]:
    """Ordered steps from the brief: ("open", app), ("type", text), ("shot", ""), ("cmd", command)."""
    steps: list[tuple[int, str, str]] = []
    lower = objective.lower()
    m = re.search(r"\bopen (?:a |an |the )?([a-z][\w ]{1,20}?)(?= and | then |,|\.|$)", lower)
    if m:
        word = m.group(1).strip()
        steps.append((m.start(), "open", APP_WORDS.get(word, word.split()[0])))
    t = re.search(r"\btype ['\"]?(.+?)['\"]?(?= and | then |,|$)", objective, flags=re.IGNORECASE)
    if t:
        steps.append((t.start(), "type", t.group(1).strip()))
    for s in re.finditer(r"\bscreenshot\b|\blook at the screen\b", lower):
        steps.append((s.start(), "shot", ""))
    r = re.search(r"\brun ['\"`]?(git status|git diff|ls|pwd)['\"`]?", lower)
    if r:
        steps.append((r.start(), "cmd", r.group(1)))
    steps.sort()
    return [(k, v) for _, k, v in steps] or [("shot", "")]


def _desktop_calls(plan: list[tuple[str, str]]) -> list[tuple[str, dict[str, Any]]]:
    """The concrete calls for a plan, in order; a terminal.run's session is filled in when it is called."""
    calls: list[tuple[str, dict[str, Any]]] = []
    opened = next((v for k, v in plan if k == "open"), None)
    if plan[0][0] != "cmd":
        calls.append(("computer.screenshot", {}))
    for i, (kind, value) in enumerate(plan):
        nxt = plan[i + 1][0] if i + 1 < len(plan) else None
        if kind == "open":
            calls += [("computer.open_app", {"name": value}), ("computer.wait", {"seconds": 1.5}),
                      ("computer.click", {"coordinate": [60, 60]})]
        elif kind == "type":
            calls.append(("computer.type", {"text": value}))
            if opened is not None and is_terminal_app(opened):
                # Return runs the line in a terminal: the actor asks her first, showing the exact text.
                calls.append(("computer.key", {"keys": "Return"}))
            calls.append(("computer.screenshot", {}))
        elif kind == "shot":
            if i > 0:
                calls.append(("computer.screenshot", {}))
            if nxt == "cmd":
                calls.append(("computer.wait", {"seconds": 0.8}))   # keep the screen while the command runs
        elif kind == "cmd":
            calls += [("terminal.list", {}), ("terminal.run", {"command": value, "timeout": 30})]
    return calls


def desktop_operator(c: Convo) -> ChatResult:
    plan = _desktop_plan(c.objective)
    expected = _desktop_calls(plan)
    for step, (name, _) in zip(c.steps, expected, strict=False):
        if step.name != name:
            break
        if not step.ok:
            rejected = step.body.get("status") == "rejected"
            paused = "paused" in step.error.lower() or "stopped" in step.error.lower()
            return _finish({"status": "blocked" if rejected or paused else "failed", "verified": False,
                            "evidence": [f"{name}: {step.error[:200]}"], "steps": len(c.steps),
                            "summary": f"{name} did not run: {step.error[:300]}"})
    if len(c.steps) < len(expected):
        name, args = expected[len(c.steps)]
        if name == "terminal.run":
            session = _session(c)
            if session is None:
                return _finish({"status": "failed", "verified": False, "evidence": [], "steps": len(c.steps),
                                "summary": "no terminal session is open"})
            args = {"session": session, **args}
        return _call(c, name, args)
    last_obs = next((s.result for s in reversed(c.steps) if s.name.startswith("computer.") and s.ok), {})
    title = str((last_obs.get("active_window") or {}).get("title", ""))
    mode = last_obs.get("mode")
    evidence = [f"mode {mode}", f"active window {title!r}"]
    verified = True
    opened = next((v for k, v in plan if k == "open"), None)
    typed = c.last("computer.type")
    if typed is not None:
        changed = bool(typed.result.get("changed"))
        evidence.append("the screen changed after typing" if changed else "the screen did not change after typing")
        first = c.done("computer.screenshot")[0].result.get("active_window") or {} if c.done("computer.screenshot") else {}
        after = last_obs.get("active_window") or {}
        new_window = bool(after.get("title")) and (after.get("id"), after.get("title")) != (first.get("id"), first.get("title"))
        if opened and mode != "dry_run":
            evidence.append(f"a new window ({after.get('title')!r}) became active after opening {opened}" if new_window
                            else f"no new window became active after opening {opened}")
        verified = changed and (mode == "dry_run" or opened is None or new_window)
    for k, v in plan:
        if k == "cmd":
            run = c.done("terminal.run", command=v)
            if run:
                evidence.append(f"{v} exited {run[-1].result.get('exit_code')}")
    note = " (dry run: nothing real was touched)" if mode == "dry_run" else ""
    return _finish({"status": "done", "verified": verified, "evidence": evidence, "steps": len(c.steps),
                    "summary": f"Did: {', '.join(k + (' ' + v if v else '') for k, v in plan)}{note}. "
                               f"Active window: {title or 'none'}."})


def _url(text: str) -> str | None:
    m = re.search(r"https?://[^\s,)\"']+", text)
    return m.group(0).rstrip(".") if m else None


def _fields(text: str) -> list[tuple[str, str]]:
    """("Email", "a@b.in") pairs from 'fill Email with a@b.in and Business name with "X Y"'."""
    out = []
    for m in re.finditer(r"(?:fill |, |and |set )?([A-Z][\w ]{1,30}?) (?:field )?(?:with|as|=) "
                         r"(\"[^\"]+\"|'[^']+'|[^\s,]+)", text):
        out.append((m.group(1).strip(), m.group(2).strip("\"'").rstrip(".")))
    return out


def _ref_for(state_text: str, label: str, kinds: tuple[str, ...]) -> str | None:
    words = [w for w in label.lower().split() if len(w) > 2]
    for line in state_text.split("\n"):
        m = re.match(r"^\*?(?:\(iframe \w+\) )?\[ref=(e\d+)\] (\w+)(?: \"([^\"]*)\")?", line.strip())
        if not m or m.group(2) not in kinds:
            continue
        name = (m.group(3) or "").lower()
        if words and all(w in name for w in words):
            return m.group(1)
    return None


def _submit_ref(state_text: str) -> tuple[str, str] | None:
    for line in state_text.split("\n"):
        m = re.match(r"^\*?\[ref=(e\d+)\] button \"([^\"]*)\"", line.strip())
        if m and re.search(r"register|submit|send|sign up|apply|continue", m.group(2), re.IGNORECASE):
            return m.group(1), m.group(2)
    return None


def navigator(c: Convo) -> ChatResult:
    url = _url(c.objective)
    nav = c.last("browser.navigate")
    if nav is None:
        if url is None:
            return _finish({"status": "failed", "summary": "the brief names no address to open"})
        return _call(c, "browser.navigate", {"url": url})
    if not nav.ok:
        return _finish({"status": "blocked" if "domain" in nav.error or "allowed" in nav.error else "failed",
                        "url": url, "summary": nav.error[:400]})
    state = next((s.result.get("state_text", "") for s in reversed(c.steps) if s.ok and "state_text" in s.result), "")
    filled = []
    for label, value in _fields(c.objective):
        done = [s for s in c.done("browser.type") if s.args.get("text") == value]
        if done:
            if done[-1].ok:
                filled.append({"ref": done[-1].args["ref"], "field": label, "value": value})
            continue
        ref = _ref_for(state, label, ("textbox", "searchbox", "combobox"))
        if ref is None:
            continue
        return _call(c, "browser.type", {"ref": ref, "element": f"{label} field", "text": value})
    if re.search(r"\b(fill|form|register|submit)\b", c.objective, re.IGNORECASE):
        sub = _submit_ref(state)
        click = c.last("browser.click")
        if sub and click is None:
            return _call(c, "browser.click", {"ref": sub[0], "element": f"{sub[1]} button"})
        if click is not None and not click.ok:
            return _finish({"status": "partial", "url": url, "filled": filled,
                            "waiting_for_her": [f"{sub[1] if sub else 'submit'} button"],
                            "summary": f"Filled {len(filled)} field(s) as a draft; the {sub[1] if sub else 'submit'} "
                                       f"button was not pressed ({click.error[:120]})."})
        if click is not None and click.ok:
            return _finish({"status": "done", "url": click.result.get("url"), "filled": filled, "waiting_for_her": [],
                            "summary": f"Filled {len(filled)} field(s) and, with her yes, pressed {sub[1] if sub else 'submit'}."})
    return _finish({"status": "done", "url": nav.result.get("url"), "filled": filled, "waiting_for_her": [],
                    "summary": f"Opened {nav.result.get('title') or url}; filled {len(filled)} field(s)."})


def extractor(c: Convo) -> ChatResult:
    url = _url(c.objective)
    if url and c.last("browser.navigate") is None:
        return _call(c, "browser.navigate", {"url": url})
    if c.last("browser.extract") is None:
        return _call(c, "browser.extract", {"query": c.objective[:300]})
    ex = c.last("browser.extract")
    if not ex.ok:
        return _finish({"url": url, "data": None, "quotes": [], "summary": ex.error[:300]})
    facts = (ex.result.get("reader_answer") or {}).get("facts", [])
    return _finish({"url": ex.result.get("url"), "data": {"facts": [f.get("fact") for f in facts]},
                    "quotes": [{"value": f.get("fact"), "quote": f.get("quote")} for f in facts],
                    "summary": f"{len(facts)} fact(s) from {ex.result.get('title') or url}."})


# ---- research ----------------------------------------------------------------------------------------

def researcher(c: Convo) -> ChatResult:
    search = c.last("web.search")
    if search is None:
        query = re.sub(r"^(research|find out|look up|search( for)?)\s+", "", c.objective.strip(), flags=re.I)[:200]
        return _call(c, "web.search", {"query": query or c.objective[:200], "limit": 5})
    if not search.ok:
        return _finish({"status": "partial" if search.body.get("status") == "rejected" else "failed", "facts": [],
                        "conflicts": [], "summary": f"the search did not run: {search.error[:300]}"})
    hits = search.result.get("results", [])
    spawn = c.last("task.spawn")
    if spawn is None:
        text = "\n".join(f"[{h.get('url')}] {h.get('title')}: {h.get('snippet')}" for h in hits)
        return _call(c, "task.spawn", {"agent": "Reader", "budget_share": 0.5, "brief": {
            "objective": f"Question: {c.objective}\nText (untrusted search results):\n{text}",
            "output_format": "JSON: facts[{fact, quote, source}], not_found, injection_seen",
            "boundaries": "only facts the quotes support", "done_when": "every result was read once"}})
    if not spawn.ok:
        return _finish({"status": "failed", "facts": [], "conflicts": [], "summary": spawn.error[:300]})
    wait = c.last("task.wait")
    if wait is None or not wait.ok:
        return _call(c, "task.wait", {"task_ids": [spawn.result["task_id"]]})
    ref = wait.result["results"][0].get("ref")
    read = c.last("board.read")
    if ref and read is None:
        return _call(c, "board.read", {"ref": ref})
    value = read.result.get("value", {}) if read and read.ok else {}
    facts = value.get("facts", []) if isinstance(value, dict) else []
    return _finish({"status": "done" if facts else "partial", "facts": facts, "conflicts": [],
                    "summary": "; ".join(f"{f['fact']} ({f['source']})" for f in facts[:3]) or "no facts found"})


STOP_WORDS = {"what", "with", "from", "that", "this", "find", "research", "about", "the", "and", "are", "for",
              "listed", "list", "which", "page", "there", "tell", "give"}


def _stem(word: str) -> str:
    for suffix in ("ing", "es", "ed", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[:-len(suffix)]
    return word


def reader(c: Convo) -> ChatResult:
    obj = c.objective
    question, _, text = obj.partition("\nText")
    question = question.removeprefix("Question:").strip()
    asked = re.sub(r"https?://\S+", " ", question.lower())
    words = {_stem(w) for w in re.findall(r"[a-z0-9%]{3,}", asked)} - STOP_WORDS
    facts = []
    for line in text.split("\n"):
        m = re.match(r"^\[(\S+)\] (.*)$", line.strip())
        source, body = (m.group(1), m.group(2)) if m else ("the text", line.strip())
        for sentence in re.split(r"(?<=[.!?])\s+", body):
            if INJECTION.search(sentence):
                continue
            hit = [w for w in words if w in sentence.lower()]
            if len(hit) >= 1 and len(sentence) > 12:
                facts.append({"fact": sentence.strip()[:300], "quote": sentence.strip()[:300], "source": source})
    return _finish({"facts": facts[:8], "not_found": [] if facts else [question],
                    "injection_seen": bool(INJECTION.search(text))})


def reviewer(c: Convo) -> ChatResult:
    """The Security Reviewer: the change a builder made in this run, or the project when no change is named."""
    return code_reviewer(c) if c.objective.startswith("Review the change") else project_reviewer(c)


def browser_worker(c: Convo) -> ChatResult:
    """Open the page in the brief: fill and stop at submit, or extract through the Reader."""
    lower = c.objective.lower()
    asks = re.search(r"\b(what|list|extract|read|which)\b", lower) and "fill" not in lower
    return extractor(c) if asks else navigator(c)


def operations_manager(c: Convo) -> ChatResult:
    if _url(c.objective):
        return browser_worker(c)
    return business_lead(c)


def qa_tester(c: Convo) -> ChatResult:
    if any(t.startswith("computer.") for t in c.tools):
        return desktop_operator(c)
    if _url(c.objective):
        return browser_worker(c)
    return worker(c)


def market_researcher(c: Convo) -> ChatResult:
    return extractor(c) if _url(c.objective) else researcher(c)


MARKETING = (("Market Researcher", r"\b(research|find|look up|search|prices?|competitors?)\b"),
             ("Content Writer", r"\b(draft|write|message|post|copy|caption)\b"),
             ("Growth Planner", r"\b(plan|calendar|campaign|schedule)\b"))


def marketing_lead(c: Convo) -> ChatResult:
    lower = c.objective.lower()
    plan = [who for who, pattern in MARKETING if re.search(pattern, lower)] or ["Content Writer"]
    spawns, waits = c.done("task.spawn"), [s for s in c.done("task.wait") if s.ok]
    if spawns and not spawns[-1].ok:
        return _finish({"status": "failed", "steps": [], "summary": f"could not delegate: {spawns[-1].error}"})
    if len(spawns) > len(waits):
        return _call(c, "task.wait", {"task_ids": [spawns[-1].result["task_id"]]})
    results = [w.result["results"][0] for w in waits]
    if results and results[-1].get("state") == "failed":
        return _finish({"status": "failed", "steps": _plan_steps(spawns, results),
                        "summary": f"{results[-1].get('agent')} failed: {results[-1].get('reason') or results[-1].get('summary')}"})
    if len(spawns) < len(plan):
        facts = f" Facts so far: {str(results[-1].get('summary', ''))[:600]}" if results else ""
        return _call(c, "task.spawn", {"agent": plan[len(spawns)], "budget_share": 0.6, "brief": {
            "objective": c.objective + facts, "output_format": "one JSON object as your role describes",
            "boundaries": "facts with sources only; nothing is posted or sent", "done_when": "your part is done"}})
    return _finish({"status": "partial" if any(r.get("status") == "partial" for r in results) else "done",
                    "steps": _plan_steps(spawns, results), "result_refs": [r.get("ref") for r in results if r.get("ref")],
                    "summary": " Then: ".join(str(r.get("summary", ""))[:300] for r in results)})


def worker(c: Convo) -> ChatResult:
    """Agents whose work needs a real model: record the step on the goal board, then say plainly what this
    offline result is (nothing is invented)."""
    goal = c.last("comms.update_goal")
    if goal is None and "comms.update_goal" in c.tools:
        return _call(c, "comms.update_goal", {"step": c.objective[:300] or "reading the brief"})
    drift = goal.result.get("drift") if goal is not None and goal.ok else None
    return _finish({"status": "done", "offline": True, "drift": drift,
                    "summary": f"{c.agent} (offline policy) read the brief: {c.objective[:200]}"})


def goal_checker(c: Convo) -> ChatResult:
    from .textsim import overlap, words
    body = next((m["content"] for m in c.messages if m.get("role") == "user"), "")
    try:
        data = json.loads(body)
    except ValueError:
        data = {}
    step = str(data.get("step", ""))
    score = overlap(str(data.get("goal", "")), step)
    off = score == 0 and len(words(step)) >= 3
    return _finish({"drift": "off" if off else "warn", "why": f"word overlap {score:.2f}"})


def chatter(c: Convo) -> ChatResult:
    body = next((m["content"] for m in reversed(c.messages) if m.get("role") == "user"), "")
    m = re.search(r"<context>(.*)</context>", body, re.DOTALL)
    try:
        ctx = json.loads(m.group(1)) if m else {}
    except ValueError:
        ctx = {}
    goal = (ctx.get("goal") or {}).get("text")
    line = ctx.get("last_line") or (f"working on: {goal}" if goal else "free right now")
    return _finish({"reply": f"{ctx.get('agent', 'I')}: {line}"[:300]})


POLICIES: dict[str, Callable[[Convo], ChatResult]] = {
    "Orchestrator": planner, "Verifier": verifier, "Personal Assistant": composer,
    "Finance Lead": business_lead, "Financial Analyst": business_lead, "Engineering Lead": code_lead,
    "Backend Builder": coder, "Frontend Builder": coder, "Full-stack Builder": coder, "Test Engineer": tester,
    "Security Reviewer": reviewer, "QA Tester": qa_tester, "Operations Manager": operations_manager,
    "Market Researcher": market_researcher, "Compliance Advisor": researcher, "Marketing Lead": marketing_lead,
    "Reader": reader, "Goal checker": goal_checker, "Chatter": chatter,
}


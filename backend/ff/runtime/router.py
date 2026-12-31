"""Dynamic routing in five levels (docs/V1_01_PLAN.md section 4). Every level's decision is a `routed` event.

- L0 rules: an assigned agent (`/assign`, `/pin`), the run's `pod` (v5 clients), a slash command (`/code`,
  `/finance`, `/research` ...) or an `@team` mention decides at once.
- L1 semantic: the request is scored against each team's and agent's description and the past requests that went
  well there (TF-IDF, or the endpoint's embeddings when FF_AGENT_MODEL_EMBED is set): a team, its best agent and a
  confidence. Below CLARIFY_BELOW she gets one clarifying question. "X then Y" across two teams goes to the
  Orchestrator. Engineering work always enters through the Engineering Lead (it turns a goal into tickets).
- L2 difficulty: length, files named and the agent's past failure rate -> the model tier (the agent's own tier,
  one up when the request is hard).
- L3 availability: a free copy of the agent, a temporary copy if the role may have one, or the queue; a paused or
  offline agent hands over to the next team member that fits, a pinned agent's fixed copy takes only its pin. The
  device and permission checks refuse here, with the reason.
- L4 cascade: run on that tier; the Verifier's rejection retries once on the next tier (the conductor).

Learning (off by default): with FF_ROUTE_LEARNING=1 and at least LEARN_AFTER finished runs, each team's L1 score is
weighted by its pass rate. `preview` runs L0-L4 without starting anything (GET /v1/route/preview, `/route`).
"""
from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Mapping

from .agents import AgentDef, roster
from .agents.loader import TEAMS
from .textsim import TfIdf, words

if TYPE_CHECKING:
    from .runtime import Runtime

#: slash command -> (agent, needs, task tools to grant)
SLASH: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {
    "/assemble": ("Engineering Lead", ("workspace",), ()),
    "/code": ("Engineering Lead", ("workspace",), ()), "/eng": ("Engineering Lead", ("workspace",), ()),
    "/engineering": ("Engineering Lead", ("workspace",), ()),
    "/finance": ("Finance Lead", ("business",), ()), "/business": ("Finance Lead", ("business",), ()),
    "/hisaab": ("Finance Lead", ("business",), ()),
    "/marketing": ("Marketing Lead", (), ()), "/research": ("Market Researcher", ("web",), ()),
    "/ops": ("Operations Manager", (), ()), "/operations": ("Operations Manager", (), ()),
    "/browse": ("Operations Manager", ("browser",), ()), "/browser": ("Operations Manager", ("browser",), ()),
    "/computer": ("QA Tester", ("desktop",), ("computer",)), "/plan": ("Orchestrator", (), ()),
}
#: v5 `pod` field -> the same as its slash command
POD_SLASH = {"business": "/business", "code": "/code", "computer": "/computer", "browser": "/browse",
             "research": "/research",
             # v1.01 team ids, as the Workbench's team picker sends them
             "front": "/plan", "engineering": "/code", "marketing": "/marketing", "finance": "/finance",
             "operations": "/ops"}
MENTION = re.compile(r"(?<![\w@])@(engineering|marketing|finance|operations|code|business|research|browser|computer)\b",
                     re.IGNORECASE)
MENTION_SLASH = {"engineering": "/code", "code": "/code", "marketing": "/marketing", "finance": "/finance",
                 "business": "/business", "operations": "/ops", "research": "/research", "browser": "/browse",
                 "computer": "/computer"}
CLARIFY_BELOW = 0.55   # a near tie between two teams (confidence about 0.5) gets her question
STRONG_SCORE = 0.3    # an IDF coverage this high is a clear match
LEAD_MARGIN = 1.3      # a worker takes a request directly only when it fits this much better than its lead
HARD_AT = 0.6
LEARN_AFTER = 50
#: L1 does not send plain requests to these: the PA answers, the Orchestrator runs multi-team plans, the Verifier
#: checks every result anyway.
NOT_ROUTED = ("Personal Assistant", "Orchestrator", "Verifier")
TEAM_NEEDS = {"engineering": ("workspace",)}
AGENT_NEEDS = {"Finance Lead": ("business",), "Market Researcher": ("web",)}


@dataclass
class Route:
    text: str
    levels: list[dict[str, Any]] = field(default_factory=list)
    team: str | None = None
    agent: str | None = None
    tier: str | None = None
    grant: tuple[str, ...] = ()
    needs: tuple[str, ...] = ()
    confidence: float = 1.0
    question: str | None = None
    refusal: str | None = None
    estimated_tokens: int = 0
    assembly: bool = False
    pin: bool = False

    def log(self, level: str, decision: str, detail: dict[str, Any]) -> None:
        self.levels.append({"level": level, "decision": decision, "detail": detail})

    def preview(self) -> dict[str, Any]:
        out = {"levels": self.levels, "team": self.team, "agent": self.agent, "tier": self.tier,
               "estimated_tokens": self.estimated_tokens}
        if self.assembly:
            from .assembly import STATIONS
            out["stations"] = list(STATIONS)
        if self.question:
            out["question"] = self.question
        if self.refusal:
            out["refusal"] = self.refusal
        return out


class Router:
    def __init__(self, rt: "Runtime", env: Mapping[str, str] | None = None):
        e = os.environ if env is None else env
        self.rt = rt
        self.learning = e.get("FF_ROUTE_LEARNING", "0") == "1"
        self._index: tuple[TfIdf, list[str], TfIdf, list[str]] | None = None
        self._index_key: tuple[int, int] | None = None
        self._names: list[str] = []
        self._lock = threading.Lock()

    # ---- L0 -------------------------------------------------------------------------------------

    def l0(self, text: str, pod: str | None, assign: str | None) -> tuple[str | None, str, tuple[str, ...],
                                                                          tuple[str, ...], dict[str, Any]]:
        """(agent or None, the text without the command, needs, grant, what decided)."""
        if assign:
            return assign, text, AGENT_NEEDS.get(assign, ()) + TEAM_NEEDS.get(self.rt.defs[assign].team, ()), (), \
                {"rule": "assigned", "agent": assign}
        if pod:
            agent, needs, grant = SLASH[POD_SLASH[pod]]
            return agent, text, needs, grant, {"rule": "pod field", "pod": pod}
        stripped = text.lstrip()
        word = stripped.split(maxsplit=1)[0].lower() if stripped else ""
        if word in SLASH:
            agent, needs, grant = SLASH[word]
            rest = stripped[len(word):].strip()
            return agent, rest or stripped, needs, grant, {"rule": "slash command", "command": word}
        m = MENTION.search(text)
        if m:
            agent, needs, grant = SLASH[MENTION_SLASH[m.group(1).lower()]]
            cleaned = (text[:m.start()] + text[m.end():]).strip()
            return agent, cleaned or text, needs, grant, {"rule": "mention", "mention": m.group(0)}
        return None, text, (), (), {"rule": "none matched"}

    # ---- L1 -------------------------------------------------------------------------------------

    def _candidates(self) -> list[AgentDef]:
        return [d for d in roster(self.rt.defs) if d.name not in NOT_ROUTED]

    def index(self) -> tuple[TfIdf, list[str], TfIdf, list[str]]:
        """The L1 indexes: one document per team (its words, its members' descriptions, good past requests) to
        choose the team, and one per routable agent (description, role, good past requests) to choose the member;
        rebuilt when the routing history grows."""
        history = self.rt.office_store.route_history(2000)
        key = (len(history), sum(1 for h in history if h["outcome"]))
        with self._lock:
            if self._index is not None and self._index_key == key:
                return self._index
            agents = self._candidates()
            past: dict[str, list[str]] = {}
            for h in history:
                if h["outcome"] == "pass" and len(past.get(h["agent"], [])) < 50:
                    past.setdefault(h["agent"], []).append(h["text"][:300])
            team_ids = [t for t in TEAMS if any(d.team == t for d in agents)]
            team_docs = [" ".join([TEAMS[t][2], *(f"{d.description} {' '.join(past.get(d.name, []))}"
                                                  for d in agents if d.team == t)]) for t in team_ids]
            agent_docs = [" ".join([d.name, d.description, d.section("role")[:500], *past.get(d.name, [])])
                          for d in agents]
            provider = self.rt.models.provider
            embed = provider.embed if getattr(provider, "embed_model", None) else None   # type: ignore[attr-defined]
            self._index = (TfIdf(team_docs, embed=embed), team_ids, TfIdf(agent_docs, embed=embed),
                           [d.name for d in agents])
            self._index_key = key
            return self._index

    def l1(self, text: str) -> dict[str, Any]:
        """{team, agent, confidence, scores, method}; the team is None when nothing matched. The member is the
        team's lead unless another member's own description fits clearly better (LEAD_MARGIN)."""
        teams_idx, team_ids, agents_idx, names = self.index()
        weights = self.team_weights()
        ranked = sorted(((t, s * weights.get(t, 1.0)) for t, s in zip(team_ids, teams_idx.scores(text))),
                        key=lambda kv: (-kv[1], kv[0]))
        top = ranked[0][1] if ranked else 0.0
        second = ranked[1][1] if len(ranked) > 1 else 0.0
        if top <= 0:
            return {"team": None, "agent": None, "confidence": 0.0, "method": teams_idx.kind, "scores": {}}
        margin = (top - second) / top
        conf = round(min(1.0, top / STRONG_SCORE) * (0.5 + 0.5 * margin), 3)
        team = ranked[0][0]
        members = {n: s for n, s in zip(names, agents_idx.scores(text)) if self.rt.defs[n].team == team}
        lead = next((n for n in members if self.rt.defs[n].role in ("lead", "assistant")), None)
        best = max(members, key=lambda n: (members[n], n == lead))
        agent = best if lead is None or members[best] > LEAD_MARGIN * members.get(lead, 0.0) + 0.02 else lead
        if team == "engineering":
            agent = "Engineering Lead"
        out = {"team": team, "agent": agent, "confidence": conf, "method": teams_idx.kind,
               "scores": {t: round(v, 3) for t, v in ranked[:4]},
               "members": {n: round(s, 3) for n, s in sorted(members.items(), key=lambda kv: -kv[1])[:4]}}
        if weights:
            out["weights"] = {t: round(w, 3) for t, w in weights.items()}
        return out

    def team_weights(self) -> dict[str, float]:
        """Learning: each team's pass rate as a weight (0.5-1.5), only when on and enough runs finished."""
        if not self.learning:
            return {}
        done = [h for h in self.rt.office_store.route_history(5000) if h["outcome"] in ("pass", "fail")]
        if len(done) < LEARN_AFTER:
            return {}
        out = {}
        for team in TEAMS:
            mine = [h for h in done if h["team"] == team]
            rate = (sum(1 for h in mine if h["outcome"] == "pass") + 1) / (len(mine) + 2)
            out[team] = 0.5 + rate
        return out

    # ---- L2 -------------------------------------------------------------------------------------

    def l2(self, text: str, agent: str) -> tuple[str, dict[str, Any]]:
        d = self.rt.defs[agent]
        n_words = len(text.split())
        files = len(set(re.findall(r"[\w./-]+\.\w{1,4}\b", text)))
        past = [h for h in self.rt.office_store.route_history(2000) if h["agent"] == agent and h["outcome"]]
        fail_rate = (sum(1 for h in past if h["outcome"] == "fail") / len(past)) if len(past) >= 5 else 0.0
        score = round(0.4 * min(1.0, n_words / 80) + 0.3 * min(1.0, files / 4) + 0.3 * fail_rate, 3)
        from .models import escalate
        tier = escalate(d.tier) if score >= HARD_AT and d.tier in ("small", "cheap") else d.tier
        return tier, {"difficulty": score, "words": n_words, "files": files, "past_failure_rate": round(fail_rate, 3),
                      "rule": f"the agent's tier ({d.tier}); one up at difficulty >= {HARD_AT}"}

    # ---- L3 -------------------------------------------------------------------------------------

    def refusal(self, agent: str, needs: tuple[str, ...], grant: tuple[str, ...], business_id: str | None,
                operator: bool) -> str | None:
        """Why this agent cannot take the run here, or None."""
        hub = self.rt.hub
        for need in needs:
            if need == "business" and not business_id:
                return "business work needs one of her businesses; start the run with business_id"
            if need == "workspace":
                ok, reason = hub.workspace_available()
                if not ok:
                    return f"code work needs a workspace: {reason}"
                if not operator:
                    return "code work is only for operators (FF_AGENT_OPERATORS)"
            if need == "browser":
                ok, reason = hub.browser_available()
                if not ok:
                    return f"the browser is not available: {reason}"
                if not operator:
                    return "the browser is only for operators (FF_AGENT_OPERATORS)"
            if need == "web":
                ok, reason = self.rt.registry.get("web.search").available()
                if not ok:
                    return f"research needs web search: {reason}"
            if need == "desktop" or "computer" in grant:
                # Enforce authorization before probing the privileged device's host availability.
                if hub.desktop_mode != "dry_run" and not operator:
                    where = "her real screen" if hub.desktop_mode == "drive" else "a real display that can run programs"
                    return (f"the desktop is in {hub.desktop_mode} mode ({where}), which is only for operators "
                            "(FF_AGENT_OPERATORS)")
                ok, reason = hub.desktop_available()
                if not ok:
                    return f"the desktop is not available: {reason}"
        return None

    def l3(self, agent: str, run_id: str | None, scores: Mapping[str, float] | None = None) -> tuple[str, dict[str, Any]]:
        """(agent, detail): the copy it will get, or the team member that takes over from a paused or offline one."""
        office = self.rt.office
        controls = self.rt.office_store.controls()
        live = office.live()

        def plan(name: str) -> dict[str, Any]:
            d = self.rt.defs[name]
            ctl = controls.get(name)
            rows = [r for r in live if r["agent"] == name]
            if ctl and ctl.paused:
                return {"agent": name, "copy": None, "plan": "skip", "why": "paused"}
            if rows and rows[0]["status"] == "offline":
                return {"agent": name, "copy": None, "plan": "skip", "why": "offline"}
            pinned = ctl.pinned_run if ctl else None
            for r in rows:
                if r["status"] == "idle" and not (r["copy"] == 0 and pinned and pinned != run_id):
                    return {"agent": name, "copy": r["copy"], "plan": "free copy"}
            if len(rows) < d.max_copies:
                return {"agent": name, "copy": max(r["copy"] for r in rows) + 1 if rows else 0, "plan": "spawn copy"}
            return {"agent": name, "copy": None, "plan": "queue", "ahead": len(office.queued(name)),
                    "why": "pinned to other work" if pinned and pinned != run_id else "every copy is busy"}

        first = plan(agent)
        tried = [first]
        if first["plan"] == "skip":
            team = self.rt.defs[agent].team
            others = sorted((d.name for d in self._candidates() if d.team == team and d.name != agent),
                            key=lambda n: -(scores or {}).get(n, 0.0))
            for name in others:
                if scores is not None and scores.get(name, 0.0) <= 0:
                    continue
                p = plan(name)
                tried.append(p)
                if p["plan"] != "skip":
                    return name, {"chosen": p, "tried": tried, "rule": f"{agent} is {first['why']}: next team member"}
            first = {**first, "plan": "queue", "why": f"{first['why']}; nobody else in the team fits"}
        return agent, {"chosen": first, "tried": tried, "rule": "free copy, else spawn up to max_copies, else queue"}

    # ---- all levels -----------------------------------------------------------------------------

    def route(self, text: str, *, pod: str | None = None, assign: str | None = None, business_id: str | None = None,
              operator: bool = True, ask: bool = True, run_id: str | None = None) -> Route:
        r = Route(text)
        from .assembly import BUILD
        explicit = text.lower().startswith("/assemble ") and not assign and pod in (None,"engineering","code")
        automatic = not assign and pod in (None,"engineering","code") and BUILD.search(text.strip())
        agent, rest, needs, grant, why = self.l0(text, None if explicit else pod, assign)
        if automatic and not agent:
            agent, needs, grant = SLASH["/assemble"]
            why = {"rule":"assembly build"}
        if agent == "Engineering Lead" and not assign and (explicit or BUILD.search(rest)):
            r.assembly = True
        r.log("L0", agent or "no rule", {"text": text[:300], **why})
        member_scores: dict[str, float] | None = None
        if agent is None:
            parts = [p for p in re.split(r"\bthen\b|;", text, flags=re.IGNORECASE) if len(words(p)) >= 2]
            teams = {self.l1(p)["team"] for p in parts} if len(parts) > 1 else set()
            teams.discard(None)
            if len(teams) > 1:
                r.log("L1", "multi", {"parts": [p.strip()[:200] for p in parts], "teams": sorted(teams),  # type: ignore[arg-type]
                                      "rule": "parts go to different teams: the Orchestrator runs the plan"})
                agent, r.confidence = "Orchestrator", 1.0
            else:
                l1 = self.l1(text)
                r.confidence = l1["confidence"]
                r.log("L1", l1["team"] or "no match", {**l1, "asked_before": not ask})
                if (l1["team"] is None or l1["confidence"] < CLARIFY_BELOW) and ask:
                    r.question = ("What should I work on: your shop's numbers, code in your folder, marketing, or "
                                  "suppliers and orders?" if l1["team"] is None else
                                  f"Should the {TEAMS[l1['team']][0]} team take this, or another one?")
                    return r
                if l1["team"] is None:   # still nothing after her answer: the Orchestrator plans it
                    agent = "Orchestrator"
                else:
                    agent = l1["agent"]
                    member_scores = dict(l1["members"])
            needs = AGENT_NEEDS.get(agent, ()) + TEAM_NEEDS.get(self.rt.defs[agent].team, ())
        r.text = rest
        tier, l2 = self.l2(rest, agent)
        if "computer" in grant:
            tier, l2 = "vision", {**l2, "rule": "desktop work reads screenshots: the vision tier"}
        r.log("L2", tier, {"agent": agent, **l2})
        chosen, l3 = self.l3(agent, run_id, member_scores)
        if chosen != agent:
            needs = AGENT_NEEDS.get(chosen, ()) + TEAM_NEEDS.get(self.rt.defs[chosen].team, ())
            tier, _ = self.l2(rest, chosen)
        refusal = self.refusal(chosen, needs, grant, business_id, operator)
        if refusal:
            r.log("L3", "refused", {"agent": chosen, "reason": refusal})
            r.refusal = refusal
            return r
        r.log("L3", chosen, l3)
        d = self.rt.defs[chosen]
        r.team, r.agent, r.tier, r.grant, r.needs = d.team, chosen, tier, grant, needs
        r.log("L4", tier, {"team": d.team, "agent": chosen, "tier": tier, "cascade_step": 0,
                           "rule": "run on this tier; one retry on the next tier if the Verifier rejects"})
        if r.assembly:
            from .assembly import STATIONS
            r.log("L4", "Assembly line", {"stations":list(STATIONS)})
        difficulty = float(l2.get("difficulty", 0.0))
        r.estimated_tokens = int(d.token_budget * (0.15 + 0.5 * difficulty)) + \
            int(self.rt.defs["Verifier"].token_budget * 0.1) + int(self.rt.defs["Personal Assistant"].token_budget * 0.1)
        if r.assembly:
            r.estimated_tokens = sum(int(self.rt.defs[a].token_budget * (0.15 + 0.5*difficulty)) for a in STATIONS)
        return r

"""Agent definitions: one Markdown file per agent, frontmatter plus the agent's own system prompt.

A file looks like::

    ---
    name: Backend Builder
    team: engineering
    room: engineering
    bay: build
    role: worker
    description: Builds and fixes server code, proves it with targeted tests.
    tier: cheap
    tools: [fs.read, fs.edit, tests.run]
    task_tools: []
    max_steps: 30
    token_budget: 120000
    max_copies: 2
    can_spawn: []
    ---
    # Backend Builder
    ## Role
    ...

The roster (`defs/`, docs/V1_01_PLAN.md section 2) is the company: 25 agents in five teams. `system/` holds
the runtime's internal helpers (the Reader, which reads untrusted page text); they are not on the roster and
the founder never talks to them. The prompt's "who you may message" and "your tools" parts are generated from
the comms graph and the tool specs (ff.runtime.prompts), so they never go stale.

The loader is strict, because a typo in a definition must stop the server at start-up, not surface as a confused
agent mid-run. `load_agents` raises `AgentDefError` naming the file and the problem when:

- the frontmatter is missing, has an unknown or repeated key, a malformed line, or misses a key;
- `team`, `room`, `bay`, `role` or `tier` is not an allowed value, the room is not the team's room, an
  engineering agent has no bay (or another team's agent has one), or a number is out of range;
- a tool (in `tools` or `task_tools`) is not in the registry, or is in both lists; `phone.notify` is granted to
  anyone but the assistant;
- `can_spawn` names an agent that does not exist, is not an allowed comms edge, or makes delegation circular;
  `task.spawn`/`task.wait` are listed exactly when `can_spawn` is not empty;
- a team has no lead or more than one, the front office lacks exactly one assistant and one orchestrator, or two
  files share a name;
- the prompt body lacks one of the required sections (role, goal, inputs, output format, how to stop, when things
  fail, two worked examples, and the observation format for agents with device tools).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

DEFS_DIR = Path(__file__).with_name("defs")
SYSTEM_DIR = Path(__file__).with_name("system")

#: The office, front to back (docs/V1_01_API.md `rooms`).
ROOMS: tuple[dict[str, object], ...] = (
    {"id": "founder", "name": "Founder's office", "order": 1, "bays": []},
    {"id": "front", "name": "Front office", "order": 2, "bays": []},
    {"id": "engineering", "name": "Engineering hall", "order": 3,
     "bays": [{"id": "plan", "name": "Plan bay"}, {"id": "build", "name": "Build bay"},
              {"id": "deploy", "name": "Deploy bay"}, {"id": "verify", "name": "Verify bay"},
              {"id": "test", "name": "Test bay"}]},
    {"id": "marketing", "name": "Marketing", "order": 4, "bays": []},
    {"id": "finance", "name": "Finance", "order": 5, "bays": []},
    {"id": "operations", "name": "Operations", "order": 6, "bays": []},
    {"id": "devices", "name": "Device room and lounge", "order": 7, "bays": []},
)
ROOM_IDS = tuple(str(r["id"]) for r in ROOMS)
BAYS = ("plan", "build", "deploy", "verify", "test")
#: team -> (name, room, description). The descriptions feed routing level L1 (ff.runtime.router), so they name the
#: kinds of request each team takes, in the founder's words (English, Hindi and Hinglish).
TEAMS: dict[str, tuple[str, str, str]] = {
    "front": ("Front office", "front",
              "talks to the founder, knows the project, splits work, schedules, reports and documents"),
    "engineering": ("Engineering", "engineering",
                    "code software app website api backend frontend database schema bug fix test deploy docker "
                    "server performance security git repository refactor function file python javascript"),
    "marketing": ("Marketing", "marketing",
                  "marketing market research competitors customers campaign post social media instagram whatsapp "
                  "content copy ad brand launch growth calendar pricing survey trends sources web search"),
    "finance": ("Finance", "finance",
                "money ledger hisaab sale sold biki kharcha expense cost profit loss price pricing gst tax scheme "
                "loan mudra pmegp subsidy cash flow forecast unit economics bill invoice thali tiffin gas bhara "
                "rent stall shop week afford worth should buy"),
    "operations": ("Operations", "operations",
                   "operations supplier vendor inventory stock order delivery schedule reorder customer support "
                   "complaint reply portal form booking"),
}
TEAM_IDS = tuple(TEAMS)
SYSTEM_TEAM = "system"
ROLES = ("lead", "worker", "assistant", "orchestrator")
TIERS = ("small", "cheap", "strong", "vision")
KEYS = ("name", "team", "room", "bay", "role", "description", "tier", "tools", "task_tools", "max_steps",
        "token_budget", "max_copies", "can_spawn")
LIST_KEYS = ("tools", "task_tools", "can_spawn")
INT_KEYS = ("max_steps", "token_budget", "max_copies")
SPAWN_TOOLS = ("task.spawn", "task.wait")
DEVICE_PREFIXES = ("computer.", "browser.")
PHONE_TOOL = "phone.notify"
#: Every prompt has these sections (case-insensitive heading text after "## ").
REQUIRED_SECTIONS = ("role", "goal", "inputs", "output format", "how to stop", "when things fail", "examples")
OBSERVATION_SECTION = "observation format"
_LINE = re.compile(r"^([a-z_]+):\s*(.*)$")
_NAME = re.compile(r"^[A-Z][A-Za-z -]{1,38}[a-z]$")


class AgentDefError(ValueError):
    """An agent definition file is invalid; the message names the file and the problem."""


@dataclass(frozen=True)
class AgentDef:
    name: str
    team: str
    room: str
    bay: str | None
    role: str
    description: str
    tier: str
    tools: tuple[str, ...]
    task_tools: tuple[str, ...]
    max_steps: int
    token_budget: int
    max_copies: int
    can_spawn: tuple[str, ...]
    prompt: str
    path: str

    @property
    def is_lead(self) -> bool:
        return self.role == "lead"

    @property
    def system(self) -> bool:
        """An internal helper (system/), not on the roster."""
        return self.team == SYSTEM_TEAM

    @property
    def pod(self) -> str:
        """v5 name of the team (the catalogue's `pods` are the teams for one release)."""
        return self.team

    def section(self, heading: str) -> str:
        """The text of one `## heading` section of the prompt ('' when absent)."""
        m = re.search(rf"^## +{re.escape(heading)}\s*$(.*?)(?=^## |\Z)", self.prompt,
                      flags=re.MULTILINE | re.DOTALL | re.IGNORECASE)
        return m.group(1).strip() if m else ""

    def describe(self, prompt: str | None = None) -> dict[str, object]:
        """The catalogue entry (docs/V1_01_API.md); `prompt` is the rendered system prompt when given."""
        return {"name": self.name, "team": self.team, "pod": self.team, "room": self.room, "bay": self.bay,
                "role": self.role, "description": self.description, "tier": self.tier, "tools": list(self.tools),
                "task_tools": list(self.task_tools), "max_steps": self.max_steps, "token_budget": self.token_budget,
                "max_copies": self.max_copies, "can_spawn": list(self.can_spawn),
                "prompt": prompt if prompt is not None else self.prompt}


def _parse_value(raw: str, key: str, where: str) -> object:
    raw = raw.strip()
    if key in LIST_KEYS:
        if not (raw.startswith("[") and raw.endswith("]")):
            raise AgentDefError(f"{where}: {key} must be a list like [a, b]")
        inner = raw[1:-1].strip()
        items = [i.strip() for i in inner.split(",")] if inner else []
        if any(not i for i in items):
            raise AgentDefError(f"{where}: {key} has an empty item")
        if len(set(items)) != len(items):
            raise AgentDefError(f"{where}: {key} lists an item twice")
        return tuple(items)
    if key in INT_KEYS:
        if not raw.isdigit():
            raise AgentDefError(f"{where}: {key} must be a whole number, got {raw!r}")
        return int(raw)
    if key == "bay" and raw in ("null", "none", "-"):
        return None
    if not raw:
        raise AgentDefError(f"{where}: {key} is empty")
    return raw


def parse_file(path: Path, *, system: bool = False) -> AgentDef:
    """One definition file, checked on its own (cross-file rules are in `load_agents`)."""
    where = path.name
    lines = path.read_text(encoding="utf-8").split("\n")
    if not lines or lines[0].strip() != "---":
        raise AgentDefError(f"{where}: the file must start with a '---' frontmatter line")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        raise AgentDefError(f"{where}: the frontmatter has no closing '---' line") from None
    meta: dict[str, object] = {}
    for n, line in enumerate(lines[1:end], start=2):
        if not line.strip():
            continue
        m = _LINE.match(line.strip())
        if m is None:
            raise AgentDefError(f"{where}:{n}: not a 'key: value' line: {line!r}")
        key, raw = m.groups()
        if key not in KEYS:
            raise AgentDefError(f"{where}:{n}: unknown key {key!r} (allowed: {', '.join(KEYS)})")
        if key in meta:
            raise AgentDefError(f"{where}:{n}: {key} is given twice")
        meta[key] = _parse_value(raw, key, f"{where}:{n}")
    missing = [k for k in KEYS if k not in meta]
    if missing:
        raise AgentDefError(f"{where}: missing frontmatter key(s): {', '.join(missing)}")
    body = "\n".join(lines[end + 1:]).strip()
    name, team, room, bay = str(meta["name"]), str(meta["team"]), str(meta["room"]), meta["bay"]
    if not _NAME.match(name):
        raise AgentDefError(f"{where}: name {name!r} must be 3-40 letters, spaces or hyphens, starting with a capital")
    if system:
        if team != SYSTEM_TEAM:
            raise AgentDefError(f"{where}: an internal helper's team must be {SYSTEM_TEAM!r}")
    else:
        if team not in TEAMS:
            raise AgentDefError(f"{where}: team {team!r} is not one of {', '.join(TEAM_IDS)}")
        if room != TEAMS[team][1]:
            raise AgentDefError(f"{where}: the {team} team works in room {TEAMS[team][1]!r}, not {room!r}")
        if room == "engineering" and bay not in BAYS:
            raise AgentDefError(f"{where}: an engineering agent needs a bay, one of {', '.join(BAYS)}")
        if room != "engineering" and bay is not None:
            raise AgentDefError(f"{where}: only engineering agents have a bay (use bay: null)")
    if meta["role"] not in ROLES:
        raise AgentDefError(f"{where}: role {meta['role']!r} is not one of {', '.join(ROLES)}")
    if meta["tier"] not in TIERS:
        raise AgentDefError(f"{where}: tier {meta['tier']!r} is not one of {', '.join(TIERS)}")
    numbers = {k: int(meta[k]) for k in INT_KEYS}  # type: ignore[call-overload]
    if not 1 <= numbers["max_steps"] <= 200:
        raise AgentDefError(f"{where}: max_steps must be 1-200")
    if not 1000 <= numbers["token_budget"] <= 2_000_000:
        raise AgentDefError(f"{where}: token_budget must be 1000-2000000")
    if not 1 <= numbers["max_copies"] <= 4:
        raise AgentDefError(f"{where}: max_copies must be 1-4")
    if len(str(meta["description"])) > 300:
        raise AgentDefError(f"{where}: description is longer than 300 characters")
    tools, task_tools = tuple(meta["tools"]), tuple(meta["task_tools"])  # type: ignore[arg-type]
    both = sorted(set(tools) & set(task_tools))
    if both:
        raise AgentDefError(f"{where}: {', '.join(both)} is in both tools and task_tools")
    if PHONE_TOOL in (*tools, *task_tools) and meta["role"] != "assistant":
        raise AgentDefError(f"{where}: only the Personal Assistant (role assistant) may have {PHONE_TOOL}")
    _check_sections(where, body, needs_observations=any(t.startswith(DEVICE_PREFIXES) for t in (*tools, *task_tools)))
    return AgentDef(name=name, team=team, room=room, bay=bay if isinstance(bay, str) else None,
                    role=str(meta["role"]), description=str(meta["description"]), tier=str(meta["tier"]),
                    tools=tools, task_tools=task_tools, max_steps=numbers["max_steps"],
                    token_budget=numbers["token_budget"], max_copies=numbers["max_copies"],
                    can_spawn=tuple(meta["can_spawn"]), prompt=body, path=str(path))  # type: ignore[arg-type]


def _check_sections(where: str, body: str, *, needs_observations: bool) -> None:
    if not body:
        raise AgentDefError(f"{where}: the system prompt body is empty")
    headings = [h.strip().lower() for h in re.findall(r"^## +(.+)$", body, flags=re.MULTILINE)]
    wanted = list(REQUIRED_SECTIONS) + ([OBSERVATION_SECTION] if needs_observations else [])
    missing = [s for s in wanted if s not in headings]
    if missing:
        raise AgentDefError(f"{where}: the prompt lacks section(s): {', '.join('## ' + m for m in missing)}")
    if len(re.findall(r"^### +Example\b", body, flags=re.MULTILINE)) < 2:
        raise AgentDefError(f"{where}: the prompt needs two worked examples ('### Example 1', '### Example 2')")


def load_agents(known_tools: Iterable[str], directory: Path = DEFS_DIR, *,
                allowed_edge: Callable[[str, str], bool] | None = None,
                system_dir: Path | None = SYSTEM_DIR) -> dict[str, AgentDef]:
    """The roster in `directory` plus the internal helpers in `system_dir`, validated against the registry's tool
    names and, when `allowed_edge` is given, the comms graph (every delegation is an allowed edge)."""
    known = set(known_tools)
    files = sorted(directory.glob("*.md"))
    if not files:
        raise AgentDefError(f"no agent definitions in {directory}")
    defs: dict[str, AgentDef] = {}
    sources = [(p, False) for p in files] + \
              [(p, True) for p in (sorted(system_dir.glob("*.md")) if system_dir is not None else [])]
    for path, system in sources:
        d = parse_file(path, system=system)
        if d.name in defs:
            raise AgentDefError(f"{path.name}: the name {d.name!r} is also used by {Path(defs[d.name].path).name}")
        unknown = [t for t in (*d.tools, *d.task_tools) if t not in known]
        if unknown:
            raise AgentDefError(f"{path.name}: unknown tool(s) {', '.join(unknown)}")
        defs[d.name] = d
    _check_delegation(defs, allowed_edge)
    roster = [d for d in defs.values() if not d.system]
    for team in TEAM_IDS:
        members = [d for d in roster if d.team == team]
        if not members:
            raise AgentDefError(f"team {team!r} has no agents")
        heads = [d.name for d in members if d.role == ("assistant" if team == "front" else "lead")]
        if len(heads) != 1:
            raise AgentDefError(f"team {team!r} must have exactly one lead, has {len(heads)} ({', '.join(heads) or 'none'})")
    for role in ("assistant", "orchestrator"):
        holders = [d.name for d in roster if d.role == role]
        if len(holders) != 1 or defs[holders[0]].team != "front":
            raise AgentDefError(f"the front office needs exactly one {role}, found {', '.join(holders) or 'none'}")
    if any(d.is_lead and d.team == "front" for d in roster):
        raise AgentDefError("the front office is led by the assistant; it has no role: lead")
    return defs


def _check_delegation(defs: dict[str, AgentDef], allowed_edge: Callable[[str, str], bool] | None) -> None:
    for d in defs.values():
        where = Path(d.path).name
        for child in d.can_spawn:
            if child not in defs:
                raise AgentDefError(f"{where}: can_spawn names {child!r}, which has no definition")
            # An internal helper (the Reader) is not on the comms graph: it has no tools and talks to no one.
            if not defs[child].system and allowed_edge is not None and not allowed_edge(d.name, child):
                raise AgentDefError(f"{where}: can_spawn names {child}, but comms.yaml has no edge {d.name} -> {child}")
        has_spawn = [t for t in SPAWN_TOOLS if t in d.tools]
        if d.can_spawn and len(has_spawn) != len(SPAWN_TOOLS):
            raise AgentDefError(f"{where}: an agent that can spawn needs the tools {', '.join(SPAWN_TOOLS)}")
        if not d.can_spawn and has_spawn:
            raise AgentDefError(f"{where}: {', '.join(has_spawn)} listed but can_spawn is empty")
    # Delegation must flow one way (a DAG), so no task can wait on a copy of its own role up the chain.
    state: dict[str, int] = {}

    def visit(name: str, chain: list[str]) -> None:
        if state.get(name) == 2:
            return
        if state.get(name) == 1:
            cycle = chain[chain.index(name):] + [name]
            raise AgentDefError(f"delegation is circular: {' -> '.join(cycle)}")
        state[name] = 1
        for child in defs[name].can_spawn:
            visit(child, [*chain, name])
        state[name] = 2

    for name in defs:
        visit(name, [])


def teams(defs: dict[str, AgentDef]) -> list[dict[str, object]]:
    """The catalogue's team list: id, name, lead, room, description, agents."""
    out = []
    for team, (name, room, description) in TEAMS.items():
        members = [d for d in defs.values() if d.team == team]
        lead = next((d.name for d in members if d.role == ("assistant" if team == "front" else "lead")), None)
        out.append({"id": team, "name": name, "lead": lead, "room": room, "description": description,
                    "agents": [d.name for d in members]})
    return out


def pods(defs: dict[str, AgentDef]) -> list[dict[str, object]]:
    """v5/v6 `pods`, derived from the teams for one release: id, name, lead, agents."""
    return [{"id": t["id"], "name": t["name"], "lead": t["lead"], "agents": t["agents"]} for t in teams(defs)]


def roster(defs: dict[str, AgentDef]) -> list[AgentDef]:
    """The company's agents (no internal helpers), in room order then file order."""
    order = {r: i for i, r in enumerate(ROOM_IDS)}
    bays = {b: i for i, b in enumerate(BAYS)}
    return sorted((d for d in defs.values() if not d.system),
                  key=lambda d: (order[d.room], bays.get(d.bay or "", -1)))

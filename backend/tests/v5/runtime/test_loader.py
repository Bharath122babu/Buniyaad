"""The agent definitions load, and the strict loader refuses every kind of broken definition (v1.01 roster:
26 agents in five teams, plus the internal Reader)."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from ff.agentsys import AgentConfig
from ff.runtime.agents import DEFS_DIR, SYSTEM_DIR, AgentDefError, load_agents, pods, roster, teams
from ff.runtime.comms import CommsGraph
from ff.runtime.devices import DeviceHub
from ff.runtime.runtime import RUNTIME_TOOLS
from ff.tools.catalog_v101 import V101_TOOLS

TOOLS = [s.name for s, _ in DeviceHub(AgentConfig(), env={"FF_BROWSER_BACKEND": "off"}).tool_entries()] + \
    list(RUNTIME_TOOLS) + sorted(V101_TOOLS)
ROSTER = {"Personal Agent", "Personal Assistant", "Orchestrator", "Scribe", "Engineering Lead", "System Designer", "API Designer",
          "Data Designer", "Optimizer", "Frontend Builder", "Backend Builder", "Full-stack Builder", "DevOps Deployer",
          "Verifier", "Security Reviewer", "Test Engineer", "QA Tester", "Marketing Lead", "Market Researcher",
          "Content Writer", "Growth Planner", "Finance Lead", "Financial Analyst", "Compliance Advisor",
          "Operations Manager", "Customer Support"}


def _edge(defs_dir: Path = DEFS_DIR):
    from ff.runtime.agents import parse_file
    names = [parse_file(p).name for p in sorted(defs_dir.glob("*.md"))]
    return CommsGraph.load(names).allowed


def test_every_shipped_definition_loads():
    defs = load_agents(TOOLS, allowed_edge=_edge())
    assert {d.name for d in roster(defs)} == ROSTER and set(defs) == ROSTER | {"Reader"}
    by_team = {t["id"]: t for t in teams(defs)}
    assert by_team["engineering"]["lead"] == "Engineering Lead" and by_team["front"]["lead"] == "Personal Assistant"
    assert by_team["finance"]["lead"] == "Finance Lead" and by_team["operations"]["lead"] == "Operations Manager"
    assert [p["id"] for p in pods(defs)] == ["front", "engineering", "marketing", "finance", "operations"]
    assert defs["Reader"].tools == () and defs["Reader"].system
    assert defs["Verifier"].tier == "strong" and defs["Orchestrator"].tier == "small"
    assert defs["QA Tester"].task_tools and all(t.startswith("computer.") for t in defs["QA Tester"].task_tools)
    assert [d.name for d in defs.values() if "phone.notify" in d.tools] == ["Personal Assistant"]
    for d in roster(defs):   # detailed prompts: every one is substantial, every engineering agent has a bay
        assert len(d.prompt) > 1200, d.name
        assert (d.bay is not None) == (d.room == "engineering"), d.name
        if d.name == "Personal Agent":
            assert not d.tools and not d.task_tools
            continue
        assert {"comms.send_message", "comms.drop_report", "comms.ask_founder", "comms.update_goal"} <= set(d.tools)
        assert not any(t.startswith("computer.") for t in d.tools), d.name   # computer use is granted per task


def _copy(tmp_path: Path) -> Path:
    dest = tmp_path / "defs"
    shutil.copytree(DEFS_DIR, dest)
    return dest


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text, (path, old)
    path.write_text(text.replace(old, new, 1))


@pytest.mark.parametrize("file,old,new,message", [
    ("backend_builder.md", "tools: [comms.send_message,", "tools: [fs.nope, comms.send_message,", "unknown tool(s) fs.nope"),
    ("backend_builder.md", "tier: cheap", "tier: huge", "tier 'huge' is not one of"),
    ("backend_builder.md", "role: worker", "role: boss", "role 'boss'"),
    ("backend_builder.md", "team: engineering", "team: kitchen", "team 'kitchen'"),
    ("backend_builder.md", "room: engineering", "room: marketing", "works in room 'engineering'"),
    ("backend_builder.md", "bay: build", "bay: null", "needs a bay"),
    ("content_writer.md", "bay: null", "bay: build", "only engineering agents have a bay"),
    ("backend_builder.md", "max_steps: 30", "max_steps: 0", "max_steps must be 1-200"),
    ("backend_builder.md", "max_copies: 2", "max_copies: 9", "max_copies must be 1-4"),
    ("backend_builder.md", "name: Backend Builder", "name: backend builder", "must be 3-40 letters"),
    ("backend_builder.md", "can_spawn: []", "can_spawn: []\nfavourite: tea", "unknown key 'favourite'"),
    ("backend_builder.md", "token_budget: 120000\n", "", "missing frontmatter key(s): token_budget"),
    ("backend_builder.md", "## How to stop", "## Stopping", "lacks section(s): ## how to stop"),
    ("backend_builder.md", "### Example 2", "### Another", "two worked examples"),
    ("operations_manager.md", "## Observation format", "## What it sees", "## observation format"),
    ("qa_tester.md", "task_tools: [computer.screenshot,", "task_tools: [computer.screenshot, fs.nope,",
     "unknown tool(s) fs.nope"),
    ("qa_tester.md", "tools: [comms.send_message,", "tools: [computer.screenshot, comms.send_message,",
     "in both tools and task_tools"),
    ("scribe.md", "tools: [comms.send_message,", "tools: [phone.notify, comms.send_message,",
     "only the Personal Assistant (role assistant) may have phone.notify"),
    ("finance_lead.md", "role: lead", "role: worker", "team 'finance' must have exactly one lead"),
    ("orchestrator.md", "role: orchestrator", "role: worker", "exactly one orchestrator"),
    ("engineering_lead.md", "can_spawn: [System Designer,", "can_spawn: [Ghost, System Designer,", "can_spawn names 'Ghost'"),
    ("engineering_lead.md", "can_spawn: [System Designer,", "can_spawn: [Content Writer, System Designer,",
     "no edge Engineering Lead -> Content Writer"),
    ("engineering_lead.md", "task.spawn, task.wait, board.read", "board.read",
     "needs the tools task.spawn, task.wait"),
    ("backend_builder.md", "tools: [comms.send_message,", "tools: [task.wait, comms.send_message,",
     "task.wait listed but can_spawn is empty"),
])
def test_broken_definitions_are_refused(tmp_path, file, old, new, message):
    defs = _copy(tmp_path)
    _edit(defs / file, old, new)
    with pytest.raises(AgentDefError) as err:
        load_agents(TOOLS, defs, allowed_edge=_edge(DEFS_DIR))
    assert message.lower() in str(err.value).lower(), str(err.value)


def test_delegation_may_not_be_circular_and_names_are_unique(tmp_path):
    defs = _copy(tmp_path)
    # Content Writer -> Marketing Lead -> Content Writer: an allowed edge both ways, but a cycle in delegation
    _edit(defs / "content_writer.md", "tools: [comms.send_message,", "tools: [task.spawn, task.wait, comms.send_message,")
    _edit(defs / "content_writer.md", "can_spawn: []", "can_spawn: [Marketing Lead]")
    with pytest.raises(AgentDefError, match="delegation is circular"):
        load_agents(TOOLS, defs, allowed_edge=_edge())
    defs2 = _copy(tmp_path / "b")
    (defs2 / "builder2.md").write_text((defs2 / "backend_builder.md").read_text())
    with pytest.raises(AgentDefError, match="also used by"):
        load_agents(TOOLS, defs2)


def test_the_frontmatter_must_be_there(tmp_path):
    defs = _copy(tmp_path)
    (defs / "backend_builder.md").write_text("# no frontmatter\n")
    with pytest.raises(AgentDefError, match="must start with a '---'"):
        load_agents(TOOLS, defs)
    (defs / "backend_builder.md").write_text("---\nname: Backend Builder\n")
    with pytest.raises(AgentDefError, match="no closing"):
        load_agents(TOOLS, defs)
    with pytest.raises(AgentDefError, match="no agent definitions"):
        load_agents(TOOLS, tmp_path / "empty")


def test_internal_helpers_live_apart_and_must_say_so(tmp_path):
    system = tmp_path / "system"
    shutil.copytree(SYSTEM_DIR, system)
    _edit(system / "reader.md", "team: system", "team: front")
    with pytest.raises(AgentDefError, match="internal helper's team must be 'system'"):
        load_agents(TOOLS, DEFS_DIR, system_dir=system)

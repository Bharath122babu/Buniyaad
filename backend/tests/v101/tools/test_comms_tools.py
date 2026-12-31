"""Comms tool specs against a fake CommsPort: the sender is always the calling agent, refusals pass through."""
from __future__ import annotations

import pytest
from jsonschema import Draft202012Validator

from ff.tools.comms import CommsPort, specs
from ff.tools.spec import ToolError


class FakePort:
    def __init__(self):
        self.calls = []
        self.allowed = {("Backend Builder", "Verifier")}

    def send_message(self, ctx, sender, to, kind, summary, body):
        self.calls.append(("send", sender, to, kind, summary, body))
        if (sender, to) not in self.allowed:
            raise ToolError(f"{sender} may not message {to}; send it through your lead")
        return {"message_id": "m_1", "delivered": True}

    def drop_report(self, ctx, sender, title, fmt, report):
        self.calls.append(("report", sender, title, fmt, report["title"]))
        return {"report_id": "r_1", "inbox": True}

    def ask_founder(self, ctx, sender, question, options):
        self.calls.append(("ask", sender, question, options))
        return {"question_id": "q_1", "status": "asked"}

    def update_goal(self, ctx, sender, step, done_criteria_met):
        self.calls.append(("goal", sender, step, done_criteria_met))
        return {"drift": "ok", "done": False}


@pytest.fixture
def port():
    return FakePort()


@pytest.fixture
def tools(port):
    by_name = {s.name: s for s in specs(port, agent_names=["Verifier", "Backend Builder", "Orchestrator"])}

    def call(_tool, _ctx, **args):
        spec = by_name[_tool]
        Draft202012Validator(spec.input_schema).validate(args)
        return spec.handler(_ctx, args)

    call.specs = by_name
    return call


def test_port_protocol(port):
    assert isinstance(port, CommsPort)


def test_send_message_uses_the_calling_agent(tools, port, ctx):
    out = tools("comms.send_message", ctx, to="Verifier", kind="handoff", summary="API ready for review",
                body="  Endpoints in api/orders.py  ")
    assert out == {"message_id": "m_1", "delivered": True}
    assert port.calls[-1] == ("send", "Backend Builder", "Verifier", "handoff", "API ready for review",
                              "Endpoints in api/orders.py")


def test_blocked_edge_is_a_readable_error(tools, ctx):
    with pytest.raises(ToolError, match="may not message Orchestrator"):
        tools("comms.send_message", ctx, to="Orchestrator", kind="question", summary="Can I skip tests?")
    with pytest.raises(ToolError, match="yourself"):
        tools("comms.send_message", ctx, to="Backend Builder", kind="answer", summary="talking to me")


def test_unknown_agent_and_kind_fail_the_schema(tools, ctx):
    from jsonschema import ValidationError
    with pytest.raises(ValidationError):
        tools("comms.send_message", ctx, to="Nobody", kind="handoff", summary="hello there")
    with pytest.raises(ValidationError):
        tools("comms.send_message", ctx, to="Verifier", kind="gossip", summary="hello there")


def test_drop_report_and_ask_and_goal(tools, port, ctx):
    report = {"title": "Build report", "sections": [{"heading": "Done", "bullets": ["orders API"]}]}
    assert tools("comms.drop_report", ctx, title="Build report", format="pdf", report=report)["report_id"] == "r_1"
    assert port.calls[-1] == ("report", "Backend Builder", "Build report", "pdf", "Build report")
    tools("comms.ask_founder", ctx, question="Which payment provider?", options=["Razorpay", "Cashfree", "  "])
    assert port.calls[-1] == ("ask", "Backend Builder", "Which payment provider?", ["Razorpay", "Cashfree"])
    with pytest.raises(ToolError, match="different"):
        tools("comms.ask_founder", ctx, question="Pick one please", options=["A", "a"])
    out = tools("comms.update_goal", ctx, step="writing order tests", done_criteria_met=["orders API exists"])
    assert out["drift"] == "ok" and port.calls[-1][3] == ["orders API exists"]


def test_tiers_and_schemas(tools):
    for spec in tools.specs.values():
        Draft202012Validator.check_schema(spec.input_schema)
        assert spec.tier == "T1" and spec.group == "comms" and not spec.hints.open_world


def test_port_must_answer(ctx):
    class Silent(FakePort):
        def update_goal(self, *a):
            return None
    spec = {s.name: s for s in specs(Silent())}["comms.update_goal"]
    with pytest.raises(ToolError, match="no result"):
        spec.handler(ctx, {"step": "something"})
    assert "enum" not in {s.name: s for s in specs(Silent())}["comms.send_message"].input_schema["properties"]["to"]

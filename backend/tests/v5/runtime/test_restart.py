"""Restart: a run parked on her approval resumes in a new process; a call that was running when the process died
is reported to its agent as unknown and never replayed; its outbox row becomes unknown; one driver per database."""
from __future__ import annotations

import pytest

from ff.agentsys import AgentConfig
from ff.agentsys.config import ConfigError

from .helpers import client, decide, events, make_app, next_pending, pending, session, start, wait


def test_a_parked_run_resumes_after_a_restart_and_a_lost_call_is_unknown(tmp_path):
    url = f"sqlite:///{tmp_path / 'ff.db'}"
    app1 = make_app(tmp_path, database_url=url)
    same = AgentConfig(workspace=tmp_path / "ws", operators=("*",))   # the same folder, as it is now
    c1 = client(app1)
    auth = session(c1)
    code = start(c1, auth, "/code fix the bug in calc.py")
    assert wait(c1, auth, code)["status"] == "input_required"
    desk = start(c1, auth, "/computer open a terminal and type hello")
    assert wait(c1, auth, desk)["status"] == "input_required"
    rt1 = app1.state.runtime
    # the process "dies" while the desktop task's open_app call runs: its loop row says so, and the effect was
    # staged and claimed by this process's executor
    task = next(t for t in rt1.kernel.tasks.run_tasks(desk) if t.agent == "QA Tester")
    row = rt1.store.loop(task.id)
    call = row.pending[0]
    row.status, row.park, row.inflight = "running", None, {**call, "group": "computer"}
    rt1.store.save(row)
    rt1.kernel.tasks.transition(task.id, "working", reason="the approved call is running")
    rt1.kernel.outbox.stage(f"{desk}:{task.id}:999", call["name"], call["arguments"], run_id=desk, task_id=task.id)
    rt1.kernel.outbox.claim(rt1.executor)
    with pytest.raises(ConfigError, match="already driving"):
        make_app(tmp_path, database_url=url, config=same)   # one driver per database
    rt1.shutdown()
    app1.state.agents.shutdown()

    app2 = make_app(tmp_path, database_url=url, config=same)
    c2 = client(app2)
    rt2 = app2.state.runtime
    assert rt2.kernel.outbox.get(f"{desk}:{task.id}:999").status == "unknown"
    ev = events(c2, auth, desk)
    assert any(e["kind"] == "outbox_unknown" for e in ev)
    v = wait(c2, auth, desk, until=("completed", "failed", "canceled", "input_required"))
    unknown = [e for e in events(c2, auth, desk) if e["kind"] == "tool_finished" and e["data"].get("recovered")]
    assert unknown and unknown[0]["data"]["status"] == "unknown" and unknown[0]["task_id"] == task.id
    first = next(t for t in v["tasks"] if t["task_id"] == task.id)
    assert first["state"] == "failed" or first["result"]["status"] in ("failed", "blocked")
    # the parked code run goes on when she decides, in the new process; the Coder's own terminal session died with
    # the old process, so it opens a new one and asks her again for that session (her yes was for the old one)
    [a] = pending(c2, auth, code)
    decide(c2, auth, a)
    b = next_pending(c2, auth, code)   # the run ends, or the Coder asks again for its new session
    if b is not None:
        assert b["payload"]["args"]["command"] == a["payload"]["args"]["command"] and b["approval_id"] != a["approval_id"]
        decide(c2, auth, b)
    v = wait(c2, auth, code, until=("completed", "failed", "canceled"))
    assert v["status"] == "completed", v
    assert "1 passed" in v["answer"]
    rt2.shutdown()
    app2.state.agents.shutdown()


def test_v4_approvals_table_is_upgraded_in_place(tmp_path):
    from sqlalchemy import create_engine, inspect, text

    from ff.service import make_services
    url = f"sqlite:///{tmp_path / 'old.db'}"
    svc = make_services(url)   # creates every table, today's shape
    founder, _ = svc.store.create_founder()
    bid, _ = svc.store.create_business(founder)
    engine = svc.sessions.kw["bind"]
    with engine.begin() as c:   # turn agent_approvals back into the pre-v5 shape, with one row in it
        c.exec_driver_sql("DROP TABLE agent_approvals")
        c.exec_driver_sql(
            "CREATE TABLE agent_approvals (id VARCHAR(40) PRIMARY KEY, business_id VARCHAR(40) NOT NULL, "
            "founder_id VARCHAR(40), goal_id VARCHAR(40), step_id VARCHAR(20), agent VARCHAR(30), kind VARCHAR(20), "
            "title VARCHAR(200), detail TEXT, payload JSON, action JSON, call_id VARCHAR(64), status VARCHAR(12), "
            "answer TEXT, result JSON, created_at DATETIME, decided_at DATETIME)")
        c.exec_driver_sql("INSERT INTO agent_approvals (id, business_id, founder_id, kind, title, detail, payload, "
                          "action, status, created_at) VALUES ('ap_old', ?, 'f1', 'question', 't', 'd', '{}', '{}', "
                          "'pending', '2026-12-01 10:00:00')", (bid,))
    from ff.agentsys.store import AgentStore
    AgentStore(svc.sessions)
    cols = {c["name"]: c for c in inspect(create_engine(url)).get_columns("agent_approvals")}
    assert "run_id" in cols and cols["business_id"]["nullable"]
    with engine.connect() as c:
        assert c.execute(text("SELECT id, business_id, run_id FROM agent_approvals")).all() == [("ap_old", bid, None)]

"""Helpers for the agent-system tests: a seeded app, waiting for a goal, deciding approvals."""
from __future__ import annotations

import time
from typing import Any

from fastapi.testclient import TestClient

from ff.agentsys import AgentConfig, ChatProvider
from ff.api import create_app

SETTLED = ("done", "failed", "cancelled", "waiting")


def make_client(config: AgentConfig | None = None, provider: ChatProvider | None = None) -> TestClient:
    return TestClient(create_app("sqlite://", inline_jobs=True, agent_config=config or AgentConfig(),
                                 agent_provider=provider))


def session(client: TestClient) -> dict[str, str]:
    token = client.post("/v1/sessions", json={"language": "hi"}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def seed(client: TestClient, auth: dict[str, str], persona: str = "sunita") -> str:
    r = client.post("/v1/dev/seed", json={"persona": persona}, headers=auth)
    assert r.status_code == 201, r.text
    return r.json()["business_id"]


def wait(client: TestClient, auth: dict[str, str], goal_id: str, timeout: float = 30.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        g = client.get(f"/v1/agents/goals/{goal_id}", headers=auth).json()
        if g["status"] in SETTLED:
            return g
        time.sleep(0.02)
    raise AssertionError(f"goal {goal_id} did not settle: {g['status']}")


def ask(client: TestClient, auth: dict[str, str], business_id: str, text: str) -> dict[str, Any]:
    r = client.post("/v1/agents/goals", json={"business_id": business_id, "text": text}, headers=auth)
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "queued"
    return wait(client, auth, r.json()["goal_id"])


def pending(client: TestClient, auth: dict[str, str], goal_id: str) -> dict[str, Any]:
    items = [a for a in client.get("/v1/agents/approvals", headers=auth).json() if a["goal_id"] == goal_id]
    assert len(items) == 1, items
    return items[0]


def decide(client: TestClient, auth: dict[str, str], goal: dict[str, Any], decision: str = "approve",
           answer: str | None = None) -> dict[str, Any]:
    """Decide the goal's one pending approval and wait for the goal to settle again."""
    a = pending(client, auth, goal["goal_id"])
    body = {"decision": decision} | ({"answer": answer} if answer else {})
    r = client.post(f"/v1/agents/approvals/{a['approval_id']}/decision", json=body, headers=auth)
    assert r.status_code == 200, r.text
    return wait(client, auth, goal["goal_id"])


def events(client: TestClient, auth: dict[str, str], goal_id: str) -> list[dict[str, Any]]:
    return client.get(f"/v1/agents/goals/{goal_id}/events.json", headers=auth).json()


def kinds(evs: list[dict[str, Any]]) -> list[str]:
    return [e["kind"] for e in evs]

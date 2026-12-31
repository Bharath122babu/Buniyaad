"""HTTP API of the agent system, mounted at /v1/agents (contract: "API").

Invariants: every route uses the app's session auth dependency and checks
ownership; the SSE stream never blocks the event loop (store reads run in a
worker thread, the loop sleeps between polls) and ends after goal_finished.
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, AsyncIterator, Callable, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from ..store import StoreError
from .orchestrator import Orchestrator
from .store import GOAL_FINAL

POLL_S = 0.25
HEARTBEAT_S = 15.0
STREAM_MAX_S = 15 * 60


class GoalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    business_id: str = Field(min_length=1, max_length=40)
    text: str = Field(min_length=1, max_length=2000)


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "reject", "done"]
    answer: str | None = Field(default=None, max_length=1000)


def make_router(agents: Orchestrator, founder: Callable[..., str]) -> APIRouter:
    r = APIRouter(prefix="/v1/agents", tags=["agents"])

    @r.get("/status")
    def status(business_id: str | None = None, founder_id: str = Depends(founder)) -> dict[str, Any]:
        return agents.status(founder_id, business_id)

    @r.get("/profiles")
    def profiles(founder_id: str = Depends(founder)) -> list[dict[str, Any]]:
        return agents.profiles(founder_id)

    @r.get("/tools")
    def tools(founder_id: str = Depends(founder)) -> list[dict[str, Any]]:
        return agents.tools(founder_id)

    @r.post("/goals", status_code=201)
    def create_goal(body: GoalIn, founder_id: str = Depends(founder)) -> dict[str, Any]:
        if not body.text.strip():
            raise StoreError("the goal text is empty")
        return agents.create_goal(founder_id, body.business_id, body.text.strip())

    @r.get("/goals")
    def list_goals(business_id: str | None = None, founder_id: str = Depends(founder)) -> list[dict[str, Any]]:
        return agents.goals(founder_id, business_id)

    @r.get("/goals/{goal_id}")
    def get_goal(goal_id: str, founder_id: str = Depends(founder)) -> dict[str, Any]:
        return agents.goal_view(founder_id, goal_id)

    @r.get("/goals/{goal_id}/events.json")
    def events_json(goal_id: str, after: int = 0, founder_id: str = Depends(founder)) -> list[dict[str, Any]]:
        return agents.events(founder_id, goal_id, max(0, after))

    @r.get("/goals/{goal_id}/events")
    def events_stream(goal_id: str, request: Request, after: int = 0,
                      founder_id: str = Depends(founder)) -> StreamingResponse:
        agents.owned_goal(founder_id, goal_id)
        return StreamingResponse(_stream(agents, request, founder_id, goal_id, max(0, after)),
                                 media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @r.post("/goals/{goal_id}/cancel")
    def cancel(goal_id: str, founder_id: str = Depends(founder)) -> dict[str, Any]:
        return agents.cancel(founder_id, goal_id)

    @r.get("/approvals")
    def approvals(status: Literal["pending", "approved", "rejected", "done", "cancelled"] | None = "pending",
                  business_id: str | None = None, founder_id: str = Depends(founder)) -> list[dict[str, Any]]:
        return agents.approvals(founder_id, status, business_id)

    @r.post("/approvals/{approval_id}/decision")
    def decide(approval_id: str, body: DecisionIn, founder_id: str = Depends(founder)) -> dict[str, Any]:
        return agents.decide(founder_id, approval_id, body.decision, body.answer)

    return r


async def _stream(agents: Orchestrator, request: Request, founder_id: str, goal_id: str,
                  after: int) -> AsyncIterator[str]:
    """Server-sent events from the store, polled every POLL_S seconds; ends after goal_finished."""
    seq, started, beat = after, time.monotonic(), time.monotonic()
    while time.monotonic() - started < STREAM_MAX_S:
        events = await run_in_threadpool(agents.events, founder_id, goal_id, seq)
        for ev in events:
            seq = ev["seq"]
            yield f"id: {ev['seq']}\nevent: {ev['kind']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
            if ev["kind"] == "goal_finished":
                return
        if not events and (await run_in_threadpool(agents.store.goal, goal_id)).status in GOAL_FINAL:
            return
        if time.monotonic() - beat >= HEARTBEAT_S:
            beat = time.monotonic()
            yield ": keep-alive\n\n"
        if await request.is_disconnected():
            return
        await asyncio.sleep(POLL_S)

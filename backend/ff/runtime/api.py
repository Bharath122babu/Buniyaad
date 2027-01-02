"""HTTP API of the v5 runtime and its devices (docs/V5_API.md), mounted by ff.api.create_app.

Every route uses the app's session auth. Runs are visible only to the founder who started them. Runtime state
that can show another founder's work (the desktop screenshot, the browser's state, terminal output, the lease
table) is for operators (FF_AGENT_OPERATORS): anyone else gets 403. Pause and Stop are for every founder,
because stopping an agent must never need a permission; Resume and the mode change are for operators, because
they let agents act again. A pause holds before the desktop has started and across a mode change. A device
that cannot do what was asked (it could not start, a mode is not allowed) answers 409 with the reason.
Blocking work (kernel and device reads) runs in FastAPI's thread pool (plain `def` routes).
"""
from __future__ import annotations

from typing import Any, Callable, Literal

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from ff.store import Conflict, Forbidden, NotFound, StoreError
from ff.tools.spec import ToolError

from .runtime import Runtime


class RunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=4000)
    business_id: str | None = Field(default=None, min_length=1, max_length=40)
    pod: Literal["business", "code", "computer", "browser", "research",
                 "front", "engineering", "marketing", "finance", "operations"] | None = None


class ArchiveIn(BaseModel):
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9 _-]{0,47}$")
    files: dict[str, str] = Field(min_length=1, max_length=100)


class ModeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["dry_run", "sandbox", "drive"]


class FlagIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str | None = Field(default=None, max_length=1000)


class TextIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=4000)


class CommandIn(TextIn):
    business_id: str | None = Field(default=None, min_length=1, max_length=40)


def make_router(rt: Runtime, founder: Callable[..., str]) -> APIRouter:
    r = APIRouter(tags=["runtime"])
    from .factory import install
    install(r,rt,founder)
    from . import plan_board
    plan_board.install(r, rt, founder)

    def operator(founder_id: str) -> None:
        if not rt.config.is_operator(founder_id):
            raise Forbidden("only operators (FF_AGENT_OPERATORS) may see or change this device")

    def device(action: Callable[[], Any]) -> Any:
        try:
            return action()
        except ToolError as exc:   # the device could not do it (did not start, mode not allowed): her 409
            raise Conflict(str(exc)) from None

    # ---- runs -----------------------------------------------------------------------------------

    @r.post("/v1/runs", status_code=201)
    def create_run(body: RunIn, founder_id: str = Depends(founder)) -> dict[str, Any]:
        return rt.start_run(founder_id, body.text, body.business_id, body.pod)

    @r.get("/v1/runs")
    def list_runs(limit: int = 20, business_id: str | None = None, founder_id: str = Depends(founder)) -> list[dict[str, Any]]:
        return rt.runs(founder_id, limit, business_id)

    @r.get("/v1/runs/{run_id}")
    def get_run(run_id: str, founder_id: str = Depends(founder)) -> dict[str, Any]:
        return rt.run_view(founder_id, run_id)

    @r.get("/v1/runs/{run_id}/events")
    def run_events(run_id: str, after: int = 0, limit: int = 500,
                   founder_id: str = Depends(founder)) -> list[dict[str, Any]]:
        return rt.events(founder_id, run_id, after, limit)

    @r.post("/v1/runs/{run_id}/cancel")
    def cancel_run(run_id: str, founder_id: str = Depends(founder)) -> dict[str, Any]:
        return rt.cancel(founder_id, run_id)

    # ---- devices --------------------------------------------------------------------------------

    @r.get("/v1/devices")
    def devices(founder_id: str = Depends(founder)) -> dict[str, Any]:
        out = rt.hub.status()
        out["desktop"].pop("started", None)
        out["browser"].pop("backend", None)
        out["terminal"].pop("reason", None)
        is_operator = rt.config.is_operator(founder_id)
        if not is_operator:   # what another founder's run is doing is not hers to see
            out["browser"]["url"] = None
            out["terminal"]["sessions"] = []
        # Tells the Workbench which controls this founder may use, so it never shows one that 403s.
        out["operator"] = is_operator
        return out

    @r.get("/v1/devices/desktop/screenshot", response_class=Response,
           responses={200: {"content": {"image/png": {}}}})
    def desktop_screenshot(founder_id: str = Depends(founder)) -> Response:
        operator(founder_id)   # in every mode: the picture shows whatever another founder's run is doing
        png = rt.hub.latest_screenshot()
        if png is None:
            raise NotFound("no screenshot yet: the desktop agent has not looked at the screen")
        return Response(content=png, media_type="image/png", headers={"Cache-Control": "no-store"})

    # The pause lives in the hub: it holds before any agent has used the desktop and across a mode change, and
    # pressing Pause or Stop never starts a desktop (so it cannot fail on a sandbox that will not start).
    @r.post("/v1/devices/desktop/pause")
    def desktop_pause(founder_id: str = Depends(founder)) -> dict[str, Any]:
        paused = device(lambda: rt.hub.pause_desktop("the founder pressed pause in the Workbench."))
        return {"paused": paused, "mode": rt.hub.desktop_mode}

    @r.post("/v1/devices/desktop/resume")
    def desktop_resume(founder_id: str = Depends(founder)) -> dict[str, Any]:
        operator(founder_id)
        return {"paused": device(rt.hub.resume_desktop), "mode": rt.hub.desktop_mode}

    @r.post("/v1/devices/desktop/stop")
    def desktop_stop(founder_id: str = Depends(founder)) -> dict[str, Any]:
        paused = device(lambda: rt.hub.pause_desktop("the founder pressed stop in the Workbench.", stop=True))
        return {"paused": paused, "mode": rt.hub.desktop_mode}

    @r.post("/v1/devices/desktop/mode")
    def desktop_mode(body: ModeIn, founder_id: str = Depends(founder)) -> dict[str, Any]:
        operator(founder_id)
        if body.mode == "drive" and not rt.hub.drive_allowed:
            raise Conflict("drive mode is not allowed on this server (FF_DESKTOP_ALLOW_DRIVE=1)")
        if rt.kernel.leases.holder("desktop:0") is not None:
            raise Conflict("an agent holds the desktop now; stop it or wait before changing the mode")
        return {"mode": device(lambda: rt.hub.set_desktop_mode(body.mode))}

    @r.get("/v1/devices/browser/state")
    def browser_state(founder_id: str = Depends(founder)) -> dict[str, Any]:
        operator(founder_id)
        actor = rt.hub.browser_started()
        obs = actor.last_observation if actor is not None else None
        if obs is None:
            ok, reason = rt.hub.browser_available()
            raise Conflict(f"no browser: {reason}" if not ok else "the browser has not opened a page yet")
        return {"url": obs.get("url"), "title": obs.get("title"), "tabs": obs.get("tabs", []),
                "state_text": obs.get("state_text", "")}

    @r.get("/v1/devices/terminal/{session_id}/output")
    def terminal_output(session_id: str, after: int = 0, founder_id: str = Depends(founder)) -> dict[str, Any]:
        operator(founder_id)
        if rt.hub.terminals is None:
            raise NotFound("no workspace folder, so no terminal sessions")
        try:
            session = rt.hub.terminals.get(session_id)
        except ToolError as exc:
            raise NotFound(str(exc)) from None
        out = session.buffer.read(max(0, after))
        return {"text": out["text"], "next": out["next_offset"]}

    # ---- catalogue and leases -------------------------------------------------------------------

    @r.get("/v1/catalog")
    def catalog(founder_id: str = Depends(founder)) -> dict[str, Any]:
        return rt.catalog(founder_id)

    @r.get("/v1/leases")
    def leases(founder_id: str = Depends(founder)) -> list[dict[str, Any]]:
        operator(founder_id)   # names every founder's running tasks
        return rt.leases()

    # ---- v1.01: the office (docs/V1_01_API.md) ---------------------------------------------------
    # Pause, flag and resume are for every founder (stopping an agent never needs a permission, and resume
    # follows the same rule); a run, goal or line of another founder's task is never shown.
    ctl = rt.controls

    @r.get("/v1/agents/live")
    def agents_live(founder_id: str = Depends(founder)) -> list[dict[str, Any]]:
        return ctl.live(founder_id)

    @r.post("/v1/agents/{name}/pause")
    def agent_pause(name: str, founder_id: str = Depends(founder)) -> dict[str, Any]:
        if rt.production:
            operator(founder_id)
        return {"status": ctl.pause(name)["status"]}

    @r.post("/v1/agents/{name}/resume")
    def agent_resume(name: str, founder_id: str = Depends(founder)) -> dict[str, Any]:
        if rt.production:
            operator(founder_id)
        return {"status": ctl.resume(name)["status"]}

    @r.post("/v1/agents/{name}/flag")
    def agent_flag(name: str, body: FlagIn | None = None, founder_id: str = Depends(founder)) -> dict[str, Any]:
        if rt.production:
            operator(founder_id)
        return ctl.flag(name, body.note if body else None, founder_id)

    @r.post("/v1/agents/{name}/chat")
    def agent_chat(name: str, body: TextIn, founder_id: str = Depends(founder)) -> dict[str, Any]:
        return ctl.chat(name, body.text, founder_id)

    @r.get("/v1/agents/{name}/availability")
    def agent_availability(name: str, founder_id: str = Depends(founder)) -> dict[str, Any]:
        return ctl.availability(name)

    @r.post("/v1/commands")
    def commands(body: CommandIn, founder_id: str = Depends(founder)) -> dict[str, Any]:
        return ctl.command(founder_id, body.text, body.business_id)

    @r.get("/v1/route/preview")
    def route_preview(text: str, business_id: str | None = None, founder_id: str = Depends(founder)) -> dict[str, Any]:
        if not text.strip() or len(text) > 4000:
            raise StoreError("text must be 1-4000 characters")
        return ctl.route_preview(founder_id, text, business_id)

    @r.get("/v1/cost")
    def cost(founder_id: str = Depends(founder)) -> dict[str, Any]:
        if rt.production:
            operator(founder_id)
        return ctl.cost()

    @r.get("/v1/correspondence")
    def correspondence(founder_id: str = Depends(founder)) -> list[dict[str, Any]]:
        from ff.kernel._db import iso_z
        items = []
        for run in rt.store.runs_of(founder_id, 20):
            items.extend({**msg, "run_id": run.id} for msg in rt.office_store.run_messages(run.id))
            if run.final and run.finished_at and any(d["decision"] == "Assembly line" for d in run.route):
                items.append({"id":"assembly-"+run.id, "run_id":run.id, "to":"You",
                              "from":"Personal Assistant" if run.status=="completed" else "Conductor",
                              "kind":"Assembly · "+run.status, "summary":run.error or run.answer or run.status,
                              "created_at":iso_z(run.finished_at)})
        return items

    @r.post("/v1/projects/archive")
    def project_archive(body: ArchiveIn, founder_id: str = Depends(founder)) -> dict[str, str]:
        from fastapi import HTTPException
        from .projects import archive
        try:
            data = archive(body.files)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"id": rt.office_store.add_report(founder_id, None, "Workspace", body.name, "zip", data)}

    @r.get("/v1/projects/snapshots/{report_id}")
    def project_snapshot(report_id: str, founder_id: str = Depends(founder)) -> Response:
        from io import BytesIO
        from zipfile import ZipFile
        from fastapi.responses import JSONResponse
        rep = ctl.report(founder_id, report_id)
        if rep["agent"] != "Workspace" or rep.get("run_id") or rep["format"] != "zip":
            raise NotFound("No workspace snapshot")
        with ZipFile(BytesIO(rep["content"])) as z:
            if len(z.filelist) > 100 or sum(i.file_size for i in z.filelist) > 1_000_000:
                raise Conflict("Snapshot exceeds the workspace limit")
            files = {i.filename: z.read(i).decode("utf-8") for i in z.filelist}
        return JSONResponse({"name": rep["title"], "files": files}, headers={"Cache-Control":"no-store"})

    @r.get("/v1/reports")
    def reports(founder_id: str = Depends(founder)) -> list[dict[str, Any]]:
        return ctl.reports(founder_id)

    @r.get("/v1/reports/{report_id}", response_class=Response)
    def report_file(report_id: str, founder_id: str = Depends(founder)) -> Response:
        from .controls import CONTENT_TYPES
        rep = ctl.report(founder_id, report_id)
        name = "".join(ch if ch.isalnum() or ch in "-_ " else "-" for ch in rep["title"]).strip()[:60] or "report"
        return Response(content=rep["content"], media_type=CONTENT_TYPES.get(rep["format"], "application/octet-stream"),
                        headers={"Content-Disposition": f'attachment; filename="{name}.{rep["format"]}"',
                                 "Cache-Control": "no-store"})

    @r.post("/v1/reports/{report_id}/read")
    def report_read(report_id: str, founder_id: str = Depends(founder)) -> dict[str, Any]:
        ctl.report(founder_id, report_id)
        rt.office_store.mark_read(report_id)
        return {"id": report_id, "read": True}

    @r.get("/v1/voice")
    def voice(founder_id: str = Depends(founder)) -> dict[str, Any]:
        return ctl.voice()

    @r.post("/v1/voice/transcribe")
    def transcribe(audio: UploadFile = File(...), lang: str | None = Form(default=None),
                   founder_id: str = Depends(founder)) -> dict[str, Any]:
        data = audio.file.read(25 * 1024 * 1024 + 1)
        if len(data) > 25 * 1024 * 1024:
            raise Conflict("the recording is over 25 MB")
        return ctl.transcribe(data, lang)

    @r.get("/v1/notify")
    def notify(founder_id: str = Depends(founder)) -> dict[str, Any]:
        return ctl.notify_info()

    @r.post("/v1/notify/test")
    def notify_test(founder_id: str = Depends(founder)) -> dict[str, Any]:
        operator(founder_id)
        return ctl.notify_test()

    return r

"""Founder-scoped company work orders. Each department owns a separate memory stream."""

import base64
import csv
from decimal import Decimal
from email.message import EmailMessage
from email.policy import SMTP
import hashlib
from io import BytesIO, StringIO
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from zipfile import ZipFile

from PIL import Image, ImageOps
from sqlalchemy import Column, Integer, String, Text, Table, MetaData, insert, select
from ff.agentsys.store import new_id
from ff.kernel._db import utcnow, iso_z
from ff.tools.spec import ToolError
from .agents import TEAMS
from .office_store import reports, messages
from .projects import bundle

meta = MetaData()
entries = Table(
    "factory_entries",
    meta,
    Column("id", Integer, primary_key=True),
    Column("owner", String(40), index=True, nullable=False),
    Column("business", String(64), index=True, nullable=False),
    Column("box", String(40), nullable=False),
    Column("kind", String(30), nullable=False),
    Column("agent", String(80), nullable=False),
    Column("body", Text, nullable=False),
    Column("stamp", String(40), nullable=False),
    Column("run", String(64), index=True),
    Column("receipt", String(100), unique=True),
)
SKILLS = {
    "brief": ("Scribe", "front", "Record the launch brief"),
    "build": (
        "Full-stack Builder",
        "engineering",
        "Build and check the portable inventory app",
    ),
    "post": ("Content Writer", "marketing", "Prepare a launch post for review"),
    "money": (
        "Financial Analyst",
        "finance",
        "Calculate revenue, expenses and net balance",
    ),
    "email": ("Operations Manager", "operations", "Draft the customer announcement"),
    "deliver": ("Scribe", "front", "Collect the handoffs and deliver the launch kit"),
}
COMMANDS = {
    "launch": list(SKILLS),
    "post": ["post"],
    "money": ["money"],
    "email": ["email"],
    "build": ["build"],
}
BOXES = {"shared": "Company", **{k: v[0] for k, v in TEAMS.items()}}


def parse(text):
    command, _, rest = text.strip().partition(" ")
    command = command.lower().lstrip("/")
    if command not in COMMANDS:
        raise ValueError("Unknown work order")
    parts = [s.strip() for s in rest.split("|")]
    if (
        len(parts)
        != {"launch": 4, "money": 3, "post": 2, "email": 2, "build": 1}[command]
    ):
        raise ValueError(
            "Use /launch Name | public announcement | revenue | expenses, /post Name | announcement, /money Name | revenue | expenses, /email Name | announcement or /build Name"
        )
    name = parts[0]
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9 _-]{0,47}", name):
        raise ValueError("Use a short public business name, letters and digits only.")
    copy = ""
    if command in ("launch", "post", "email"):
        copy = parts[1]
        if not 3 <= len(copy) <= 750:
            raise ValueError("Provide 3–750 characters of public launch copy.")
    out = {"name": name, "copy": copy, "steps": COMMANDS[command]}
    if command in ("launch", "money"):
        for key, value in zip(("revenue", "expenses"), parts[-2:]):
            if not re.fullmatch(r"[0-9]{1,12}(?:[.][0-9]{1,2})?", value):
                raise ValueError(
                    "Use positive INR amounts without commas, with at most two decimal places."
                )
            out[key] = value
    return out


def image_bytes(value):
    try:
        raw = base64.b64decode(value, validate=True)
        if len(raw) > 3000000:
            raise ValueError
        with Image.open(BytesIO(raw)) as im:
            if (
                im.format not in ("JPEG", "PNG", "WEBP")
                or im.width * im.height > 12000000
            ):
                raise ValueError
            im.thumbnail((1440, 1440))
            out = BytesIO()
            ImageOps.exif_transpose(im).convert("RGB").save(out, "JPEG", quality=87)
            return out.getvalue()
    except Exception as exc:
        raise ValueError(
            "Choose a JPEG, PNG or WebP under 3 MB and 12 megapixels."
        ) from exc


def export_dir(files):
    buf = BytesIO()
    with ZipFile(buf, "w", 8) as archive:
        for name, body in files.items():
            archive.writestr(name, body)
    with ZipFile(buf) as archive:
        if archive.testzip():
            raise ToolError("Delivery archive failed integrity check")
    return buf.getvalue()


class Factory:
    def __init__(self, rt):
        self.rt = rt
        self.store = rt.office_store
        with self.store.tx() as c:
            meta.create_all(c)
        self.tokens = {}
        self.lock = threading.Lock()

    def write(self, c, owner, business, box, kind, agent, text, run=None, receipt=None):
        if box not in BOXES:
            raise ValueError("Unknown department")
        c.execute(
            insert(entries).values(
                owner=owner,
                business=business or "",
                box=box,
                kind=kind,
                agent=agent,
                body=text[:1400],
                stamp=iso_z(utcnow()),
                run=run,
                receipt=receipt,
            )
        )

    def rows(
        self, owner, business, box=None, kind=None, run=None, limit=40, after=None
    ):
        q = select(entries).where(
            entries.c.owner == owner, entries.c.business == (business or "")
        )
        if box:
            q = q.where(entries.c.box == box)
        if kind:
            q = q.where(entries.c.kind.in_(kind))
        if run:
            q = q.where(entries.c.run == run)
        if after is not None:
            q = q.where(
                entries.c.id > after,
            )
        with self.store.read() as c:
            data = (
                c.execute(q.order_by(entries.c.id.desc()).limit(limit)).mappings().all()
            )
        return [
            {k: v for k, v in r.items() if k not in ("receipt", "owner", "business")}
            for r in data
        ]

    def memory(self, owner, business, team):
        if not business or team not in TEAMS:
            return {}
        result = {}
        for box in (team, "shared"):
            rows = self.rows(owner, business, box, ["goal"], limit=1) + self.rows(
                owner, business, box, ["note", "result"], limit=4
            )
            if rows:
                result[box] = [
                    f"{r['agent']} · {r['kind']} · {r['body'][:330]}" for r in rows
                ]
        return result

    def board(self, owner, business):
        return [
            {
                "id": box,
                "name": name,
                "goal": next(
                    (
                        r["body"]
                        for r in self.rows(owner, business, box, ["goal"], limit=1)
                    ),
                    "",
                ),
                "items": self.rows(owner, business, box, ["note", "result"], limit=10),
            }
            for box, name in BOXES.items()
        ]

    def ticket(self, owner, business):
        with self.lock:
            now = time.monotonic()
            self.tokens = {k: v for k, v in self.tokens.items() if v[2] > now}
            code = secrets.token_urlsafe(24)
            self.tokens[code] = (owner, business, now + 120)
            return code

    def console(self, run, agent, text):
        with self.store.tx() as c:
            self.write(
                c,
                run.founder_id,
                run.business_id,
                "engineering",
                "console",
                agent,
                text,
                run.id,
            )
        self.rt.kernel.events.append(
            run.id, "terminal_line", agent=agent, data={"text": text[:1400]}
        )

    def command(self, run, agent, cwd, args):
        # Only literal module arguments are supplied by the station. No user shell.
        self.console(run, agent, "$ python -I " + " ".join(args))
        with subprocess.Popen(
            [sys.executable, "-I", *args],
            cwd=cwd,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf8",
            errors="replace",
        ) as child:
            try:
                output, _ = child.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
                raise ToolError("Archive command timed out")
        self.console(
            run,
            agent,
            (output.strip()[:900] + "\n" if output else "")
            + "[exit "
            + str(child.returncode)
            + "]",
        )
        if child.returncode:
            raise ToolError("Archive subprocess failed")
        if self.rt._cancel_event(run.id).is_set():
            raise ToolError("Canceled")

    def artifact(self, run, key, agent, order):
        name = order["name"]
        copy = order["copy"]
        if key == "brief":
            return (
                "brief.md",
                f"# {name}\n\nPublic brief\n\n{copy}\n".encode(),
                "Launch brief recorded",
            )
        if key == "build":
            data, info = bundle(name, "stock")
            with tempfile.TemporaryDirectory(prefix="astra-") as tmp:
                folder = Path(tmp)
                with ZipFile(BytesIO(data)) as source:
                    for path in ("README.md", "index.html"):
                        (folder / path).write_bytes(source.read(path))
                self.command(
                    run,
                    agent,
                    tmp,
                    ["-m", "zipfile", "-c", "inventory.zip", "index.html", "README.md"],
                )
                self.command(run, agent, tmp, ["-m", "zipfile", "-t", "inventory.zip"])
                built = (folder / "inventory.zip").read_bytes()
                with ZipFile(BytesIO(built)) as z:
                    if z.testzip() or name.encode() not in z.read("index.html"):
                        raise ToolError("Invalid inventory app")
            return (
                "inventory.zip",
                built,
                "Inventory ZIP checked · SHA-256 "
                + hashlib.sha256(built).hexdigest()[:16],
            )
        if key == "post":
            body = f"{name} is here!\n\n{copy}\n\nMessage us for details.\n#{name.replace(' ', '').replace('-', '')} #NewLaunch\n"
            if order.get("draft"):
                body = order["draft"]
            if order.get("photo"):
                with self.store.read() as c:
                    photo = c.execute(
                        select(reports.c.content).where(
                            reports.c.id == order["photo"],
                            reports.c.founder_id == run.founder_id,
                            reports.c.format == "jpg",
                        )
                    ).scalar_one()
                return (
                    "campaign.zip",
                    export_dir({"caption.txt": body, "photo.jpg": photo}),
                    "Post and selected photo ready for review",
                )
            return (
                "caption.md",
                body.encode(),
                "Text post ready · attach a photo before publishing if needed",
            )
        if key == "money":
            income, cost = Decimal(order["revenue"]), Decimal(order["expenses"])
            buf = StringIO()
            csv.writer(buf).writerows(
                [
                    ["Item", "INR"],
                    ["Revenue", str(income)],
                    ["Expenses", str(cost)],
                    ["Net", f"{income - cost:.2f}"],
                ]
            )
            return (
                "finance.csv",
                buf.getvalue().encode(),
                f"Net INR {income - cost:.2f} from founder-supplied figures",
            )
        if key == "email":
            msg = EmailMessage(policy=SMTP)
            msg["Subject"] = f"Introducing {name}"
            msg["X-Unsent"] = "1"
            msg.set_content(
                order.get("draft")
                or f"Hello,\n\n{copy}\n\nReply with any questions.\n\nThe {name} team"
            )
            return (
                "announcement.eml",
                msg.as_bytes(),
                "Email prepared for human review · unsent",
            )
        with self.store.read() as c:
            parts = c.execute(
                select(reports.c.title, reports.c.content).where(
                    reports.c.founder_id == run.founder_id, reports.c.run_id == run.id
                )
            ).all()
        files = {title: data for title, data in parts}
        if len(files) != len(order["steps"]) - 1:
            raise ToolError("Missing handoff. Delivery stopped.")
        files["START-HERE.txt"] = (
            "Extract inventory.zip, then open index.html. Review the financial inputs and drafts before sharing. No email or post was sent."
        )
        return (
            name + "-launch.zip",
            export_dir(files),
            "Launch kit delivered to Inbox · drafts remain unsent",
        )

    def execute(self, ctx, args):
        run = self.rt.store.run(ctx.run_id)
        if (
            not run
            or run.final
            or run.phase.get("stage") != "company"
            or run.phase.get("child") != ctx.task_id
        ):
            raise ToolError("This tool requires an active, founder-issued work order.")
        phase = run.phase
        order = phase["order"]
        key = order["steps"][phase["cursor"]]
        agent, box, goal = SKILLS[key]
        if agent != ctx.agent or key != args["station"]:
            raise ToolError("Wrong department or station")
        receipt = run.id + "/" + key
        with self.store.read() as c:
            prev = c.execute(
                select(entries.c.body).where(entries.c.receipt == receipt)
            ).scalar_one_or_none()
        if prev:
            return {"summary": prev, "status": "done"}
        # The private department goal stays in the run, outside public files.
        brief = self.rt.store.loop(ctx.task_id).brief
        context = brief.get("context") or {}
        self.rt.kernel.events.append(
            run.id,
            "station_input",
            agent=agent,
            task_id=ctx.task_id,
            data={
                "station": key,
                "has_handoff": bool(context.get("handoff")),
                "memory_boxes": list(context.get("company_memory", {})),
            },
        )
        if brief.get("draft"):
            order = {**order, "draft": brief["draft"]}
        path, content, summary = self.artifact(run, key, agent, order)
        if self.rt._cancel_event(run.id).is_set():
            raise ToolError("Canceled")
        rid = new_id("rep")
        summary = order["name"] + " · " + summary
        with self.store.tx() as c:
            c.execute(
                insert(reports).values(
                    id=rid,
                    founder_id=run.founder_id,
                    run_id=run.id,
                    agent=agent,
                    title=path,
                    format=path.rsplit(".", 1)[1],
                    content=content,
                    read=False,
                    created_at=utcnow(),
                )
            )
            self.write(
                c,
                run.founder_id,
                run.business_id,
                box,
                "result",
                agent,
                summary,
                run.id,
                receipt,
            )
            public = order["name"] + " · " + goal + " ✓"
            self.write(
                c,
                run.founder_id,
                run.business_id,
                "shared",
                "result",
                agent,
                public,
                run.id,
            )
            nxt = phase["cursor"] + 1
            to = SKILLS[order["steps"][nxt]][0] if nxt < len(order["steps"]) else "You"
            mid = new_id("msg")
            c.execute(
                insert(messages).values(
                    id=mid,
                    run_id=run.id,
                    task_id=ctx.task_id,
                    sender=agent,
                    recipient=to,
                    kind="Work order",
                    summary=public[:200],
                    body=public,
                    created_at=utcnow(),
                )
            )
        self.rt.kernel.events.append(
            run.id,
            "report_dropped",
            task_id=ctx.task_id,
            agent=agent,
            data={"document_id": rid, "format": path.rsplit(".", 1)[1], "title": path},
        )
        self.rt.kernel.events.append(
            run.id,
            "message_sent",
            task_id=ctx.task_id,
            agent=agent,
            data={
                "from": agent,
                "to": to,
                "summary": public,
                "kind": "work order",
                "message_id": mid,
            },
        )
        return {"summary": summary, "report_id": rid, "status": "done"}

    def advance(self, run, root, phase):
        order = phase["order"]
        i = phase["cursor"]
        if phase.get("child"):
            child = self.rt.kernel.tasks.get(phase["child"])
            if not child.terminal:
                return
            if (
                child.state != "completed"
                or (child.result or {}).get("status") != "done"
            ):
                self.rt._end_run(
                    run,
                    root,
                    "failed",
                    answer=None,
                    error=child.state_reason or "Station failed",
                )
                return
            i += 1
        if i >= len(order["steps"]):
            self.rt._end_run(
                run, root, "completed", answer=child.result["summary"], error=None
            )
            return
        skill = order["steps"][i]
        agent, team, goal = SKILLS[skill]
        brief = {
            "objective": goal + " · " + order["name"],
            "skill": skill,
            "output_format": "Verified artifact",
            "done_when": "Saved to Inbox",
            "boundaries": "Draft only",
        }
        brief.update(
            paced=order.get("paced", False), assisted=order.get("assisted", False)
        )
        brief["context"] = {"public_goal": order.get("public_goal", "")}
        if order.get("chatgpt"):
            brief["chatgpt"] = True
        if i:
            brief["context"]["handoff"] = {
                "station": order["steps"][i - 1],
                "status": "done",
                "report_id": child.result.get("report_id"),
            }
        if self.rt._cancel_event(run.id).is_set():
            return
        self.rt._spawn(
            root.task_id, agent, brief, 0.45, phase=(run.id, {**phase, "cursor": i})
        )

    def audit(self, caller, kind, data):
        if not caller.business_id or kind not in ("tool_started", "tool_finished"):
            return
        tool = data.get("tool", "tool")
        if kind == "tool_started":
            line = f"→ {tool}"
        else:
            state = "ok" if data.get("ok") else data.get("status") or "failed"
            line = f"← {tool} · {state} · {data.get('ms', 0)} ms"
        with self.store.tx() as c:
            self.write(
                c,
                caller.founder_id,
                caller.business_id,
                "shared",
                "trace",
                caller.agent,
                line,
                caller.run_id,
            )

    def stream(self, owner, business, after=0):
        with self.store.read() as c:
            rows = c.execute(
                select(
                    entries.c.id,
                    entries.c.stamp,
                    entries.c.agent,
                    entries.c.body,
                    entries.c.run,
                    entries.c.kind,
                )
                .where(
                    entries.c.owner == owner,
                    entries.c.business == business,
                    entries.c.kind.in_(["console", "trace", "result"]),
                    ((entries.c.kind != "result") | (entries.c.box == "shared")),
                    entries.c.id > after,
                )
                .order_by(entries.c.id)
                .limit(150)
            ).mappings()
            return [dict(x) for x in rows]

    def issue(self, code):
        with self.lock:
            cred = self.tokens.pop(code, None)
            if not cred or cred[2] < time.monotonic() or len(cred) != 3:
                raise ValueError("Expired pairing code")
            key = secrets.token_urlsafe(32)
            self.tokens[key] = (*cred[:2], time.monotonic() + 1800, True)
            return key

    def follow(self, token, after):
        with self.lock:
            cred = self.tokens.get(token)
            if not cred or cred[2] < time.monotonic() or len(cred) != 4:
                raise ValueError("Pair again in Office")
        return self.stream(*cred[:2], after)


def install(router, rt, founder):
    from fastapi import Depends, HTTPException, Header
    from pydantic import BaseModel, Field

    service = rt.factory

    class Order(BaseModel):
        text: str = Field(min_length=1, max_length=1400)
        business_id: str = Field(min_length=1, max_length=40)
        assisted: bool = False
        chatgpt: bool = False
        paced: bool = False
        public_goal: str = Field(default="", max_length=500)
        photo: str | None = Field(default=None, max_length=4100000)

    class Pair(BaseModel):
        code: str = Field(max_length=64)

    def check(owner, bid):
        if not bid:
            raise HTTPException(400, "Select a business")
        rt.agents.svc.store.authorize(owner, bid)

    @router.post("/v1/factory/order")
    def start(body: Order, owner: str = Depends(founder)):
        check(owner, body.business_id)
        try:
            order = parse(body.text)
            if body.chatgpt and not {"post", "email"}.intersection(order["steps"]):
                raise ValueError("ChatGPT plan usage is available for public drafts only.")
            if body.chatgpt and (not body.assisted or rt.chatgpt is None):
                raise ValueError("Connect ChatGPT in the desktop office first.")
            if body.assisted and not body.chatgpt and rt.models.provider.name == "scripted":
                raise ValueError(
                    "Configure a model provider before enabling AI drafts."
                )
            order.update(
                assisted=body.assisted, chatgpt=body.chatgpt, paced=body.paced, public_goal=body.public_goal
            )
            if body.photo:
                if "post" not in order["steps"]:
                    raise ValueError("Photos belong to marketing tasks")
                photo = image_bytes(body.photo)
                order["photo"] = rt.office_store.add_report(
                    owner, None, "Founder", order["name"] + " photo", "jpg", photo
                )
            return rt.start_run(owner, body.text, body.business_id, None, order=order)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.get("/v1/factory/board")
    def board(business_id: str, owner: str = Depends(founder)):
        check(owner, business_id)
        runs = [
            {
                "id": r.id,
                "text": r.text[:150],
                "status": rt.status_of(r),
                "error": r.error,
                "answer": (r.answer or "")[:300],
            }
            for r in rt.store.runs_of(owner, 100)
            if r.business_id == business_id
        ][:20]
        return {
            "boxes": service.board(owner, business_id),
            "runs": runs,
            "provider": rt.models.provider.name,
            "chatgpt": rt.chatgpt is not None,
            "operator": rt.config.code_allowed(owner),
            "daily_limit": rt.daily_tokens,
            "workspace": rt.hub.root.name
            if rt.config.code_allowed(owner) and rt.hub.root
            else None,
        }

    @router.post("/v1/factory/ticket")
    def ticket(business_id: str, owner: str = Depends(founder)):
        check(owner, business_id)
        return {"code": service.ticket(owner, business_id)}

    @router.post("/v1/factory/pair")
    def pair(body: Pair):
        try:
            return {"key": service.issue(body.code)}
        except ValueError as exc:
            raise HTTPException(403, "Pairing denied") from exc

    @router.get("/v1/factory/follow")
    def follow(after: int = 0, x_astra_monitor: str = Header(default="")):
        try:
            return service.follow(x_astra_monitor, max(0, after))
        except ValueError as exc:
            raise HTTPException(403, "Pair again in Office") from exc

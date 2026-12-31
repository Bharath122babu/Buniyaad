// v1.01's pure parts (docs/V1_01_PLAN.md sections 6, 7, 12 and 13): roles from the catalogue, the comms graph,
// temporary copies and their spare desks, what the live state and the new events become in the office (goal
// boards, pauses, pins, messages walked along allowed edges, refusals, dropped files, the phone, every recovery
// visual), her calls and chat replies, the command box, speech, and the store's new marks. The recorded v1.01
// /code run where it shows it; events shaped exactly as backend/ff/runtime emits them where no run does.
import { describe, expect, it } from "vitest";

import type { LiveAgent, Run, RunEvent } from "../../lib/api/runtime";
import { catalog, code, codeV101, replay, summary } from "./__fixtures__/fixtures";
import { COMMANDS, commandEffect, completions } from "./state/commands";
import { canMessage, commsGraph } from "./state/comms";
import { buildOfficeLayout } from "./state/layout";
import { liveCopies, spareDeskOf } from "./state/live";
import { CALL_DWELL, createCopyActor, goalFor, goalForCopy } from "./state/motion";
import { deriveOffice, type OfficeInput } from "./state/reducer";
import { CONDUCTOR, delivererOf, deskAgent, rolesOf } from "./state/roles";
import { markInFeed, useOffice, REPLY_MS } from "./state/store";
import { pickVoice, speechLang, sttMode } from "./state/voice";

const layout = buildOfficeLayout(catalog);
const roles = rolesOf(catalog);
const none = { trips: new Set<string>(), delivered: new Set<string>(), read: new Set<string>(), played: new Set<string>() };
const RUN = codeV101.run.run_id;

function input(runs: { run: Run; events: RunEvent[] }[], over: Partial<OfficeInput> = {}): OfficeInput {
  return {
    catalog,
    runs: runs.map((r) => summary(r.run)),
    details: Object.fromEntries(runs.map((r) => [r.run.run_id, r.run])),
    events: Object.fromEntries(runs.map((r) => [r.run.run_id, r.events])),
    approvals: [],
    history: {},
    seen: none,
    ...over,
  };
}
const task = (agent: string) => codeV101.run.tasks.find((t) => t.agent === agent)!.task_id;
const seqOf = (kind: string, agent: string) => codeV101.events.find((e) => e.kind === kind && e.agent === agent)!.seq;

/** The v1.01 /code run at `seq` with extra events appended (seq after the last, at the last's time). */
function withEvents(seq: number, extra: Omit<RunEvent, "seq" | "at" | "cause_seq">[]) {
  const r = replay(codeV101, seq);
  const last = r.events[r.events.length - 1]!;
  return { run: r.run, events: [...r.events, ...extra.map((e, i) => ({ ...e, seq: last.seq + i + 1, at: last.at, cause_seq: null }))] };
}
/** While the Backend Builder works (its delegation walked), with these events after. */
const building = (extra: Omit<RunEvent, "seq" | "at" | "cause_seq">[]) => withEvents(seqOf("goal_set", "Backend Builder"), extra);
const walked = new Set(codeV101.events.filter((e) => e.kind === "delegated").map((e) => `handoff:${RUN}:${e.seq}`));
const ev = (agent: string, kind: string, data: Record<string, unknown>, taskId: string | null = task(agent)) => ({ task_id: taskId, agent, kind, data });
const row = (agent: string, over: Partial<LiveAgent> = {}): LiveAgent => ({ agent, copy: 0, status: "idle", run_id: null, task_id: null, goal: null, last_line: "", temp: false, pinned: false, queued: 0, ...over });

describe("roles from the catalogue", () => {
  it("names the Orchestrator, the Personal Assistant, the Verifier and each team's lead; the Conductor is drawn at the Orchestrator's desk", () => {
    expect(roles).toMatchObject({ orchestrator: "Orchestrator", assistant: "Personal Assistant", verifier: "Verifier" });
    expect(roles.leads).toEqual({ front: "Personal Assistant", engineering: "Engineering Lead", marketing: "Marketing Lead", finance: "Finance Lead", operations: "Operations Manager" });
    expect([deskAgent(CONDUCTOR, roles), deskAgent("Scribe", roles)]).toEqual(["Orchestrator", "Scribe"]);
    // The Personal Assistant wrote her answer, so it brings it; a run without one is brought by its lead.
    expect(delivererOf(codeV101.run, roles)).toBe("Personal Assistant");
    const noPa = { ...codeV101.run, tasks: codeV101.run.tasks.filter((t) => t.agent !== "Personal Assistant") };
    expect(delivererOf(noPa, roles)).toBe("Engineering Lead");
  });
});

describe("the comms graph", () => {
  const g = commsGraph(catalog.comms);
  it("allows only the catalogue's edges, one way each", () => {
    expect(canMessage(g, "Engineering Lead", "Backend Builder")).toBe(true);
    expect(canMessage(g, "Personal Assistant", "Orchestrator")).toBe(true);
    // Workers do not talk across teams, and builders do not message the Orchestrator.
    expect(canMessage(g, "Backend Builder", "Marketing Lead")).toBe(false);
    expect(canMessage(g, "Backend Builder", "Orchestrator")).toBe(false);
    expect(canMessage(g, "Scribe", "Scribe")).toBe(false);
    expect(canMessage(g, "Scribe", "Personal Assistant")).toBe(true);
    expect(canMessage(g, "Scribe", "Orchestrator")).toBe(false);
  });
});

describe("temporary copies", () => {
  it("gives each copy above the first its own spare desk in its agent's room and bay, the same whatever else comes or goes", () => {
    const ids = new Set(layout.spares.map((d) => d.id));
    for (const a of catalog.agents) {
      for (let c = 1; c < a.max_copies; c++) {
        const id = spareDeskOf(catalog, a.name, c);
        if (id === null) continue;
        expect(ids.has(id), `${a.name}#${c}`).toBe(true);
        const desk = layout.spares.find((d) => d.id === id)!;
        expect([desk.roomId, desk.bay], `${a.name}#${c}`).toEqual([a.room, a.bay]);
      }
    }
    // Two copies never share a desk.
    const taken = catalog.agents.flatMap((a) => Array.from({ length: a.max_copies - 1 }, (_, i) => spareDeskOf(catalog, a.name, i + 1))).filter(Boolean);
    expect(new Set(taken).size).toBe(taken.length);
    // Copy 0 is the fixed one, and nothing above max_copies has a desk.
    expect(spareDeskOf(catalog, "Backend Builder", 0)).toBeNull();
    expect(spareDeskOf(catalog, "Backend Builder", 2)).toBeNull();
    expect(spareDeskOf(catalog, "Nobody", 1)).toBeNull();
  });

  it("draws the live temporary copies, walking in when spawned while she watched, and keeps a retired one until it is out of the door", () => {
    const live = [row("Backend Builder"), row("Backend Builder", { copy: 1, temp: true, status: "working", last_line: "reading calc.py" }), row("Verifier", { copy: 2, temp: true, status: "setting_up" })];
    const copies = liveCopies(live, catalog, new Set(["Verifier#2"]), [{ id: "leave:r:9", agent: "QA Tester", copy: 1 }]);
    expect(copies.map((c) => [c.key, c.status, c.arriving, c.leaving])).toEqual([
      ["Backend Builder#1", "working", false, null],
      ["QA Tester#1", "idle", false, "leave:r:9"],
      ["Verifier#2", "setting_up", true, null],
    ]);
    expect(copies[0]!.deskId).toBe(spareDeskOf(catalog, "Backend Builder", 1));
    expect(copies[0]!.lastLine).toBe("reading calc.py");
    // A copy still listed is not leaving, whatever the events say.
    expect(liveCopies(live, catalog, new Set(), [{ id: "leave:r:1", agent: "Backend Builder", copy: 1 }]).find((c) => c.key === "Backend Builder#1")!.leaving).toBeNull();
  });

  it("walks in from the door to its spare desk, and out to the door when it leaves (reported once it is there)", () => {
    const deskId = spareDeskOf(catalog, "Backend Builder", 1)!;
    const desk = layout.spares.find((d) => d.id === deskId)!;
    const arriving = createCopyActor({ key: "Backend Builder#1", deskId, arriving: true }, layout);
    expect([arriving.x, arriving.z, arriving.sit]).toEqual([layout.door.x, layout.door.z, 0]);
    const seated = createCopyActor({ key: "Backend Builder#1", deskId, arriving: false }, layout);
    expect([seated.x, seated.z, seated.sit]).toEqual([desk.seat.x, desk.seat.z, 1]);
    expect(goalForCopy({ key: "Backend Builder#1", deskId, leaving: null }, layout)).toMatchObject({ x: desk.seat.x, z: desk.seat.z, pose: "sit", tripId: null });
    expect(goalForCopy({ key: "Backend Builder#1", deskId: null, leaving: "leave:r:9" }, layout)).toMatchObject({ x: layout.door.x, z: layout.door.z, tripId: "leave:r:9" });
    expect(goalForCopy({ key: "X#1", deskId: null, leaving: null }, layout)).toBeNull();
  });

  it("spawned and retired events become copies in the derived office, and a retired copy's walk out is dropped once seen", () => {
    const run = withEvents(seqOf("goal_set", "Backend Builder"), [
      { task_id: null, agent: "Backend Builder", kind: "agent_spawned", data: { agent: "Backend Builder", copy: 1 } },
      { task_id: null, agent: "QA Tester", kind: "agent_retired", data: { agent: "QA Tester", copy: 1 } },
    ]);
    const s = deriveOffice(input([run], { live: [row("Backend Builder", { copy: 1, temp: true, status: "working" })] }));
    expect(s.copies.map((c) => [c.key, c.arriving, c.leaving !== null])).toEqual([["Backend Builder#1", true, false], ["QA Tester#1", false, true]]);
    const out = s.copies.find((c) => c.leaving)!.leaving!;
    expect(deriveOffice(input([run], { live: [], seen: { ...none, trips: new Set([out]) } })).copies.map((c) => c.key)).toEqual([]);
    // Before the office opened (history): no walk in, no walk out.
    const h = deriveOffice(input([run], { live: [row("Backend Builder", { copy: 1, temp: true, status: "working" })], history: { [RUN]: "all" } }));
    expect(h.copies.map((c) => [c.key, c.arriving, c.leaving])).toEqual([["Backend Builder#1", false, null]]);
    // A copy at work counts as working.
    expect(s.counts.working).toBe(deriveOffice(input([run])).counts.working + 1);
  });
});

describe("the live state of each agent", () => {
  it("puts its goal board, pin, queue and last line on the agent, and a paused agent leans back", () => {
    const goal = { text: "fix the bug in calc.py", done_criteria: ["the tests pass"], step: "read calc.py", drift: "warn" as const, checked_at: "2026-12-30T00:00:00Z" };
    const run = replay(codeV101, seqOf("goal_set", "Backend Builder"));
    const live = [row("Backend Builder", { status: "paused", goal, pinned: true, queued: 2, last_line: "holding" })];
    const s = deriveOffice(input([run], { live, seen: { ...none, trips: walked } }));
    expect(s.agents["Backend Builder"]).toMatchObject({ kind: "paused", bubble: { key: "paused" }, goal, pinned: true, queued: 2, lastLine: "holding" });
    // Paused is drawn seated at the desk.
    expect(goalFor(s.agents["Backend Builder"]!, layout)).toMatchObject({ pose: "sit", x: layout.deskByAgent["Backend Builder"]!.seat.x });
    // Waiting for her goes before a pause (a flag both pauses and asks her).
    const asks = { ...run, run: { ...run.run, tasks: run.run.tasks.map((t) => (t.agent === "Backend Builder" ? { ...t, state: "input_required" as const } : t)) } };
    const flagged = deriveOffice(input([asks], { live, seen: { ...none, trips: walked } }));
    expect(flagged.agents["Backend Builder"]!.kind).toBe("waiting");
  });
});

describe("messages between agents", () => {
  it("message_sent along an allowed edge is walked over by the sender, with what it is about; the walk ends once", () => {
    const run = building([ev("Engineering Lead", "message_sent", { from: "Engineering Lead", to: "Backend Builder", kind: "question", summary: "which test fails?", message_id: "m1", delivered: true })]);
    const s = deriveOffice(input([run], { seen: { ...none, trips: walked } }));
    const id = `msg:${RUN}:${run.events.at(-1)!.seq}`;
    expect(s.agents["Engineering Lead"]).toMatchObject({ kind: "handoff", trip: { id, to: "Backend Builder" }, bubble: { key: "message", agent: "Backend Builder", summary: "which test fails?" } });
    expect(s.messages.map((m) => [m.from, m.to, m.kind])).toEqual([["Engineering Lead", "Backend Builder", "question"]]);
    expect(deriveOffice(input([run], { seen: { ...none, trips: new Set([...walked, id]) } })).agents["Engineering Lead"]!.kind).not.toBe("handoff");
  });

  it("never walks a message along an edge the graph does not have; a refused one is a 'not allowed' sign, played once", () => {
    const run = building([
      ev("Backend Builder", "message_sent", { from: "Backend Builder", to: "Marketing Lead", kind: "question", summary: "x" }),
      ev("Backend Builder", "message_refused", { from: "Backend Builder", to: "Marketing Lead", reason: "edge_not_allowed" }),
    ]);
    const s = deriveOffice(input([run], { seen: { ...none, trips: walked } }));
    expect(s.agents["Backend Builder"]!.kind).not.toBe("handoff");
    const sign = s.flashes.find((f) => f.kind === "refusal")!;
    expect(sign).toMatchObject({ agent: "Backend Builder", target: "Marketing Lead" });
    expect(deriveOffice(input([run], { seen: { ...none, trips: walked, played: new Set([sign.id]) } })).flashes).toEqual([]);
  });

  it("report_dropped: the agent walks the file to her tray (a 'file' document with its format); before she came it is already there", () => {
    const run = building([ev("Backend Builder", "report_dropped", { document_id: "rep_1", format: "pdf", title: "What I changed" })]);
    const s = deriveOffice(input([run], { seen: { ...none, trips: walked } }));
    const doc = s.documents.find((d) => d.kind === "file")!;
    expect(doc).toMatchObject({ id: "report:rep_1", agent: "Backend Builder", format: "pdf", reportId: "rep_1", title: "What I changed", delivered: false });
    expect(s.agents["Backend Builder"]).toMatchObject({ kind: "delivering", trip: { docIds: ["report:rep_1"] } });
    // Its read mark is the server's (the inbox's Files): not in the office's unread count.
    const there = deriveOffice(input([run], { seen: { ...none, trips: walked, delivered: new Set(["report:rep_1"]) } }));
    expect(there.counts.unread).toBe(0);
    expect(deriveOffice(input([run], { history: { [RUN]: "all" } })).documents.find((d) => d.kind === "file")!.delivered).toBe(true);
  });

  it("phone_sent lights the phone dock once (the event names a topic, never a destination)", () => {
    const run = building([ev("Personal Assistant", "phone_sent", { topic: "approval" }, null)]);
    const f = deriveOffice(input([run])).flashes.filter((x) => x.kind === "phone");
    expect(f).toHaveLength(1);
    expect(f[0]!.agent).toBe("Personal Assistant");
    expect(deriveOffice(input([run], { history: { [RUN]: "all" } })).flashes).toEqual([]);
  });
});

describe("recovery in the office (docs/V1_01_PLAN.md section 12)", () => {
  const at = (extra: Omit<RunEvent, "seq" | "at" | "cause_seq">[]) => deriveOffice(input([building(extra)], { seen: { ...none, trips: walked } })).agents["Backend Builder"]!;
  const bb = (kind: string, data: Record<string, unknown>) => ev("Backend Builder", kind, data);

  it("a failed model call: it drums its fingers with a 'retrying' bubble until the next call", () => {
    expect(at([bb("model_retry", { attempt: 1, wait_s: 0.5, reason: "timeout" })])).toMatchObject({ bubble: { key: "retrying" }, tapping: true, thinking: null });
    expect(at([bb("recovery", { kind: "model_failure", action: "fallback", tier: "cheap", error: "5xx" })]).bubble).toEqual({ key: "retrying" });
    expect(at([bb("model_retry", { attempt: 1 }), bb("model_called", { tier: "cheap" })]).bubble).not.toEqual({ key: "retrying" });
  });

  it("a malformed call repaired: a head shake with 'fixing my call', played once", () => {
    const run = building([bb("recovery", { kind: "malformed_call", action: "repaired", fixes: ["json"] })]);
    const s = deriveOffice(input([run], { seen: { ...none, trips: walked } }));
    const g = s.gestures.find((x) => x.agent === "Backend Builder")!;
    expect(g.kind).toBe("fix");
    expect(deriveOffice(input([run], { seen: { ...none, trips: walked, played: new Set([g.id]) } })).gestures.filter((x) => x.agent === "Backend Builder")).toEqual([]);
  });

  it("a doom loop escalated: a red '!' on its monitor until a call succeeds", () => {
    expect(at([bb("recovery", { kind: "doom_loop", action: "escalated", to: "Engineering Lead" })]).monitorAlert).toBe(true);
    expect(at([bb("recovery", { kind: "doom_loop", action: "escalated" }), bb("tool_finished", { call_id: "c", ok: true })]).monitorAlert).toBe(false);
  });

  it("a stuck or crashed task handed to a fresh copy: the agent's body walks back in from the door (a 'respawn', played once)", () => {
    const s = deriveOffice(input([building([bb("recovery", { kind: "stuck", action: "handoff", copy: 1, handoffs: 1, why: "stuck" })])], { seen: { ...none, trips: walked } }));
    expect(s.gestures.find((g) => g.agent === "Backend Builder")!.kind).toBe("respawn");
  });

  it("budget used up: it waits with a 'budget' card until it is raised", () => {
    expect(at([bb("recovery", { kind: "budget", action: "paused", dimension: "tokens" })])).toMatchObject({ budget: true, bubble: { key: "budget" } });
    expect(at([bb("recovery", { kind: "budget", action: "paused" }), bb("recovery", { kind: "budget", action: "raised", tokens: 10000 })]).budget).toBe(false);
  });

  it("a provider outage: 'waiting for network' until its next model call", () => {
    expect(at([bb("recovery", { kind: "provider_outage", action: "circuit_open", provider: "openai", open_s: 30 })])).toMatchObject({ outage: true, bubble: { key: "outage" } });
    expect(at([bb("recovery", { kind: "provider_outage", action: "queued", wait_s: 3 }), bb("model_called", { tier: "cheap" })]).outage).toBe(false);
  });

  it("drift: the goal board flashes (a failed goal check or a drift escalation), once", () => {
    const run = building([bb("goal_checked", { drift: "off", how: "overlap 0.05", step: "edit README" }), bb("goal_checked", { drift: "ok" })]);
    const flashes = deriveOffice(input([run])).flashes.filter((f) => f.kind === "drift");
    expect(flashes.map((f) => f.agent)).toEqual(["Backend Builder"]);
    expect(deriveOffice(input([building([bb("recovery", { kind: "drift", action: "escalated", to: "Engineering Lead" })])])).flashes.map((f) => f.kind)).toEqual(["drift"]);
  });

  it("a bad code change reverted: the builder tears up a page", () => {
    const s = deriveOffice(input([building([bb("recovery", { kind: "bad_code_change", action: "reverted", checkpoint: "abc" })])], { seen: { ...none, trips: walked } }));
    expect(s.gestures.find((g) => g.agent === "Backend Builder")!.kind).toBe("tear");
  });

  it("a lost device restarted: its rack goes amber, then green; a bad deploy rolled back: the deploy rack goes red, then green", () => {
    const run = building([
      bb("recovery", { kind: "lost_device", device: "terminal", action: "replayed", step: "fs.read" }),
      ev("DevOps Deployer", "recovery", { kind: "bad_deploy", action: "rolled_back", file: "compose.yml" }, null),
    ]);
    expect(deriveOffice(input([run])).flashes.map((f) => [f.kind, f.target])).toEqual([["restart", "terminal"], ["rollback", "deploy"]]);
  });
});

describe("her calls and chats", () => {
  it("/call: the agent walks to a step from where she stood, faces her, stays a while, and goes back once the walk is reported", () => {
    const calls = [{ id: "call:Verifier:1", agent: "Verifier", x: 10, z: 12 }];
    const s = deriveOffice(input([], { calls }));
    expect(s.agents.Verifier).toMatchObject({ kind: "visiting", trip: { id: "call:Verifier:1", kind: "call", at: { x: 10, z: 12 } }, bubble: { key: "called" } });
    const g = goalFor(s.agents.Verifier!, layout)!;
    expect(Math.hypot(g.x - 10, g.z - 12)).toBeCloseTo(1.1, 6);
    expect([g.pose, g.dwell, g.tripId]).toEqual(["stand", CALL_DWELL, "call:Verifier:1"]);
    expect(g.facing).toBeCloseTo(Math.atan2(10 - g.x, 12 - g.z), 6);
    expect(deriveOffice(input([], { calls, seen: { ...none, trips: new Set(["call:Verifier:1"]) } })).agents.Verifier!.kind).toBe("idle");
  });

  it("her latest chat reply is on the agent (a bubble over its head)", () => {
    expect(deriveOffice(input([], { replies: { Scribe: "On it." } })).agents.Scribe!.reply).toBe("On it.");
  });
});

describe("the command box", () => {
  const agents = catalog.agents.map((a) => a.name);
  it("completes the commands, then an agent name after a command that takes one", () => {
    expect(completions("/", agents)).toHaveLength(8);
    expect(completions("/p", agents)).toEqual(["/pin ", "/pause ", "/project "]);
    expect(completions("/go", agents)).toEqual(["/goals "]);
    expect(completions("/go f", agents)).toEqual(["/go Frontend Builder", "/go Full-stack Builder", "/go Finance Lead", "/go Financial Analyst"]);
    expect(completions("/ask sc", agents)).toEqual(["/ask Scribe "]);
    expect(completions("/go Scribe", agents)).toEqual([]);
    expect(completions("/status x", agents)).toEqual([]);
    expect(completions("fix the bug", agents)).toEqual([]);
    expect(COMMANDS.map((c) => c.name)).toEqual(["/go", "/call", "/ask", "/assign", "/pin", "/unpin", "/pause", "/resume", "/stop", "/status", "/goals", "/inbox", "/team", "/route", "/cost", "/help", "/project"]);
  });

  it("moves her only to an available agent, brings an agent only when it is coming, hands a started run to the Orchestrator", () => {
    expect(commandEffect({ ok: true, kind: "go", result: { agent: "Scribe", available: true }, message: "" })).toEqual({ kind: "go", agent: "Scribe" });
    expect(commandEffect({ ok: true, kind: "go", result: { agent: "Scribe", available: false, reason: "busy" }, message: "Scribe is busy." })).toEqual({ kind: "none" });
    expect(commandEffect({ ok: true, kind: "call", result: { agent: "Verifier", coming: true }, message: "" })).toEqual({ kind: "call", agent: "Verifier" });
    expect(commandEffect({ ok: true, kind: "call", result: { agent: "Verifier", coming: false }, message: "" })).toEqual({ kind: "none" });
    expect(commandEffect({ ok: true, kind: "run", result: { run_id: "run_1" }, message: "" })).toEqual({ kind: "run", runId: "run_1" });
    expect(commandEffect({ ok: true, kind: "inbox", result: {}, message: "" })).toEqual({ kind: "inbox" });
    expect(commandEffect({ ok: false, kind: "go", result: { agent: "Nobody", available: true }, message: "no" })).toEqual({ kind: "none" });
  });
});

describe("speech", () => {
  it("listens with the browser's recognition when it has one, else the server's Whisper when installed, else not at all", () => {
    const whisper = { stt: "whisper" as const, whisper_available: true, languages: ["en", "hi"] };
    expect(sttMode(true, undefined, false)).toBe("browser");
    expect(sttMode(false, whisper, true)).toBe("whisper");
    expect(sttMode(false, whisper, false)).toBe("none");
    expect(sttMode(false, { ...whisper, whisper_available: false }, true)).toBe("none");
    expect(sttMode(false, undefined, true)).toBe("none");
  });

  it("speaks in her language: the exact voice, else one of the language, else the default", () => {
    const voices = [{ lang: "en-US" }, { lang: "hi-IN" }, { lang: "en-IN" }];
    expect([speechLang("hi"), speechLang("en")]).toEqual(["hi-IN", "en-IN"]);
    expect(pickVoice(voices, "hi")).toEqual({ lang: "hi-IN" });
    expect(pickVoice(voices, "en")).toEqual({ lang: "en-IN" });
    expect(pickVoice([{ lang: "en-GB" }], "en")).toEqual({ lang: "en-GB" });
    expect(pickVoice([{ lang: "fr-FR" }], "hi")).toBeNull();
  });
});

describe("the store's v1.01 marks", () => {
  it("keeps walks out, messages and one-shot lights while their run is in the feed, and her calls and dropped files for the visit", () => {
    const feed = { runs: new Set(["r1"]), tasks: new Set<string>() };
    for (const id of ["msg:r1:4", "leave:r1:5", "refusal:r1:6", "phone:r1:7", "restart:r1:8", "rollback:r1:9", "drift:r1:10"]) expect(markInFeed(id, feed), id).toBe(true);
    for (const id of ["msg:r2:4", "phone:r2:7"]) expect(markInFeed(id, feed), id).toBe(false);
    expect(markInFeed("call:Verifier:1", feed)).toBe(true);
    expect(markInFeed("report:rep_1", feed)).toBe(true);
  });

  it("a call starts where she stands; replies fade after a while; a new visit forgets both", () => {
    const s = useOffice.getState();
    s.setYou(3, 4);
    s.setYou(3.2, 4.1); // under half a metre: not stored again
    expect(useOffice.getState().you).toEqual({ x: 3, z: 4 });
    s.call("Verifier");
    s.call("Verifier");
    expect(useOffice.getState().calls).toEqual([
      { id: "call:Verifier:1", agent: "Verifier", x: 3, z: 4 },
      { id: "call:Verifier:2", agent: "Verifier", x: 3, z: 4 },
    ]);
    s.reply("Scribe", "On it.");
    const at = useOffice.getState().replies.Scribe!.at;
    s.expireReplies(at + REPLY_MS - 1);
    expect(useOffice.getState().replies.Scribe?.text).toBe("On it.");
    s.expireReplies(at + REPLY_MS);
    expect(useOffice.getState().replies).toEqual({});
    s.reply("Scribe", "again");
    s.resetScene();
    expect([useOffice.getState().calls, useOffice.getState().replies]).toEqual([[], {}]);
  });
});

describe("the recorded v6 runs still read the same with the v1.01 roster", () => {
  it("the Conductor has no desk and no activity", () => {
    const s = deriveOffice(input([code], { history: { [code.run.run_id]: "all" } }));
    expect(s.agents.Conductor).toBeUndefined();
    expect(layout.deskByAgent.Conductor).toBeUndefined();
  });
});

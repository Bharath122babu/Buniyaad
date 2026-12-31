// What v6's richer office derives from the real events, beyond each agent's activity: task packets,
// gestures, lease waits, stuck and thinking, the Orchestrator at its board, the Orchestrator taking her paper
// and turning to the pod it routed to, the Verifier's stamp, the route panel, the plan boards, the
// mission board, the racks, and the paths things travel on. Recorded runs (__fixtures__) where they
// show it; where no recorded run does (a lease wait, wait-die, a stuck verdict, a compaction, a
// refusal), events shaped exactly as backend/ff/runtime emits them.
import { describe, expect, it } from "vitest";

import type { Approval } from "../../lib/api/agents";
import type { Devices, Lease, Run, RunEvent } from "../../lib/api/runtime";
import { catalog, code, codeV101, codeWaiting, computer, plan, replay, researchReject, summary, type Recorded } from "./__fixtures__/fixtures";
import { MAX_BOARD_NODES, boardViews, layoutTaskTree } from "./state/board";
import { rackOf, rackStates } from "./state/devices";
import { verdictOf } from "./state/flow";
import { buildOfficeLayout, pointAlong, polylineLength, simplifyPolyline, trackRoute, BEAM_Y, RACK_IDS } from "./state/layout";
import { missionRows } from "./state/mission";
import { rolesOf } from "./state/roles";
import { createActor, goalFor, stepActor, walkProgress, SIT_TIME } from "./state/motion";
import { isFree } from "./state/navigation";
import { arcPoint, beamPath, makePath3, packetPath, pointAlong3, DESK_SLOT_Y, TRACK_Y } from "./state/paths";
import { deriveOffice, idle, type OfficeInput } from "./state/reducer";
import { currentRun, routeView } from "./state/route";

const layout = buildOfficeLayout(catalog);
const none = { trips: new Set<string>(), delivered: new Set<string>(), read: new Set<string>(), played: new Set<string>() };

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
const seqOf = (rec: Recorded, kind: string, agent?: string, nth = 0) => rec.events.filter((e) => e.kind === kind && (agent === undefined || e.agent === agent))[nth]!.seq;
const handoffs = (rec: Recorded, upTo = Infinity) => new Set(rec.events.filter((e) => e.kind === "delegated" && e.seq <= upTo).map((e) => `handoff:${rec.run.run_id}:${e.seq}`));

/** The /code run at `seq` with extra events appended (seq after the last, at the last's time). */
function withEvents(seq: number, extra: Omit<RunEvent, "seq" | "at" | "cause_seq">[]) {
  const r = replay(code, seq);
  const last = r.events[r.events.length - 1]!;
  return { run: r.run, events: [...r.events, ...extra.map((e, i) => ({ ...e, seq: last.seq + i + 1, at: last.at, cause_seq: null }))] };
}
const coderTask = code.run.tasks.find((t) => t.agent === "Backend Builder")!.task_id;

describe("task packets", () => {
  it("a delegation sends a packet from the parent's desk to the child's, riding the parent's handoff walk", () => {
    // The Conductor (the root, no desk) sends from the Orchestrator's desk, on its own: it walks nowhere.
    const at = seqOf(code, "delegated", "Conductor");
    const s = deriveOffice(input([replay(code, at)]));
    expect(s.packets).toEqual([{ id: `pkt:${code.run.run_id}:${at}`, runId: code.run.run_id, dir: "out", from: "Orchestrator", to: "Engineering Lead", trip: null, walk: null, ok: true }]);
    expect(s.agents.Orchestrator!.kind).not.toBe("handoff");
    // An agent's own delegation rides its walk; once the walk is over, the packet has arrived with it.
    const lead = seqOf(code, "delegated", "Engineering Lead");
    const l = deriveOffice(input([replay(code, lead)], { seen: { ...none, trips: handoffs(code, lead - 1) } }));
    expect(l.packets.find((p) => p.id === `pkt:${code.run.run_id}:${lead}`)).toMatchObject({ from: "Engineering Lead", to: "Backend Builder", trip: `handoff:${code.run.run_id}:${lead}`, walk: `handoff:${code.run.run_id}:${lead}` });
    expect(deriveOffice(input([replay(code, lead)], { seen: { ...none, trips: handoffs(code, lead), played: new Set(l.packets.filter((p) => p.dir === "out" && p.walk === null).map((p) => p.id)) } })).packets).toEqual([]);
  });

  it("a finished child sends a packet back to its parent (green when it completed); played packets are gone", () => {
    const fin = seqOf(code, "task_finished", "Backend Builder");
    const s = deriveOffice(input([replay(code, fin)], { seen: { ...none, trips: handoffs(code) } }));
    const back = s.packets.find((p) => p.dir === "back")!;
    expect(back).toMatchObject({ from: "Backend Builder", to: "Engineering Lead", ok: true, trip: null });
    // The walks are over, so only packets back and the Conductor's own (which no walk carries) are left; once played they are gone too.
    expect(s.packets.every((p) => p.dir === "back" || p.from === "Orchestrator")).toBe(true);
    const played = new Set(s.packets.map((p) => p.id));
    expect(deriveOffice(input([replay(code, fin)], { seen: { ...none, trips: handoffs(code), played } })).packets).toEqual([]);
  });

  it("a whole run seen live gives one packet out per delegation and one back per delegated task, oldest first, and none for history", () => {
    const s = deriveOffice(input([code], { seen: { ...none, trips: handoffs(code) } }));
    const outs = s.packets.filter((p) => p.dir === "out").map((p) => `${p.from}>${p.to}`);
    const backs = s.packets.filter((p) => p.dir === "back").map((p) => `${p.from}>${p.to}`);
    // The agents' own are carried by walks that ended; the Conductor's travel from the Orchestrator's desk on their own.
    expect(outs).toEqual(["Orchestrator>Engineering Lead", "Orchestrator>Verifier", "Orchestrator>Personal Assistant"]);
    expect(backs).toEqual(["Backend Builder>Engineering Lead", "Security Reviewer>Engineering Lead", "Engineering Lead>Orchestrator", "Verifier>Orchestrator", "Personal Assistant>Orchestrator"]);
    expect(deriveOffice(input([code], { history: { [code.run.run_id]: "all" } })).packets).toEqual([]);
  });

  it("a failed child's packet back says so (the Orchestrator's Market Researcher)", () => {
    const s = deriveOffice(input([plan], { seen: { ...none, trips: handoffs(plan) } }));
    const r = s.packets.find((p) => p.from === "Market Researcher" && p.dir === "back")!;
    expect(r).toMatchObject({ to: "Orchestrator", ok: false });
  });
});

describe("gestures, lease waits, stuck and thinking", () => {
  it("compacted is a paper shuffle, tool_refused a shake of the head, die a flinch with the resource; one per agent, the newest; played ones are gone", () => {
    const base = { task_id: coderTask, agent: "Backend Builder" };
    const s = deriveOffice(
      input([withEvents(seqOf(code, "tool_finished", "Backend Builder"), [
        { ...base, kind: "compacted", data: { before_tokens: 9000, after_tokens: 2000, kept_tool_results: 3, dropped_messages: 12 } },
        { ...base, kind: "tool_refused", data: { call_id: "c9", tool: "fs.write", reason: "not one of your tools" } },
      ])], { seen: { ...none, trips: handoffs(code) } }),
    );
    expect(s.gestures).toEqual([{ id: expect.stringMatching(/^g:/), agent: "Backend Builder", kind: "shake", resource: null }]);
    const die = deriveOffice(input([withEvents(seqOf(code, "tool_finished", "Backend Builder"), [{ ...base, kind: "die", data: { tool: "fs.edit", call_id: "c10", reason: "younger", resource: "file:calc.py", holder_task: "t_x" } }])], { seen: { ...none, trips: handoffs(code) } }));
    expect(die.gestures).toEqual([{ id: expect.any(String), agent: "Backend Builder", kind: "die", resource: "file:calc.py" }]);
    expect(deriveOffice(input([withEvents(seqOf(code, "tool_finished", "Backend Builder"), [{ ...base, kind: "compacted", data: {} }])], { seen: { ...none, played: new Set(die.gestures.map((g) => g.id).concat([`g:${code.run.run_id}:${seqOf(code, "tool_finished", "Backend Builder") + 1}`])) } })).gestures).toEqual([]);
    // History never plays.
    const at = seqOf(code, "tool_finished", "Backend Builder");
    expect(deriveOffice(input([withEvents(at, [{ ...base, kind: "compacted", data: {} }])], { history: { [code.run.run_id]: at + 5 } })).gestures).toEqual([]);
  });

  it("lease_wait: the agent taps its foot and the wait is listed, until it gets the lease", () => {
    const at = seqOf(code, "tool_finished", "Backend Builder", 2);
    const wait = { task_id: coderTask, agent: "Backend Builder", kind: "lease_wait", data: { resource: "terminal:t2", holder_task: "t_other", holder_agent: "Test Engineer", older: false, rule: "die (younger)" } };
    const s = deriveOffice(input([withEvents(at, [wait])], { seen: { ...none, trips: handoffs(code) } }));
    expect(s.agents["Backend Builder"]).toMatchObject({ kind: "working", tapping: true, thinking: null });
    expect(s.leaseWaits).toEqual([{ agent: "Backend Builder", runId: code.run.run_id, taskId: coderTask, resource: "terminal:t2", holder: "Test Engineer", rule: "die (younger)" }]);
    const got = deriveOffice(input([withEvents(at, [wait, { task_id: coderTask, agent: "Backend Builder", kind: "lease_acquired", data: { resources: ["terminal:t2"], fences: { "terminal:t2": 3 } } }])], { seen: { ...none, trips: handoffs(code) } }));
    expect(got.agents["Backend Builder"]!.tapping).toBe(false);
    expect(got.leaseWaits).toEqual([]);
  });

  it("stuck: a red '?' until a tool call succeeds", () => {
    const at = seqOf(code, "tool_finished", "Backend Builder");
    const stuck = { task_id: coderTask, agent: "Backend Builder", kind: "stuck", data: { stuck: true, rule: "repeat", detail: "the same call 3 times", severity: "nudge" } };
    expect(deriveOffice(input([withEvents(at, [stuck])], { seen: { ...none, trips: handoffs(code) } })).agents["Backend Builder"]).toMatchObject({ stuck: true, thinking: null });
    const ok = { task_id: coderTask, agent: "Backend Builder", kind: "tool_finished", data: { call_id: "x", tool: "fs.read", ok: true } };
    expect(deriveOffice(input([withEvents(at, [stuck, ok])], { seen: { ...none, trips: handoffs(code) } })).agents["Backend Builder"]!.stuck).toBe(false);
  });

  it("between tool calls an agent thinks, in its newest model call's tier; during a call it does not", () => {
    const s = deriveOffice(input([replay(code, seqOf(code, "tool_finished", "Backend Builder"))], { seen: { ...none, trips: handoffs(code) } }));
    expect(s.agents["Backend Builder"]).toMatchObject({ kind: "working", thinking: "cheap" });
    const inCall = deriveOffice(input([replay(code, seqOf(code, "tool_started", "Backend Builder", 1))], { seen: { ...none, trips: handoffs(code) } }));
    expect(inCall.agents["Backend Builder"]).toMatchObject({ kind: "tool", thinking: null });
    // The QA Tester runs on the vision tier.
    const comp = deriveOffice(input([replay(computer, seqOf(computer, "model_called", "QA Tester"))], { seen: { ...none, trips: handoffs(computer) } }));
    expect(comp.agents["QA Tester"]!.thinking).toBe("vision");
    // Parked on its children, the lead is not thinking.
    const parked = deriveOffice(input([replay(code, seqOf(code, "tool_finished", "Engineering Lead", 2))], { seen: { ...none, trips: handoffs(code) } }));
    expect(parked.agents["Engineering Lead"]).toMatchObject({ bubble: { key: "waitingFor" }, thinking: null });
  });
});

describe("the front desk, the Orchestrator and the review table", () => {
  it("the Orchestrator stands at its board while it plans, and sits once it waits for its workers", () => {
    const planning = deriveOffice(input([replay(plan, seqOf(plan, "delegated", "Orchestrator"))], { seen: { ...none, trips: handoffs(plan) } }));
    expect(planning.agents.Orchestrator!.kind).toBe("planning");
    const g = goalFor(planning.agents.Orchestrator!, layout)!;
    const board = layout.boards.find((b) => b.roomId === layout.deskByAgent.Orchestrator!.roomId)!;
    expect([g.x, g.z, g.pose]).toEqual([board.stand!.x, board.stand!.z, "stand"]);
    // Parked on the Market Researcher: back at the front desk.
    const wait = plan.events.find((e) => e.kind === "tool_finished" && e.agent === "Orchestrator" && e.data?.status === "waiting_for_children");
    if (wait) expect(deriveOffice(input([replay(plan, wait.seq)], { seen: { ...none, trips: handoffs(plan) } })).agents.Orchestrator!.kind).toBe("working");
  });

  it("the Orchestrator stands to take the paper she handed over from the command box, until the paper has arrived", () => {
    const s = deriveOffice(input([replay(code, 3)], { handovers: [code.run.run_id] }));
    expect(s.handover).toEqual({ id: `handover:${code.run.run_id}`, runId: code.run.run_id, agent: "Orchestrator" });
    expect(s.agents.Orchestrator!.kind).toBe("receiving");
    const g = goalFor(s.agents.Orchestrator!, layout)!;
    expect([g.x, g.z, g.pose]).toEqual([layout.deskByAgent.Orchestrator!.visit.x, layout.deskByAgent.Orchestrator!.visit.z, "stand"]);
    const after = deriveOffice(input([replay(code, 3)], { handovers: [code.run.run_id], seen: { ...none, played: new Set([`handover:${code.run.run_id}`]) } }));
    expect(after.handover).toBeNull();
    expect(after.agents.Orchestrator!.kind).not.toBe("receiving");
  });

  it("the route panel lights the run's route levels in order with the pod and agent; the Orchestrator turns toward that agent", () => {
    const teams = catalog.teams.map((x) => x.id);
    const v = routeView(code.run, teams);
    expect(v.rows.map((r) => [r.level, r.decision])).toEqual([["L0", "engineering"], ["L1", null], ["L2", null], ["L3", "Engineering Lead"], ["L4", "cheap"]]);
    expect([v.lit, v.pod, v.agent, v.live]).toEqual([3, "engineering", "Engineering Lead", false]);
    // v1.01: L4 names the team, agent, tier and cascade step.
    const v101 = routeView(codeV101.run, teams);
    expect(v101.rows.map((r) => r.decision)).toEqual(["Engineering Lead", null, "cheap", "Engineering Lead", "cheap"]);
    expect([v101.pod, v101.agent, v101.tier, v101.cascade]).toEqual(["engineering", "Engineering Lead", "cheap", 0]);
    const p = routeView(plan.run, teams);
    expect(p.rows.map((r) => r.decision)).toEqual(["no rule", "multi", "planner", "Orchestrator", "strong -> strong"]);
    expect(p.rows[4]!.count).toBe(2);
    expect(p.agent).toBe("Orchestrator");
    // Live, after the handoff walk: seated at the front desk, turned toward the Engineering Lead's desk.
    const s = deriveOffice(input([replay(code, seqOf(code, "tool_started", "Backend Builder"))], { seen: { ...none, trips: handoffs(code) } }));
    expect(s.route).toMatchObject({ live: true, agent: "Engineering Lead", pod: "engineering" });
    expect(s.agents.Orchestrator!.lookAt).toBe("Engineering Lead");
    const g = goalFor(s.agents.Orchestrator!, layout)!;
    const lead = layout.deskByAgent["Engineering Lead"]!.center;
    const seat = layout.deskByAgent.Orchestrator!.seat;
    expect(g.facing).toBeCloseTo(Math.atan2(lead.x - seat.x, lead.z - seat.z), 6);
    expect(g.pose).toBe("sit");
    // Finished: back to facing the desk.
    expect(deriveOffice(input([code], { history: { [code.run.run_id]: "all" } })).agents.Orchestrator!.lookAt).toBeNull();
  });

  it("the current run is the newest unfinished one, else the newest", () => {
    const older = { ...computer.run, created_at: "2026-12-01T00:00:00Z" };
    const live = replay(code, 10).run;
    expect(currentRun([summary(older), summary(live)], { [older.run_id]: older, [live.run_id]: live })?.run_id).toBe(live.run_id);
    expect(currentRun([summary(older), summary(code.run)], { [older.run_id]: older, [code.run.run_id]: code.run })?.run_id).toBe([older, code.run].sort((a, b) => (a.created_at < b.created_at ? 1 : -1))[0]!.run_id);
    expect(currentRun([], {})).toBeNull();
  });

  it("the Verifier's stamp: pending while it checks, then its verdict; animated only when it came in live and not yet played", () => {
    const checking = deriveOffice(input([replay(code, seqOf(code, "model_called", "Verifier"))]));
    expect(checking.stamp).toMatchObject({ verdict: null, animate: false });
    const done = deriveOffice(input([replay(code, seqOf(code, "task_finished", "Verifier"))]));
    expect(done.stamp).toMatchObject({ verdict: "pass", animate: true });
    expect(deriveOffice(input([replay(code, seqOf(code, "task_finished", "Verifier"))], { seen: { ...none, played: new Set([done.stamp!.id]) } })).stamp!.animate).toBe(false);
    expect(deriveOffice(input([code], { history: { [code.run.run_id]: "all" } })).stamp).toMatchObject({ verdict: "pass", animate: false });
    // The Orchestrator run's Verifier rejected it (twice; the newest counts).
    const p = deriveOffice(input([plan]));
    expect(p.stamp).toMatchObject({ verdict: "fail", taskId: plan.run.tasks.filter((t) => t.agent === "Verifier").at(-1)!.task_id });
    expect(verdictOf({ ...code.run.tasks[0]!, state: "completed", result: { verdict: "partial" } })).toBe("partial");
    expect(verdictOf({ ...code.run.tasks[0]!, state: "working", result: null })).toBeNull();
  });

  it("a Verifier that ended without a verdict is UNCHECKED, as the runtime reads it, never REJECTED", () => {
    const v = (state: string, result: unknown) => verdictOf({ ...code.run.tasks[0]!, state: state as never, result });
    expect(v("completed", { verdict: "pass" })).toBe("pass");
    expect(v("completed", { verdict: "fail" })).toBe("fail");
    expect(v("completed", { verdict: "partial" })).toBe("partial");
    // runtime.py: a result that is not a dict, or one without a verdict, is "unchecked".
    expect(v("completed", { verdict: "unchecked", reasons: ["could not spawn"] })).toBe("unchecked");
    expect(v("completed", { reasons: [] })).toBe("unchecked");
    expect(v("completed", "not json")).toBe("unchecked");
    expect(v("completed", { verdict: "maybe" })).toBe("unchecked");
    expect(v("failed", null)).toBe("unchecked");
    expect(v("canceled", null)).toBe("unchecked");
    expect(v("rejected", null)).toBe("unchecked");
    // A failed Verifier task that still left a verdict: the runtime uses it.
    expect(v("failed", { verdict: "fail" })).toBe("fail");
    expect(v("submitted", null)).toBeNull();
    expect(v("input_required", null)).toBeNull();
  });

  it("documents delivered while she watched fly into the tray once each", () => {
    const docs = deriveOffice(input([code])).documents;
    const delivered = new Set(docs.map((d) => d.id));
    const s = deriveOffice(input([code], { seen: { ...none, trips: handoffs(code), delivered } }));
    expect(s.drops.map((d) => d.docId).sort()).toEqual([...delivered].sort());
    // The Personal Assistant wrote her answer, so it brings it.
    expect(s.drops.find((d) => d.docId === `run:${code.run.run_id}`)!.agent).toBe("Personal Assistant");
    expect(deriveOffice(input([code], { seen: { ...none, trips: handoffs(code), delivered, played: new Set(s.drops.map((d) => d.id)) } })).drops).toEqual([]);
    // Delivered before she came (history): already in the tray, no flight.
    expect(deriveOffice(input([code], { history: { [code.run.run_id]: "all" } })).drops).toEqual([]);
  });
});

describe("plan boards", () => {
  it("lays a task tree out top-down: parents over the middle of their children, leaves left to right", () => {
    const t = layoutTaskTree(code.run.tasks, (x) => x.pod === "engineering");
    expect(t.nodes.map((n) => [n.agent, n.depth, n.parent])).toEqual([
      ["Conductor", 0, -1],
      ["Engineering Lead", 1, 0],
      ["Backend Builder", 2, 1],
      ["Security Reviewer", 2, 1],
      ["Verifier", 1, 0],
      ["Personal Assistant", 1, 0],
    ]);
    const x = Object.fromEntries(t.nodes.map((n) => [n.agent, n.x]));
    expect([x["Backend Builder"], x["Security Reviewer"], x.Verifier, x["Personal Assistant"]]).toEqual([0, 1 / 3, 2 / 3, 1]);
    expect(x["Engineering Lead"]).toBeCloseTo(1 / 6, 9);
    expect(x.Conductor).toBeCloseTo((1 / 6 + 1) / 2, 9);
    expect(t.nodes.filter((n) => n.mine).map((n) => n.agent)).toEqual(["Engineering Lead", "Backend Builder", "Security Reviewer", "Verifier"]);
    expect([t.depth, t.hidden]).toEqual([2, 0]);
  });

  it("cuts a big plan breadth-first and says how many tasks it left off", () => {
    const root = { ...code.run.tasks[0]! };
    const many = [root, ...Array.from({ length: MAX_BOARD_NODES + 5 }, (_, i) => ({ ...code.run.tasks[1]!, task_id: `t${i}`, parent_id: i < 3 ? root.task_id : `t${i % 3}` }))];
    const t = layoutTaskTree(many);
    expect(t.nodes).toHaveLength(MAX_BOARD_NODES);
    expect(t.hidden).toBe(many.length - MAX_BOARD_NODES);
    expect(t.nodes.slice(0, 1).map((n) => n.depth)).toEqual([0]);
    for (const n of t.nodes) if (n.parent >= 0) expect(t.nodes[n.parent]!.depth).toBe(n.depth - 1);
  });

  it("each team's board shows the newest active run with a task of that team, else the newest", () => {
    const live = replay(code, 30).run;
    const older = { ...code.run, run_id: "run_old", created_at: "2020-01-01T00:00:00Z" };
    const v = boardViews(catalog.teams.map((p) => p.id), [summary(live), summary(older), summary(plan.run)], { [live.run_id]: live, run_old: older, [plan.run.run_id]: plan.run });
    expect(v.engineering!.runId).toBe(live.run_id);
    expect(v.marketing!.runId).toBe(plan.run.run_id);
    expect(v.front!.runId).toBe(plan.run.run_id);
    expect(v.finance).toBeUndefined();
    expect(v.engineering!.tree.nodes.map((n) => n.state)).toEqual(live.tasks.map((t) => t.state));
  });
});

describe("the mission board", () => {
  it("lists active runs first, then recent ones, with the approvals waiting in each and the run's agents", () => {
    const live = { ...codeWaiting.run, created_at: "2020-01-01T00:00:00Z" };
    const approvals: Approval[] = codeWaiting.approvals;
    const roles = rolesOf(catalog);
    const rows = missionRows([summary(code.run), summary(live), summary(researchReject.run)], { [code.run.run_id]: code.run, [live.run_id]: live, [researchReject.run.run_id]: researchReject.run }, approvals, roles);
    expect(rows[0]).toMatchObject({ runId: live.run_id, active: true, waiting: 1, pod: "engineering" });
    expect(rows.slice(1).every((r) => !r.active)).toBe(true);
    // The Conductor is drawn at the Orchestrator's desk.
    expect(rows.find((r) => r.runId === code.run.run_id)).toMatchObject({ lead: "Engineering Lead", agents: ["Orchestrator", "Engineering Lead", "Backend Builder", "Security Reviewer", "Verifier", "Personal Assistant"], waiting: 0 });
    expect(missionRows([], {}, [], roles)).toEqual([]);
    // At most eight, but never fewer than the active runs.
    const many = Array.from({ length: 12 }, (_, i) => ({ ...summary(code.run), run_id: `r${i}`, created_at: `2026-12-${String(10 + i).padStart(2, "0")}T00:00:00Z` }));
    expect(missionRows(many, {}, [], roles)).toHaveLength(8);
  });
});

describe("the device room", () => {
  const devices: Devices = {
    operator: true,
    desktop: { available: true, mode: "sandbox", paused: false, screen: null, drive_allowed: false, reason: null },
    browser: { available: true, reason: null, profile: "default", url: null },
    terminal: { available: true, sessions: [] },
    editor: { available: false, command: null, reason: "VS Code 'code' command not found" },
    workspace: { enabled: true, root_name: "ws" },
  };
  const lease = (resource: string, agent: string): Lease => ({ resource, holder_task: "t1", agent, fence: 1, expires_at: "2026-12-29T00:00:00Z" });

  it("maps each resource to its rack", () => {
    expect(["desktop:0", "browser:default", "terminal:t2", "file:calc.py", "ledger:main"].map(rackOf)).toEqual(["desktop", "browser", "terminal", "editor", null]);
  });

  it("lights each rack from /v1/devices and /v1/leases, with the waits and wait-die aborts", () => {
    const waits = [{ agent: "Test Engineer", runId: "r", taskId: "t", resource: "terminal:t2", holder: "Backend Builder", rule: "wait (older)" }];
    const dies = [{ id: "g:r:9", agent: "Backend Builder", kind: "die" as const, resource: "desktop:0" }];
    const racks = rackStates(devices, [lease("terminal:t2", "Backend Builder"), lease("file:calc.py", "Backend Builder")], waits, dies);
    expect(racks.map((r) => [r.id, r.light])).toEqual([["desktop", "ready"], ["browser", "ready"], ["terminal", "busy"], ["editor", "busy"]]);
    expect(racks[0]!.mode).toBe("sandbox");
    expect(racks[0]!.dies).toEqual(dies);
    expect(racks[2]).toMatchObject({ holders: [{ agent: "Backend Builder", resource: "terminal:t2" }], waiters: waits });
    // Paused wins; an unavailable rack nobody holds is off, with its reason.
    const paused = rackStates({ ...devices, desktop: { ...devices.desktop, paused: true } }, [], [], []);
    expect(paused[0]!.light).toBe("paused");
    expect(paused[3]).toMatchObject({ light: "off", reason: "VS Code 'code' command not found" });
    // Before /v1/devices answers, everything is off.
    expect(rackStates(undefined, undefined, [], []).map((r) => r.light)).toEqual(["off", "off", "off", "off"]);
  });
});

describe("the floor: device room, boards, mission board, tracks and paths", () => {
  it("has a numbered device room at the back with the four racks inside it, clear of everything and reachable", () => {
    const room = layout.rooms.find((r) => r.kind === "devices")!;
    expect(room.key).toBe(7);
    expect(layout.racks.map((r) => r.id)).toEqual([...RACK_IDS]);
    const others = [...layout.desks.map((d) => d.bounds), ...layout.spares.map((d) => d.bounds), layout.founder.bounds, ...layout.furniture.filter((f) => f.blocks).map((f) => f.bounds), layout.mission.bounds, ...(layout.deployRack ? [layout.deployRack.bounds] : []), ...layout.decor.flatMap((d) => (d.bounds ? [d.bounds] : []))];
    const overlaps = (a: { x1: number; z1: number; x2: number; z2: number }, b: typeof a) => a.x1 < b.x2 && b.x1 < a.x2 && a.z1 < b.z2 && b.z1 < a.z2;
    for (const r of layout.racks) {
      expect(r.x > room.bounds.x1 && r.x < room.bounds.x2, r.id).toBe(true);
      for (const o of others) expect(overlaps(r.bounds, o), r.id).toBe(false);
      for (const w of layout.walls) expect(overlaps(r.bounds, w), `${r.id} in a wall`).toBe(false);
      expect(isFree(layout.nav, r.front.x, r.front.z), `${r.id} front`).toBe(true);
    }
    for (const b of [layout.mission.bounds, ...(layout.deployRack ? [layout.deployRack.bounds] : []), ...layout.decor.flatMap((d) => (d.bounds ? [d.bounds] : []))]) {
      for (const o of [...layout.desks.map((d) => d.bounds), ...layout.spares.map((d) => d.bounds), layout.founder.bounds, ...layout.furniture.filter((f) => f.blocks).map((f) => f.bounds)]) expect(overlaps(b, o)).toBe(false);
    }
    expect(isFree(layout.nav, layout.mission.front.x, layout.mission.front.z)).toBe(true);
    for (const b of layout.boards) expect(isFree(layout.nav, b.stand.x, b.stand.z), b.id).toBe(true);
  });

  it("gives every team room a board on its exterior wall, in its team's colour", () => {
    const teams = layout.rooms.filter((r) => r.kind === "team");
    expect(layout.boards.map((b) => b.roomId)).toEqual(teams.map((r) => r.id));
    for (const b of layout.boards) {
      const room=teams.find(r=>r.id===b.roomId)!;
      const south=room.bounds.z1>layout.tracks.spineZ;
      expect(Math.abs(b.z-(south?layout.depth:0))).toBeLessThan(.2);
      expect(b.yaw).toBe(south?Math.PI:0);
      expect(b.teamId).toBe(teams.find((r) => r.id === b.roomId)!.teamId);
    }
  });

  it("puts windows on the outer walls only, none in the entrance", () => {
    expect(layout.windows.length).toBeGreaterThan(6);
    for (const w of layout.windows) {
      const onWall = w.z < 0.2 || w.x < 0.2 || w.x > layout.width - 0.2 || w.z > layout.depth - 0.2;
      expect(onWall).toBe(true);
      if (w.x < 0.2) expect(Math.abs(w.z - layout.tracks.spineZ)).toBeGreaterThan(w.width / 2 + 0.9);
    }
  });

  it("routes a track between any two desks along the corridor, and within one room along its lane", () => {
    const across = trackRoute(layout, "agent:Orchestrator", "agent:Backend Builder");
    expect(across[0]).toEqual(layout.deskByAgent.Orchestrator!.visit);
    expect(across.at(-1)).toEqual(layout.deskByAgent["Backend Builder"]!.visit);
    expect(across.some((p) => p.z === layout.tracks.spineZ)).toBe(true);
    // Every corner turns at a right angle (no diagonal across the floor).
    for (let i = 1; i < across.length; i++) expect(across[i]!.x === across[i - 1]!.x || across[i]!.z === across[i - 1]!.z).toBe(true);
    const inRoom = trackRoute(layout, "agent:Engineering Lead", "agent:Backend Builder");
    expect(inRoom.some((p) => p.z === layout.tracks.spineZ)).toBe(false);
    expect(inRoom.every((p) => p.z <= layout.rooms.find((r) => r.id === "engineering")!.bounds.z2)).toBe(true);
    expect(trackRoute(layout, "agent:Nobody" as never, "agent:Backend Builder")).toEqual([]);
    expect(trackRoute(layout, "rack:desktop", "agent:QA Tester").length).toBeGreaterThan(2);
  });

  it("simplifies a polyline: no repeats, no points on a straight run, no step back", () => {
    expect(simplifyPolyline([{ x: 0, z: 0 }, { x: 0, z: 0 }, { x: 1, z: 0 }, { x: 2, z: 0 }, { x: 2, z: 1 }])).toEqual([{ x: 0, z: 0 }, { x: 2, z: 0 }, { x: 2, z: 1 }]);
    expect(simplifyPolyline([{ x: 0, z: 0 }, { x: 3, z: 0 }, { x: 1, z: 0 }, { x: 1, z: 2 }])).toEqual([{ x: 0, z: 0 }, { x: 1, z: 0 }, { x: 1, z: 2 }]);
    expect(polylineLength([{ x: 0, z: 0 }, { x: 3, z: 0 }, { x: 3, z: 4 }])).toBe(7);
    expect(pointAlong([{ x: 0, z: 0 }, { x: 3, z: 0 }, { x: 3, z: 4 }], 5 / 7)).toEqual({ x: 3, z: 2 });
  });

  it("a packet rises from the desk, runs on the track and lands on the other desk; a beam runs overhead from the rack light to the monitor", () => {
    const p = packetPath(layout, "Orchestrator", "Backend Builder")!;
    expect(p.points[0]).toEqual({ x: layout.deskByAgent.Orchestrator!.center.x, y: DESK_SLOT_Y, z: layout.deskByAgent.Orchestrator!.center.z });
    expect(p.points.at(-1)).toEqual({ x: layout.deskByAgent["Backend Builder"]!.center.x, y: DESK_SLOT_Y, z: layout.deskByAgent["Backend Builder"]!.center.z });
    expect(p.points.slice(1, -1).every((q) => q.y === TRACK_Y)).toBe(true);
    const mid = pointAlong3(p, 0.5, { x: 0, y: 0, z: 0 });
    expect(mid.y).toBe(TRACK_Y);
    expect(packetPath(layout, "Orchestrator", "Nobody")).toBeNull();
    const b = beamPath(layout, "desktop", "QA Tester")!;
    expect(b.points[0]).toEqual(layout.racks[0]!.light);
    expect(b.points.slice(1, -1).every((q) => q.y === BEAM_Y)).toBe(true);
    expect(b.points.at(-1)!.y).toBeCloseTo(1.3, 6);
    const two = makePath3([{ x: 0, y: 0, z: 0 }, { x: 0, y: 3, z: 4 }]);
    expect(two.length).toBe(5);
    expect(pointAlong3(two, 0.5, { x: 0, y: 0, z: 0 })).toEqual({ x: 0, y: 1.5, z: 2 });
    const arc = arcPoint({ x: 0, y: 1, z: 0 }, { x: 2, y: 1, z: 0 }, 0.5, 0.5, { x: 0, y: 0, z: 0 });
    expect(arc).toEqual({ x: 1, y: 1.5, z: 0 });
  });
});

describe("sitting down and getting up", () => {
  it("an agent gets up from its chair before it walks, keeps count of how far it walked, and sits down when it arrives", () => {
    const a = createActor("Backend Builder", layout);
    const goal = goalFor({ ...idle("Backend Builder"), kind: "waiting" }, layout)!;
    stepActor(a, goal, layout, 1 / 60);
    expect(a.pose).toBe("stand");
    expect([a.x, a.z]).toEqual([layout.deskByAgent["Backend Builder"]!.seat.x, layout.deskByAgent["Backend Builder"]!.seat.z]); // not moved yet
    for (let i = 0; i < Math.ceil(SIT_TIME * 60); i++) stepActor(a, goal, layout, 1 / 60);
    expect(a.sit).toBe(0);
    let walked = false;
    for (let i = 0; i < 300 && walkProgress(a) < 1; i++) {
      stepActor(a, goal, layout, 1 / 60);
      walked ||= a.pose === "walk";
    }
    expect(walked).toBe(true);
    expect(a.walked).toBeCloseTo(a.pathLength, 6);
    const home = goalFor({ ...idle("Backend Builder"), kind: "working" }, layout)!;
    for (let i = 0; i < 300 && a.sit < 1; i++) stepActor(a, home, layout, 1 / 60);
    expect([a.x, a.z, a.pose, a.sit]).toEqual([layout.deskByAgent["Backend Builder"]!.seat.x, layout.deskByAgent["Backend Builder"]!.seat.z, "sit", 1]);
  });
});

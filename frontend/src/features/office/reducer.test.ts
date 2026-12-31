// The office's derived state, from event logs recorded on the real backend (see __fixtures__).
import { describe, expect, it } from "vitest";

import type { Approval } from "../../lib/api/agents";
import type { Run, RunEvent } from "../../lib/api/runtime";
import { catalog, code, codeCanceled, codeWaiting, computer, pendingApproval, plan, replay, researchReject, summary, type Recorded } from "./__fixtures__/fixtures";
import { deriveOffice, runDocuments, toolDevice, type OfficeInput } from "./state/reducer";
import { leadTask, rolesOf } from "./state/roles";

const roles = rolesOf(catalog);

const none = { trips: new Set<string>(), delivered: new Set<string>(), read: new Set<string>() };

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

describe("tool devices", () => {
  it("maps each tool group to the device it works on", () => {
    expect(["computer.click", "browser.navigate", "terminal.run", "editor.open", "code.diff", "web.search", "fs.read", "fs.edit", "fs.apply_patch", "board.read", "task.spawn", "task.wait", "business.goal"].map(toolDevice)).toEqual([
      "computer", "browser", "terminal", "editor", "editor", "web", "files", "editor", "editor", "files", null, null, "files",
    ]);
  });
});

describe("a /code run, step by step (recorded)", () => {
  const live = (seq: number, over: Partial<OfficeInput> = {}) => deriveOffice(input([replay(code, seq)], over));

  it("at the start the Conductor's request goes from the Orchestrator's desk to the Engineering Lead, who sets to work; nobody walks it", () => {
    const s = live(seqOf(code, "delegated", "Conductor"));
    expect(s.packets.map((p) => `${p.from}>${p.to}`)).toEqual(["Orchestrator>Engineering Lead"]);
    // The Conductor is the code that routes: no agent works for it, and it has no desk.
    expect(s.agents.Orchestrator!.kind).toBe("idle");
    expect(s.agents.Conductor).toBeUndefined();
    expect(s.agents["Engineering Lead"]!.kind).toBe("working"); // submitted: its desk, at work
    expect(s.agents["Backend Builder"]!.kind).toBe("idle");
  });

  it("the lead walks its delegation to the builder, and once that walk is done it is back at work", () => {
    const at = seqOf(code, "delegated", "Engineering Lead");
    const s = live(at);
    expect(s.agents["Engineering Lead"]).toMatchObject({ kind: "handoff", trip: { kind: "handoff", to: "Backend Builder" }, bubble: { key: "handoff", agent: "Backend Builder" } });
    expect(live(at, { seen: { ...none, trips: new Set([`handoff:${code.run.run_id}:${at}`]) } }).agents["Engineering Lead"]!.kind).toBe("working");
  });

  it("while a tool call is open the agent shows the tool and its device", () => {
    const at = code.events.find((e) => e.kind === "tool_started" && e.agent === "Backend Builder" && e.data?.tool === "fs.read")!.seq;
    const trips = new Set(code.events.filter((e) => e.kind === "delegated").map((e) => `handoff:${code.run.run_id}:${e.seq}`));
    const s = live(at, { seen: { ...none, trips } });
    expect(s.agents["Backend Builder"]).toMatchObject({ kind: "tool", tool: "fs.read", device: "files", bubble: { key: "tool", tool: "fs.read" }, lastTool: "fs.read" });
    // Its lead is parked on task.wait: at its desk, waiting for the Backend Builder.
    expect(s.agents["Engineering Lead"]).toMatchObject({ kind: "working", bubble: { key: "waitingFor", agents: ["Backend Builder"] } });
    // And after the call finishes it is back to plain work, still showing the last tool on its screen.
    const after = live(at + 1, { seen: { ...none, trips } });
    expect(after.agents["Backend Builder"]).toMatchObject({ kind: "working", lastTool: "fs.read", lastDevice: "files" });
  });

  it("waits for her at the terminal approval: standing, with the approval's id and title", () => {
    const at = seqOf(code, "approval_requested");
    const apId = String(code.events.find((e) => e.seq === at)!.data!.approval_id);
    const trips = new Set(code.events.filter((e) => e.kind === "delegated").map((e) => `handoff:${code.run.run_id}:${e.seq}`));
    const s = live(at, { approvals: [pendingApproval(code, apId)], seen: { ...none, trips } });
    expect(s.agents["Backend Builder"]).toMatchObject({ kind: "waiting", approvals: [apId], bubble: { key: "waiting", text: "Run this command in the terminal?" } });
    expect(s.counts.waiting).toBe(1);
    expect(s.agents["Backend Builder"]!.runId).toBe(code.run.run_id);
    // Without the inbox entry the task's own state still says it waits.
    expect(live(at).agents["Backend Builder"]!.kind).toBe("waiting");
  });

  it("when the run finishes, the Personal Assistant brings her answer and each reporting agent its report", () => {
    const end = code.events[code.events.length - 1]!.seq;
    const trips = new Set(code.events.filter((e) => e.kind === "delegated").map((e) => `handoff:${code.run.run_id}:${e.seq}`));
    const s = live(end, { seen: { ...none, trips } });
    const docs = s.documents;
    expect(docs.map((d) => [d.id.split(":")[0], d.agent, d.kind])).toEqual(
      expect.arrayContaining([["run", "Personal Assistant", "answer"], ["task", "Backend Builder", "report"], ["task", "Security Reviewer", "report"]]),
    );
    expect(docs).toHaveLength(3);
    expect(docs.every((d) => !d.delivered)).toBe(true);
    expect(s.counts).toMatchObject({ incoming: 3, unread: 0 });
    for (const a of ["Personal Assistant", "Backend Builder", "Security Reviewer"]) expect(s.agents[a], a).toMatchObject({ kind: "delivering", trip: { kind: "deliver" } });
    expect(s.agents["Personal Assistant"]!.trip!.docIds).toEqual([`run:${code.run.run_id}`]);
    // The answer document holds the run's answer, word for word.
    expect(docs.find((d) => d.kind === "answer")!.body).toBe(code.run.answer);

    // The walks end: the documents are in the tray, unread, and the agents take a break.
    const delivered = new Set(docs.map((d) => d.id));
    const after = live(end, { seen: { trips, delivered, read: new Set() } });
    expect(after.documents.every((d) => d.delivered)).toBe(true);
    expect(after.counts).toMatchObject({ unread: 3, incoming: 0, working: 0 });
    expect(after.agents["Backend Builder"]!.kind).toBe("lounge");
    const seats = Object.values(after.agents).filter((a) => a.kind === "lounge").map((a) => a.loungeSeat);
    expect(new Set(seats).size).toBe(seats.length);
    expect(seats.length).toBeLessThanOrEqual(6);
    // Reading one lowers the count.
    expect(live(end, { seen: { trips, delivered, read: new Set([`run:${code.run.run_id}`]) } }).counts.unread).toBe(2);
  });

  it("a handoff still to be walked goes before the delivery", () => {
    const end = code.events[code.events.length - 1]!.seq;
    const s = live(end);
    expect(s.agents["Engineering Lead"]).toMatchObject({ kind: "handoff", trip: { to: "Security Reviewer" } }); // its newest handoff
    expect(s.agents["Personal Assistant"]).toMatchObject({ kind: "delivering" });
  });

  it("replays nothing that happened before the office opened", () => {
    const all = deriveOffice(input([code], { history: { [code.run.run_id]: "all" } }));
    expect(Object.values(all.agents).every((a) => a.kind === "idle")).toBe(true);
    expect(all.documents.every((d) => d.delivered)).toBe(true);
    expect(all.counts.unread).toBe(3);
    // Opened mid-run: the walks of events up to then are history; new ones are live.
    const mid = seqOf(code, "approval_requested");
    const s = deriveOffice(input([replay(code, mid)], { history: { [code.run.run_id]: mid } }));
    expect(s.packets).toEqual([]);
    expect(s.agents["Engineering Lead"]!.kind).toBe("working");
    const later = seqOf(code, "delegated", "Engineering Lead", 1);
    expect(deriveOffice(input([replay(code, later)], { history: { [code.run.run_id]: mid } })).agents["Engineering Lead"]!.kind).toBe("handoff");
  });
});

describe("other recorded runs", () => {
  it("waiting (the inbox's own pending list): the Backend Builder stands with the approval, its lead waits for it", () => {
    const s = deriveOffice(input([codeWaiting], { approvals: codeWaiting.approvals, history: { [codeWaiting.run.run_id]: codeWaiting.events.at(-1)!.seq } }));
    expect(s.agents["Backend Builder"]).toMatchObject({ kind: "waiting", approvals: codeWaiting.approvals.map((a) => a.approval_id) });
    expect(s.agents["Engineering Lead"]).toMatchObject({ kind: "working", bubble: { key: "waitingFor", agents: ["Backend Builder"] } });
    expect(s.counts).toMatchObject({ waiting: 1, working: 1 });
    expect(s.documents).toEqual([]);
  });

  it("canceled: nobody works any more, and the lead brings a document saying so, with a red marker", () => {
    const s = deriveOffice(input([codeCanceled]));
    expect(["Orchestrator", "Engineering Lead", "Backend Builder"].map((a) => s.agents[a]!.kind)).not.toContain("working");
    const doc = s.documents.find((d) => d.kind === "answer")!;
    expect(doc).toMatchObject({ agent: "Engineering Lead", status: "canceled", failed: true, body: "" });
    expect(s.agents["Engineering Lead"]!.alert).toBe(true);
    // Read, the marker goes.
    expect(deriveOffice(input([codeCanceled], { seen: { ...none, read: new Set([doc.id]) } })).agents["Engineering Lead"]!.alert).toBe(false);
  });

  it("failed (planned by the Orchestrator, two attempts): one answer saying what failed, from the Personal Assistant; the Market Researcher's report once", () => {
    const docs = runDocuments(plan.run, plan.events, roles);
    expect(docs[0]).toMatchObject({ kind: "answer", agent: "Personal Assistant", failed: true, error: "the result did not pass verification" });
    expect(docs[0]!.body).toContain("This did not work");
    const reports = docs.filter((d) => d.kind === "report");
    expect(reports.map((d) => d.agent)).toEqual(["Market Researcher"]);
    expect(reports[0]).toMatchObject({ failed: true, body: "the search did not run: the host does not resolve" });
    expect(leadTask(plan.run, roles)!.agent).toBe("Orchestrator");
  });

  it("computer, dry run: the QA Tester uses the computer, then the Personal Assistant brings the answer", () => {
    const at = computer.events.find((e) => e.kind === "tool_started" && e.data?.tool === "computer.click")!.seq;
    const s = deriveOffice(input([replay(computer, at)], { seen: { ...none, trips: new Set(computer.events.filter((e) => e.kind === "delegated").map((e) => `handoff:${computer.run.run_id}:${e.seq}`)) } }));
    expect(s.agents["QA Tester"]).toMatchObject({ kind: "tool", device: "computer", tool: "computer.click" });
    const docs = runDocuments(computer.run, computer.events, roles);
    expect(docs).toHaveLength(1); // its own summary is the answer: no second copy
    expect(docs[0]).toMatchObject({ agent: "Personal Assistant", failed: false, body: computer.run.answer });
  });

  it("research declined: the answer says the search did not run, and it is not a failure", () => {
    const docs = runDocuments(researchReject.run, researchReject.events, roles);
    expect(docs[0]).toMatchObject({ agent: "Personal Assistant", failed: false, status: "completed" });
    expect(docs).toHaveLength(1);
  });

  it("several runs: each agent shows its newest work, documents newest first, agents not in the catalogue ignored", () => {
    const s = deriveOffice(input([code, plan, computer, researchReject], { history: Object.fromEntries([code, plan, computer, researchReject].map((r) => [r.run.run_id, "all" as const])) }));
    const at = s.documents.map((d) => d.at);
    expect([...at].sort().reverse()).toEqual(at);
    expect(s.documents.length).toBe(3 + 2 + 1 + 1);
    const odd: Approval = { ...pendingApproval(code, "ap_x"), step_id: "t_nobody", run_id: "run_nobody" };
    expect(() => deriveOffice(input([code], { approvals: [odd] }))).not.toThrow();
  });

  it("is pure: the same input gives the same output", () => {
    const i = input([replay(code, 50)]);
    expect(deriveOffice(i)).toEqual(deriveOffice(i));
  });
});

// What every agent in the office is doing, derived from the real runs. Like Hermes3D's office
// (src/lib/office/eventTriggers.ts), the scene never reacts to events one by one: it draws this
// derived state, and this function is pure, so the same runs always give the same office.
//
// Inputs are what the server says (runs, their tasks and event logs, the pending approvals) plus
// what the office itself has seen happen: walks that ended (`seen.trips`), documents that reached
// the tray (`seen.delivered`) and documents she has read (`seen.read`). `history` marks what had
// already happened when the office opened, so old runs do not replay their walks.
import type { Approval } from "../../../lib/api/agents";
import { isRunFinished, type Catalog, type GoalBoard, type LiveAgent, type Run, type RunEvent, type RunSummary, type RunTask } from "../../../lib/api/runtime";
import { boardViews, type BoardView } from "./board";
import { canMessage, commsGraph } from "./comms";
import { scanFlow, stampOf, MAX_PACKETS, type Flash, type Gesture, type LeaseWait, type Message, type Packet, type RunFlow, type Stamp } from "./flow";
import { missionRows, type MissionRow } from "./mission";
import { currentRun, routeView, type RouteView } from "./route";
import { CONDUCTOR, deskAgent, delivererOf, isLoopAgent, leadTask, rolesOf, type Roles } from "./roles";
import { liveCopies, type TempCopy } from "./live";

export type ActivityKind = "idle" | "working" | "tool" | "waiting" | "handoff" | "delivering" | "lounge" | "planning" | "receiving" | "paused" | "visiting";
export type ToolDevice = "computer" | "browser" | "terminal" | "editor" | "web" | "files";

export interface Trip {
  /** `handoff:{run}:{seq}`, `msg:{run}:{seq}` (a message, walked over), `deliver:{agent}:{document ids}` or `call:{agent}:{n}` (she called it over). */
  id: string;
  kind: "handoff" | "deliver" | "call";
  agent: string;
  /** For a handoff: the agent whose desk it walks to. */
  to: string | null;
  docIds: string[];
  /** For a call: where she stood when she called it. */
  at?: { x: number; z: number };
}

export type Bubble =
  | { key: "waiting"; text: string }
  | { key: "tool"; tool: string }
  | { key: "waitingFor"; agents: string[] }
  | { key: "working"; text: string }
  | { key: "handoff"; agent: string }
  | { key: "delivering"; count: number }
  | { key: "break" }
  | { key: "paused" }
  | { key: "retrying" }
  | { key: "outage" }
  | { key: "budget" }
  | { key: "message"; agent: string; summary: string }
  | { key: "called" };

export interface AgentActivity {
  agent: string;
  kind: ActivityKind;
  /** The device of the tool in use (kind "tool"). */
  device: ToolDevice | null;
  /** The tool in use now (kind "tool"). */
  tool: string | null;
  /** The last tool this agent started, in any run. */
  lastTool: string | null;
  lastDevice: ToolDevice | null;
  /** Pending approvals of this agent's tasks (kind "waiting"). */
  approvals: string[];
  /** The task the activity is about (its newest one, if it has no work now). */
  runId: string | null;
  taskId: string | null;
  trip: Trip | null;
  /** Index into the lounge's seats (kind "lounge"). */
  loungeSeat: number | null;
  bubble: Bubble | null;
  /** A failure document from this agent is still unread: a red marker on its desk. */
  alert: boolean;
  /** Waiting for the model: the tier of its newest model call (a thought bubble in that tier's colour). */
  thinking: string | null;
  /** The stuck detector flagged its task: a red "?" and a scratch of the head. */
  stuck: boolean;
  /** Waiting for a lease another task holds: it taps its foot. */
  tapping: boolean;
  /** The agent it turns its chair toward (the Orchestrator, toward the agent it routed the current run to). */
  lookAt: string | null;
  // ---- v1.01, from GET /v1/agents/live (its fixed copy) and the recovery events
  /** Its goal board (null without a task, or another founder's). */
  goal: GoalBoard | null;
  /** The fixed copy takes only its pinned task (/pin). */
  pinned: boolean;
  /** Tasks waiting for this role. */
  queued: number;
  /** Its own last line (what it says while it works). */
  lastLine: string;
  /** Her latest chat with it: its reply, shown over its head. */
  reply: string | null;
  /** The same call failed three times and was escalated: a red "!" on its monitor. */
  monitorAlert: boolean;
  /** Paused on its budget: it holds up a "budget" card. */
  budget: boolean;
  /** Its provider is out: "waiting for network". */
  outage: boolean;
}

export interface OfficeDocument {
  /** `run:{run id}` for a run's answer, `task:{task id}` for one agent's report. */
  id: string;
  runId: string;
  taskId: string | null;
  /** A run's answer, a worker's report in the run, or a file an agent dropped in her inbox (`report_dropped`, GET /v1/reports). */
  kind: "answer" | "report" | "file";
  /** The agent that brings it to the tray. */
  agent: string;
  /** The run's request. */
  title: string;
  body: string;
  /** What went wrong, for a failed or canceled run or task. */
  error: string | null;
  status: string;
  failed: boolean;
  /** When it was finished (server time, ISO). */
  at: string;
  /** In the tray (false while its agent is still walking it over). */
  delivered: boolean;
  /** A dropped file: its id in GET /v1/reports and its format. */
  reportId?: string;
  format?: string;
}

export interface OfficeInput {
  catalog: Catalog;
  /** GET /v1/runs, newest first. */
  runs: readonly RunSummary[];
  details: Readonly<Record<string, Run>>;
  events: Readonly<Record<string, readonly RunEvent[]>>;
  /** Pending approvals (GET /v1/agents/approvals). */
  approvals: readonly Approval[];
  /** Events with seq up to this had happened before the office opened; "all": the whole run. A run not listed is live. */
  history: Readonly<Record<string, number | "all">>;
  seen: { trips: ReadonlySet<string>; delivered: ReadonlySet<string>; read: ReadonlySet<string>; played?: ReadonlySet<string> };
  /** Runs she started from the command box on this visit, oldest first: the Orchestrator stands to take each paper. */
  handovers?: readonly string[];
  loungeSeats?: number;
  /** GET /v1/agents/live: every copy of every agent (copy 0 the fixed one). */
  live?: readonly LiveAgent[];
  /** Agents she called over (/call) on this visit, oldest first, with where she stood. */
  calls?: readonly { id: string; agent: string; x: number; z: number }[];
  /** Her latest chat reply from each agent. */
  replies?: Readonly<Record<string, string>>;
}

export interface OfficeState {
  agents: Record<string, AgentActivity>;
  /** Newest first. */
  documents: OfficeDocument[];
  counts: { working: number; waiting: number; unread: number; incoming: number };
  /** Task packets in flight, oldest first (at most MAX_PACKETS). */
  packets: Packet[];
  /** One-shot gestures not played yet, one per agent at most. */
  gestures: Gesture[];
  /** Live lease waits. */
  leaseWaits: LeaseWait[];
  /** The document on the review table. */
  stamp: Stamp | null;
  /** The route panel over the Orchestrator's desk (the current run). */
  route: RouteView | null;
  /** The plan boards, by pod id and "front". */
  boards: Record<string, BoardView>;
  /** The mission board. */
  mission: MissionRow[];
  /** The paper she just handed the Orchestrator, not yet taken: `handover:{run id}`. */
  handover: { id: string; runId: string; agent: string } | null;
  /** Documents that reached the tray while she watched, still to fly into it: `drop:{document id}`. */
  drops: { id: string; docId: string; agent: string }[];
  /** Temporary copies at spare desks, and those leaving (GET /v1/agents/live, `agent_spawned` / `agent_retired`). */
  copies: TempCopy[];
  /** Messages along the comms graph in the runs' loaded logs, oldest first (for the agent's computer). */
  messages: Message[];
  /** One-shot signs and lights not played yet: refusals, the phone dock, rack restarts and rollbacks, goal-board flashes. */
  flashes: Flash[];
  roles: Roles;
}

const ACTIVE_LIVE = new Set(["setting_up", "working", "waiting", "handoff", "delivering"]);
const ACTIVE = new Set(["submitted", "working", "input_required"]);
const TERMINAL = new Set(["completed", "failed", "canceled", "rejected"]);

/** Which device a tool works on; null for tools that are only thinking or delegating (task.*). */
export function toolDevice(tool: string): ToolDevice | null {
  const [group, name = ""] = tool.split(".", 2);
  switch (group) {
    case "computer":
      return "computer";
    case "browser":
      return "browser";
    case "terminal":
      return "terminal";
    case "editor":
    case "code":
      return "editor";
    case "web":
      return "web";
    case "fs":
      return ["edit", "write", "apply_patch"].includes(name) ? "editor" : "files";
    case "board":
    case "business":
      return "files";
    default:
      return null;
  }
}

export const answerText = (a: Run["answer"]): string | null => {
  if (a === null || a === undefined) return null;
  const s = typeof a === "string" ? a : a.text;
  return s && s.trim() ? s.trim() : null;
};

const clip = (s: string, n: number) => (s.length > n ? `${s.slice(0, n - 1)}…` : s);
const str = (v: unknown): string | null => (typeof v === "string" && v.trim() ? v.trim() : null);

interface TaskInfo {
  /** The call started and not yet finished or refused. */
  open: { tool: string; callId: string } | null;
  /** The children a task.wait parked on, by agent name. */
  waitingFor: string[];
  finishedSummary: string | null;
  finishedReason: string | null;
  finishedAt: string | null;
}

/** One pass over a run's events: each task's open call, what it waits for, how it finished. */
function scanEvents(events: readonly RunEvent[], tasks: readonly RunTask[]): Map<string, TaskInfo> {
  const agentOf = new Map(tasks.map((t) => [t.task_id, t.agent]));
  const info = new Map<string, TaskInfo>();
  const get = (id: string) => {
    let x = info.get(id);
    if (!x) {
      x = { open: null, waitingFor: [], finishedSummary: null, finishedReason: null, finishedAt: null };
      info.set(id, x);
    }
    return x;
  };
  for (const e of events) {
    if (!e.task_id) continue;
    const d = e.data ?? {};
    const x = get(e.task_id);
    switch (e.kind) {
      case "tool_started": {
        const tool = str(d.tool);
        if (tool) x.open = { tool, callId: String(d.call_id ?? "") };
        if (tool !== "task.wait") x.waitingFor = [];
        break;
      }
      case "tool_finished":
      case "tool_refused": {
        if (x.open && x.open.callId === String(d.call_id ?? "")) x.open = null;
        if (e.kind === "tool_finished" && d.status === "waiting_for_children") {
          const ids = (d.result as { waiting_for?: unknown } | undefined)?.waiting_for;
          x.waitingFor = Array.isArray(ids) ? ids.map((i) => agentOf.get(String(i)) ?? "").filter(Boolean) : [];
        } else if (d.tool === "task.wait") x.waitingFor = [];
        break;
      }
      case "task_finished":
        x.open = null;
        x.waitingFor = [];
        x.finishedSummary = str(d.summary);
        x.finishedReason = str(d.reason);
        x.finishedAt = e.at;
        break;
      default:
        break;
    }
  }
  return info;
}

function taskText(t: RunTask, info: TaskInfo | undefined): string | null {
  const r = t.result as Record<string, unknown> | null | undefined;
  if (r && typeof r === "object") {
    const s = str(r.summary) ?? str(r.answer);
    if (s) return s;
  }
  return info?.finishedSummary ?? null;
}

/** The documents of one finished run: its answer (or what failed), then each worker's report. */
export function runDocuments(run: Run, events: readonly RunEvent[], roles: Roles): Omit<OfficeDocument, "delivered">[] {
  if (!isRunFinished(run.status)) return [];
  const info = scanEvents(events, run.tasks);
  const lead = leadTask(run, roles);
  const root = run.tasks.find((t) => t.parent_id === null);
  const answer = answerText(run.answer);
  const failed = run.status !== "completed";
  const at = run.finished_at ?? run.created_at;
  const deliverer = delivererOf(run, roles) ?? root?.agent ?? "";
  const docs: Omit<OfficeDocument, "delivered">[] = [
    {
      id: `run:${run.run_id}`,
      runId: run.run_id,
      taskId: lead?.task_id ?? null,
      kind: "answer",
      agent: deliverer,
      title: run.text,
      body: answer ?? "",
      error: failed ? (run.error ?? null) : null,
      status: run.status,
      failed,
      at,
    },
  ];
  const seen = new Set<string>();
  for (const t of run.tasks) {
    // Workers only: the root's own children are the lead's attempts (their result is the answer).
    if (!TERMINAL.has(t.state) || isLoopAgent(t.agent, roles) || t.parent_id === null || t.parent_id === root?.task_id) continue;
    const i = info.get(t.task_id);
    const text = taskText(t, i);
    const tFailed = t.state === "failed" || t.state === "rejected";
    const reason = tFailed ? (i?.finishedReason ?? null) : null;
    if (!text && !reason) continue;
    if (text && text === answer) continue;
    const key = `${t.agent}\n${text ?? ""}\n${reason ?? ""}`;
    if (seen.has(key)) continue;
    seen.add(key);
    docs.push({
      id: `task:${t.task_id}`,
      runId: run.run_id,
      taskId: t.task_id,
      kind: "report",
      agent: t.agent,
      title: run.text,
      body: text ?? "",
      error: reason,
      status: t.state,
      failed: tFailed,
      at: i?.finishedAt ?? at,
    });
  }
  return docs;
}

const isLive = (history: OfficeInput["history"], runId: string, seq: number) => {
  const h = history[runId];
  return h === undefined || (h !== "all" && seq > h);
};

/** An agent doing nothing (the start of every derivation, and a base for tests). */
export function idle(agent: string): AgentActivity {
  return { agent, kind: "idle", device: null, tool: null, lastTool: null, lastDevice: null, approvals: [], runId: null, taskId: null, trip: null, loungeSeat: null, bubble: null, alert: false, thinking: null, stuck: false, tapping: false, lookAt: null, goal: null, pinned: false, queued: 0, lastLine: "", reply: null, monitorAlert: false, budget: false, outage: false };
}

/** The files agents dropped in her inbox (`report_dropped`), as documents walked to the tray by the agent that dropped them. */
function droppedFiles(run: Run, events: readonly RunEvent[]): Omit<OfficeDocument, "delivered">[] {
  const out: Omit<OfficeDocument, "delivered">[] = [];
  for (const e of events) {
    if (e.kind !== "report_dropped" || !e.agent) continue;
    const id = str(e.data?.document_id);
    if (!id) continue;
    out.push({ id: `report:${id}`, runId: run.run_id, taskId: e.task_id, kind: "file", agent: e.agent, title: str(e.data?.title) ?? run.text, body: "", error: null, status: "completed", failed: false, at: e.at, reportId: id, format: str(e.data?.format) ?? "md" });
  }
  return out;
}

export function deriveOffice(input: OfficeInput): OfficeState {
  const { catalog, runs, details, events, approvals, history, seen } = input;
  const roles = rolesOf(catalog);
  const graph = commsGraph(catalog.comms);
  const played = seen.played ?? new Set<string>();
  const capacity = input.loungeSeats ?? 6;
  const names = catalog.agents.map((a) => a.name);
  const known = new Set(names);
  const agents: Record<string, AgentActivity> = {};
  for (const n of names) agents[n] = idle(n);

  // Runs newest first, with their detail; a run only listed (no detail yet) has no tasks to show.
  const ordered = [...runs].sort((a, b) => (a.created_at < b.created_at ? 1 : a.created_at > b.created_at ? -1 : 0));
  const scans = new Map<string, Map<string, TaskInfo>>();
  for (const r of ordered) {
    const d = details[r.run_id];
    if (d) scans.set(r.run_id, scanEvents(events[r.run_id] ?? [], d.tasks));
  }

  // ---- the last tool each agent started (newest event across runs)
  const lastToolAt: Record<string, string> = {};
  for (const r of ordered) {
    for (const e of events[r.run_id] ?? []) {
      if (e.kind !== "tool_started" || !e.agent || !known.has(e.agent)) continue;
      const tool = str(e.data?.tool);
      if (!tool || tool.startsWith("task.")) continue;
      const prev = lastToolAt[e.agent];
      if (prev === undefined || e.at >= prev) {
        lastToolAt[e.agent] = e.at;
        agents[e.agent]!.lastTool = tool;
        agents[e.agent]!.lastDevice = toolDevice(tool);
      }
    }
  }

  // ---- pending approvals, by the agent whose task asked
  const approvalAgent = (a: Approval): { agent: string; runId: string; taskId: string | null } | null => {
    if (!a.run_id) return null;
    const run = details[a.run_id];
    const task = run?.tasks.find((t) => a.step_id !== null && t.task_id.startsWith(a.step_id)) ?? null;
    if (task) return { agent: task.agent, runId: a.run_id, taskId: task.task_id };
    const ev = (events[a.run_id] ?? []).find((e) => e.kind === "approval_requested" && e.data?.approval_id === a.approval_id);
    return ev?.agent ? { agent: ev.agent, runId: a.run_id, taskId: ev.task_id } : null;
  };
  const waiting: Record<string, { ids: string[]; title: string; runId: string; taskId: string | null }> = {};
  const pendingRunApprovals = approvals.filter((a) => a.status === "pending" && a.run_id);
  for (const a of pendingRunApprovals) {
    const who = approvalAgent(a);
    if (!who || !known.has(who.agent)) continue;
    const w = (waiting[who.agent] ??= { ids: [], title: a.title, runId: who.runId, taskId: who.taskId });
    w.ids.push(a.approval_id);
  }

  // ---- each agent's newest active task (unfinished runs only)
  const active: Record<string, { run: Run; task: RunTask }> = {};
  const newest: Record<string, { run: Run; task: RunTask }> = {};
  for (const r of ordered) {
    const d = details[r.run_id];
    if (!d) continue;
    const runOpen = !isRunFinished(d.status) && !isRunFinished(r.status);
    for (let i = d.tasks.length - 1; i >= 0; i--) {
      const t = d.tasks[i]!;
      if (!known.has(t.agent)) continue;
      newest[t.agent] ??= { run: d, task: t };
      if (runOpen && ACTIVE.has(t.state)) active[t.agent] ??= { run: d, task: t };
    }
  }

  // ---- documents
  const documents: OfficeDocument[] = [];
  for (const r of ordered) {
    const d = details[r.run_id];
    if (!d) continue;
    for (const doc of runDocuments(d, events[r.run_id] ?? [], roles)) {
      const fresh = history[r.run_id] !== "all";
      documents.push({ ...doc, delivered: !fresh || seen.delivered.has(doc.id) });
    }
    // A dropped file is walked over only when it was dropped while she watched.
    const evs = events[r.run_id] ?? [];
    for (const doc of droppedFiles(d, evs)) {
      const seq = evs.find((e) => e.kind === "report_dropped" && `report:${String(e.data?.document_id)}` === doc.id)?.seq ?? 0;
      documents.push({ ...doc, delivered: !isLive(history, r.run_id, seq) || seen.delivered.has(doc.id) });
    }
  }
  documents.sort((a, b) => (a.at < b.at ? 1 : a.at > b.at ? -1 : a.id < b.id ? -1 : 1));

  // ---- trips: the newest live, unfinished handoff of each agent, then its deliveries
  const handoff: Record<string, Trip> = {};
  for (const r of [...ordered].reverse()) {
    for (const e of events[r.run_id] ?? []) {
      if (e.kind !== "delegated" || !e.agent || !isLive(history, r.run_id, e.seq)) continue;
      const to = str(e.data?.agent);
      const id = `handoff:${r.run_id}:${e.seq}`;
      if (!to || to === e.agent || !known.has(to) || !known.has(e.agent) || seen.trips.has(id)) continue;
      handoff[e.agent] = { id, kind: "handoff", agent: e.agent, to, docIds: [] };
    }
  }
  // ---- messages: the sender walks a message over, only along an allowed edge (the kernel refuses any other)
  const messages: Message[] = [];
  for (const r of [...ordered].reverse()) {
    const d = details[r.run_id];
    if (!d) continue;
    const evs = events[r.run_id] ?? [];
    for (const m of scanFlow(d, evs, (seq) => isLive(history, r.run_id, seq), () => null).messages) {
      messages.push(m);
      if (!m.live || !known.has(m.from) || !known.has(m.to) || !canMessage(graph, m.from, m.to) || seen.trips.has(m.id)) continue;
      const prev = handoff[m.from];
      const prevSeq = prev ? Number(prev.id.slice(prev.id.lastIndexOf(":") + 1)) : -1;
      // The newest walk of each agent: a later message replaces an earlier delegation of the same run.
      if (!prev || !prev.id.includes(`:${r.run_id}:`) || m.seq > prevSeq) handoff[m.from] = { id: m.id, kind: "handoff", agent: m.from, to: m.to, docIds: [] };
    }
  }
  // ---- her calls (/call): the agent walks to her, stands a while, and goes back
  const called: Record<string, Trip> = {};
  for (const c of input.calls ?? []) if (known.has(c.agent) && !seen.trips.has(c.id)) called[c.agent] = { id: c.id, kind: "call", agent: c.agent, to: null, docIds: [], at: { x: c.x, z: c.z } };
  const deliveries: Record<string, string[]> = {};
  for (const doc of [...documents].reverse()) {
    if (!doc.delivered && known.has(doc.agent)) (deliveries[doc.agent] ??= []).push(doc.id);
  }

  // ---- packets, gestures, lease waits, stuck and thinking (flow.ts)
  const flows = new Map<string, RunFlow>();
  for (const r of ordered) {
    const d = details[r.run_id];
    if (d) flows.set(r.run_id, scanFlow(d, events[r.run_id] ?? [], (seq) => isLive(history, r.run_id, seq), (agent) => handoff[agent]?.id ?? null));
  }
  const packets: Packet[] = [];
  for (const r of [...ordered].reverse()) {
    for (const raw of flows.get(r.run_id)?.packets ?? []) {
      // The Conductor's packets leave from (and come back to) the Orchestrator's desk.
      // The Conductor walks nowhere (it has no body), so its packets travel on their own.
      const p = { ...raw, from: deskAgent(raw.from, roles), to: deskAgent(raw.to, roles), ...(raw.from === CONDUCTOR ? { trip: null, walk: null } : {}) };
      if (p.from === p.to || !known.has(p.from) || !known.has(p.to) || played.has(p.id) || (p.walk !== null && seen.trips.has(p.walk))) continue;
      packets.push(p);
    }
  }
  const gestureOf = new Map<string, Gesture & { seq: number; at: string }>();
  for (const r of ordered) {
    for (const g of flows.get(r.run_id)?.gestures.values() ?? []) {
      if (!known.has(g.agent)) continue;
      const at = (events[r.run_id] ?? []).find((e) => e.seq === g.seq)?.at ?? "";
      const prev = gestureOf.get(g.agent);
      if (!prev || at > prev.at) gestureOf.set(g.agent, { ...g, at });
    }
  }
  const gestures: Gesture[] = [...gestureOf.values()].filter((g) => !played.has(g.id)).map(({ id, agent, kind, resource }) => ({ id, agent, kind, resource }));
  const leaseWaits: LeaseWait[] = [];
  for (const [n, act] of Object.entries(active)) {
    const w = flows.get(act.run.run_id)?.tasks.get(act.task.task_id)?.wait;
    if (w && w.agent === n) leaseWaits.push(w);
  }

  // ---- the paper she handed over from the command box, until the Orchestrator has taken it
  const handoverRun = [...(input.handovers ?? [])].reverse().find((id) => !played.has(`handover:${id}`)) ?? null;
  const handover = handoverRun !== null && roles.orchestrator !== null ? { id: `handover:${handoverRun}`, runId: handoverRun, agent: roles.orchestrator } : null;

  // ---- who goes to the lounge: idle agents that finished live work, most recent first
  const finishedLive: { agent: string; at: string }[] = [];
  for (const r of ordered) {
    for (const e of events[r.run_id] ?? []) {
      if (e.kind === "task_finished" && e.agent && known.has(e.agent) && isLive(history, r.run_id, e.seq)) finishedLive.push({ agent: e.agent, at: e.at });
    }
  }
  finishedLive.sort((a, b) => (a.at < b.at ? 1 : a.at > b.at ? -1 : 0));

  // ---- the live state of each agent's fixed copy (GET /v1/agents/live)
  const fixed = new Map<string, LiveAgent>();
  for (const row of input.live ?? []) if (row.copy === 0) fixed.set(row.agent, row);

  // ---- one activity per agent: waiting > taking her paper > a walk > paused > a tool > planning > working > lounge > idle
  for (const n of names) {
    const a = agents[n]!;
    const w = waiting[n];
    const act = active[n];
    const latest = act ?? newest[n];
    a.runId = latest?.run.run_id ?? null;
    a.taskId = latest?.task.task_id ?? null;
    const row = fixed.get(n);
    if (row) {
      a.goal = row.goal;
      a.pinned = row.pinned;
      a.queued = row.queued;
      a.lastLine = row.last_line;
    }
    a.reply = input.replies?.[n] ?? null;
    const f0 = act ? flows.get(act.run.run_id)?.tasks.get(act.task.task_id) : undefined;
    a.monitorAlert = f0?.alarm === true;
    a.budget = f0?.budget === true;
    a.outage = f0?.outage === true;
    const trip = handoff[n] ?? called[n] ?? (deliveries[n] ? { id: `deliver:${n}:${deliveries[n]!.join(",")}`, kind: "deliver" as const, agent: n, to: null, docIds: deliveries[n]! } : null);
    if (w || act?.task.state === "input_required") {
      a.kind = "waiting";
      a.approvals = w?.ids ?? [];
      if (w) {
        a.runId = w.runId;
        a.taskId = w.taskId ?? a.taskId;
      }
      a.bubble = { key: "waiting", text: clip(w?.title ?? "", 80) };
    } else if (n === roles.orchestrator && handover) {
      a.kind = "receiving";
      a.runId = handover.runId;
    } else if (trip) {
      a.kind = trip.kind === "handoff" ? "handoff" : trip.kind === "call" ? "visiting" : "delivering";
      a.trip = trip;
      const msg = trip.id.startsWith("msg:") ? messages.find((m) => m.id === trip.id) : undefined;
      a.bubble =
        trip.kind === "call" ? { key: "called" } : msg ? { key: "message", agent: msg.to, summary: clip(msg.summary, 60) } : trip.kind === "handoff" ? { key: "handoff", agent: trip.to ?? "" } : { key: "delivering", count: trip.docIds.length };
    } else if (row?.status === "paused") {
      a.kind = "paused";
      a.bubble = { key: "paused" };
    } else if (act) {
      const i = scans.get(act.run.run_id)?.get(act.task.task_id);
      const dev = i?.open ? toolDevice(i.open.tool) : null;
      if (i?.open && dev) {
        a.kind = "tool";
        a.tool = i.open.tool;
        a.device = dev;
        a.bubble = { key: "tool", tool: i.open.tool };
      } else {
        const parked = i !== undefined && i.waitingFor.length > 0;
        a.kind = n === roles.orchestrator && !parked ? "planning" : "working";
        a.bubble = parked
          ? { key: "waitingFor", agents: i!.waitingFor }
          : f0?.outage
            ? { key: "outage" }
            : f0?.budget
              ? { key: "budget" }
              : f0?.retrying
                ? { key: "retrying" }
                : { key: "working", text: clip(act.task.brief.split("\n")[0] ?? "", 60) };
        const f = flows.get(act.run.run_id)?.tasks.get(act.task.task_id);
        a.tapping = f?.wait != null;
        a.stuck = f?.stuck === true;
        // Between tool calls an agent is waiting for its model: thinking, in its tier's colour.
        // Drumming its fingers while a model call is retried.
        if (f?.retrying) a.tapping = true;
        if (!parked && !a.tapping && !a.stuck && !a.outage && !a.budget && !i?.open) a.thinking = f?.modelTier ?? act.task.model_tier ?? null;
      }
      if (a.kind === "tool") a.stuck = flows.get(act.run.run_id)?.tasks.get(act.task.task_id)?.stuck === true;
    }
  }
  let seat = 0;
  const lounged = new Set<string>();
  for (const f of finishedLive) {
    if (seat >= capacity) break;
    const a = agents[f.agent]!;
    if (a.kind !== "idle" || lounged.has(f.agent)) continue;
    lounged.add(f.agent);
    a.kind = "lounge";
    a.loungeSeat = seat++;
    a.bubble = { key: "break" };
  }

  // ---- red markers: an unread failure from this agent
  for (const doc of documents) {
    if (doc.failed && !seen.read.has(doc.id) && agents[doc.agent]) agents[doc.agent]!.alert = true;
  }

  // ---- the route panel: the current run's route; the Orchestrator turns toward the agent it routed to
  const teams = (catalog.teams ?? []).map((t) => t.id);
  const cur = currentRun(ordered, details);
  const route = cur ? routeView(cur, teams) : null;
  const router = roles.orchestrator ? agents[roles.orchestrator] : undefined;
  if (router && route?.live && route.agent && route.agent !== router.agent && known.has(route.agent) && (router.kind === "working" || router.kind === "idle")) router.lookAt = route.agent;

  // ---- the Verifier's stamp
  const verifierFinishedLive = (run: Run, taskId: string) => (events[run.run_id] ?? []).some((e) => e.kind === "task_finished" && e.task_id === taskId && isLive(history, run.run_id, e.seq));
  const stamp = stampOf(
    ordered.map((r) => details[r.run_id]).filter((r): r is Run => r !== undefined),
    verifierFinishedLive,
    played,
    roles.verifier ?? undefined,
  );

  // ---- temporary copies, and the one-shot signs and lights
  const retired: { id: string; agent: string; copy: number }[] = [];
  const spawned = new Set<string>();
  for (const r of ordered) {
    for (const e of events[r.run_id] ?? []) {
      if ((e.kind !== "agent_retired" && e.kind !== "agent_spawned") || !isLive(history, r.run_id, e.seq)) continue;
      const agent = str(e.data?.agent) ?? e.agent;
      const copy = Number(e.data?.copy);
      if (!agent || !Number.isFinite(copy) || copy < 1) continue;
      if (e.kind === "agent_spawned") spawned.add(`${agent}#${copy}`);
      else retired.push({ id: `leave:${r.run_id}:${e.seq}`, agent, copy });
    }
  }
  const copies = liveCopies(input.live ?? [], catalog, spawned, retired.filter((x) => !seen.trips.has(x.id)));
  const flashes: Flash[] = [];
  for (const r of ordered) for (const fl of flows.get(r.run_id)?.flashes ?? []) if (!played.has(fl.id)) flashes.push({ ...fl, agent: fl.agent ? deskAgent(fl.agent, roles) : null });
  flashes.sort((a, b) => (a.at < b.at ? -1 : a.at > b.at ? 1 : a.seq - b.seq));

  const list = Object.values(agents);
  return {
    agents,
    documents,
    packets: packets.slice(-MAX_PACKETS),
    gestures,
    leaseWaits,
    stamp,
    route,
    boards: boardViews(teams, ordered, details),
    mission: missionRows(ordered, details, approvals, roles),
    handover,
    drops: documents
      .filter((d) => d.delivered && seen.delivered.has(d.id) && !played.has(`drop:${d.id}`))
      .reverse()
      .map((d) => ({ id: `drop:${d.id}`, docId: d.id, agent: d.agent })),
    copies,
    messages,
    flashes,
    roles,
    counts: {
      working: list.filter((a) => a.kind === "working" || a.kind === "tool" || a.kind === "planning").length + copies.filter((c) => !c.leaving && ACTIVE_LIVE.has(c.status)).length,
      waiting: pendingRunApprovals.length,
      // A dropped file's read mark is the server's (GET /v1/reports), counted by the screen.
      unread: documents.filter((d) => d.delivered && d.kind !== "file" && !seen.read.has(d.id)).length,
      incoming: documents.filter((d) => !d.delivered).length,
    },
  };
}

// What moves between the desks and what each agent shows beyond its activity, derived from the run
// events. Pure, like the reducer it serves (reducer.ts):
//   - task packets: one out from the parent's desk to the child's on each `delegated`, one back on
//     the child's `task_finished`;
//   - gestures, played once: `compacted` (a paper shuffle), `tool_refused` (a shake of the head),
//     `die` (wait-die abort: a red flash on the rack's beam);
//   - lease waits: `lease_wait` until the task gets its lease (`lease_acquired`), dies, or moves on;
//   - stuck: a `stuck` verdict, until a tool call succeeds or the task ends;
//   - thinking: the model tier of the task's newest `model_called` (or its own tier);
//   - the Verifier's stamp: its newest task and verdict from its result (pass, fail, partial), or
//     "unchecked" when it ended with no verdict, as the runtime itself reads it (runtime.py);
//   - v1.01 (docs/V1_01_PLAN.md sections 6 and 12): messages along the comms graph (`message_sent`, a
//     walk) and refused ones (`message_refused`, a "not allowed" sign), the phone dock (`phone_sent`),
//     and recovery: a retry bubble (`model_retry`, `recovery` model_failure), "fixing my call" (a
//     malformed call repaired), a red "!" on the monitor (a doom loop escalated), a fresh copy walking
//     in (a handoff), a "budget" card (paused on the budget), "waiting for network" (a provider
//     outage), the goal board flashing (drift), a torn page (a bad code change reverted), and the
//     racks: amber then green (a lost device restarted), the deploy rack red then green (a rollback).
// Packets, gestures and the stamp are "played" by the scene once (store.ts keeps those marks), so a
// remount or a second look never replays them; anything that happened before the office opened
// (`history`) is never played at all.
import type { Run, RunEvent, RunTask } from "../../../lib/api/runtime";

export type GestureKind = "shuffle" | "shake" | "die" | "fix" | "tear" | "respawn";

/** A message sent along an allowed edge (`message_sent`): its sender walks it over. */
export interface Message {
  /** `msg:{run}:{seq}`. */
  id: string;
  runId: string;
  seq: number;
  from: string;
  to: string;
  kind: string;
  summary: string;
  at: string;
  /** It happened while she watched: its sender walks it over. */
  live: boolean;
}

/** A one-shot sign or light, played once by the scene: `{kind}:{run}:{seq}`. */
export interface Flash {
  id: string;
  agent: string | null;
  seq: number;
  at: string;
  /** refusal: the agent it may not message; rack: the rack (a device id, or "deploy"). */
  target: string | null;
  kind: "refusal" | "phone" | "restart" | "rollback" | "drift";
}

export interface Packet {
  /** `pkt:{run}:{seq}` of the event that sent it. */
  id: string;
  runId: string;
  dir: "out" | "back";
  from: string;
  to: string;
  /** An outgoing packet rides with its sender's handoff walk (this trip id) while that walk is on. */
  trip: string | null;
  /** The handoff walk of its delegation (outgoing packets): once that walk has ended, so has the packet. */
  walk: string | null;
  /** A packet coming back: did the child's task complete? */
  ok: boolean;
}

export interface Gesture {
  /** `g:{run}:{seq}`. */
  id: string;
  agent: string;
  kind: GestureKind;
  /** For a die: the resource it could not get. */
  resource: string | null;
}

export interface LeaseWait {
  agent: string;
  runId: string;
  taskId: string;
  resource: string;
  /** The agent holding it, as the event names it. */
  holder: string | null;
  /** "wait (older)" or "die (younger)", as the wait-die rule decided. */
  rule: string | null;
}

/** The Verifier's verdict: its own pass, fail or partial, or "unchecked" when it gave none. */
export type Verdict = "pass" | "fail" | "partial" | "unchecked";

export interface Stamp {
  /** `stamp:{task id}`. */
  id: string;
  runId: string;
  taskId: string;
  /** Null while the Verifier is still checking. */
  verdict: Verdict | null;
  /** The verdict came in while the office watched, and the stamp has not been played: animate it. */
  animate: boolean;
}

/** At most this many packets are shown in flight (the newest). */
export const MAX_PACKETS = 16;

const LEASE_RESOLVED = new Set(["lease_acquired", "die", "lease_timeout", "tool_started", "tool_finished", "tool_refused", "task_finished"]);

export interface TaskFlow {
  wait: LeaseWait | null;
  stuck: boolean;
  /** The tier of the newest model_called of this task. */
  modelTier: string | null;
  /** A model call failed and is retried (until the next call, tool or end). */
  retrying: boolean;
  /** Its provider is out: queued until the network is back (until its next model call or tool). */
  outage: boolean;
  /** Paused on its budget, waiting for her to raise it or stop (until raised or the end). */
  budget: boolean;
  /** The same failing call three times: escalated to its lead (until a call succeeds or the end). */
  alarm: boolean;
}

export interface RunFlow {
  packets: Packet[];
  /** The newest live gesture of each agent (played or not; the caller drops played ones). */
  gestures: Map<string, Gesture & { seq: number }>;
  tasks: Map<string, TaskFlow>;
  /** Messages along the comms graph, oldest first (`live` marks those sent while she watched). */
  messages: Message[];
  /** Live one-shot signs and lights, oldest first. */
  flashes: Flash[];
}

/** A device a lost-device recovery names, as the rack it is on. */
const DEVICE_RACK: Record<string, string> = { desktop: "desktop", computer: "desktop", browser: "browser", terminal: "terminal", editor: "editor" };

function recoveryGesture(d: Record<string, unknown>): GestureKind | null {
  if (d.kind === "malformed_call" && (d.action === "repaired" || d.action === "schema_error")) return "fix";
  if (d.kind === "bad_code_change" && d.action === "reverted") return "tear";
  if (d.action === "handoff") return "respawn";
  return null;
}

const str = (v: unknown): string | null => (typeof v === "string" && v.trim() ? v.trim() : null);

/**
 * One pass over a run's events. `live(seq)` says whether an event happened after the office opened.
 * `handoffTrip(agent)` is the id of that agent's current handoff walk, if any.
 */
export function scanFlow(run: Run, events: readonly RunEvent[], live: (seq: number) => boolean, handoffTrip: (agent: string) => string | null): RunFlow {
  const byId = new Map(run.tasks.map((t) => [t.task_id, t]));
  const delegatedChildren = new Set<string>();
  const packets: Packet[] = [];
  const gestures = new Map<string, Gesture & { seq: number }>();
  const tasks = new Map<string, TaskFlow>();
  const messages: Message[] = [];
  const flashes: Flash[] = [];
  const flash = (e: RunEvent, kind: Flash["kind"], agent: string | null, target: string | null) => {
    if (live(e.seq)) flashes.push({ id: `${kind}:${run.run_id}:${e.seq}`, agent, seq: e.seq, at: e.at, target, kind });
  };
  const flow = (id: string) => {
    let f = tasks.get(id);
    if (!f) {
      f = { wait: null, stuck: false, modelTier: null, retrying: false, outage: false, budget: false, alarm: false };
      tasks.set(id, f);
    }
    return f;
  };
  for (const e of events) {
    const d = e.data ?? {};
    if (e.kind === "delegated") {
      const child = str(d.child);
      const to = str(d.agent);
      if (child) delegatedChildren.add(child);
      if (e.agent && to && to !== e.agent && live(e.seq)) {
        const tripId = `handoff:${run.run_id}:${e.seq}`;
        packets.push({ id: `pkt:${run.run_id}:${e.seq}`, runId: run.run_id, dir: "out", from: e.agent, to, trip: handoffTrip(e.agent) === tripId ? tripId : null, walk: tripId, ok: true });
      }
      continue;
    }
    if (e.kind === "message_sent") {
      const from = str(d.from) ?? e.agent;
      const to = str(d.to);
      if (from && to) messages.push({ id: `msg:${run.run_id}:${e.seq}`, runId: run.run_id, seq: e.seq, from, to, kind: str(d.kind) ?? "handoff", summary: str(d.summary) ?? "", at: e.at, live: live(e.seq) });
      continue;
    }
    if (e.kind === "message_refused") {
      flash(e, "refusal", str(d.from) ?? e.agent, str(d.to));
      continue;
    }
    if (e.kind === "phone_sent") {
      flash(e, "phone", e.agent, null);
      continue;
    }
    if (e.kind === "goal_checked" && (d.drift === "warn" || d.drift === "off")) flash(e, "drift", e.agent, null);
    if (e.kind === "recovery") {
      if (d.kind === "drift") flash(e, "drift", e.agent, null);
      if (d.kind === "lost_device" && (d.action === "replayed" || d.action === "asked_before_replay")) flash(e, "restart", e.agent, DEVICE_RACK[String(d.device)] ?? null);
      if (d.kind === "bad_deploy" && d.action === "rolled_back") flash(e, "rollback", e.agent, "deploy");
    }
    if (!e.task_id) continue;
    const f = flow(e.task_id);
    switch (e.kind) {
      case "model_retry":
        f.retrying = true;
        break;
      case "model_called":
        f.retrying = false;
        f.outage = false;
        break;
      case "tool_started":
        f.retrying = false;
        f.outage = false;
        break;
      case "tool_finished":
        f.retrying = false;
        if (d.ok === true) f.alarm = false;
        break;
      case "task_finished":
        f.retrying = false;
        f.outage = false;
        f.budget = false;
        f.alarm = false;
        break;
      case "recovery":
        if (d.kind === "model_failure") f.retrying = true;
        if (d.kind === "provider_outage") f.outage = true;
        if (d.kind === "budget") f.budget = d.action === "paused";
        if (d.kind === "doom_loop" && d.action === "escalated") f.alarm = true;
        break;
      default:
        break;
    }
    if (LEASE_RESOLVED.has(e.kind)) f.wait = null;
    switch (e.kind) {
      case "lease_wait": {
        const resource = str(d.resource);
        if (resource && e.agent) f.wait = { agent: e.agent, runId: run.run_id, taskId: e.task_id, resource, holder: str(d.holder_agent), rule: str(d.rule) };
        break;
      }
      case "stuck":
        if (d.stuck !== false) f.stuck = true;
        break;
      case "tool_finished":
        if (d.ok === true) f.stuck = false;
        break;
      case "model_called":
        f.modelTier = str(d.tier) ?? f.modelTier;
        break;
      case "task_finished": {
        f.stuck = false;
        const t = byId.get(e.task_id);
        const parent = t?.parent_id ? byId.get(t.parent_id) : undefined;
        if (t && parent && parent.agent !== t.agent && delegatedChildren.has(t.task_id) && live(e.seq)) {
          packets.push({ id: `pkt:${run.run_id}:${e.seq}`, runId: run.run_id, dir: "back", from: t.agent, to: parent.agent, trip: null, walk: null, ok: str(d.state) === "completed" });
        }
        break;
      }
      default:
        break;
    }
    const kind: GestureKind | null = e.kind === "compacted" ? "shuffle" : e.kind === "tool_refused" ? "shake" : e.kind === "die" ? "die" : e.kind === "recovery" ? recoveryGesture(d) : null;
    if (kind && e.agent && live(e.seq)) {
      gestures.set(e.agent, { id: `g:${run.run_id}:${e.seq}`, agent: e.agent, kind, resource: kind === "die" ? str(d.resource) : null, seq: e.seq });
    }
  }
  return { packets, gestures, tasks, messages, flashes };
}

const ENDED = new Set(["completed", "failed", "canceled", "rejected"]);

/**
 * The Verifier's verdict on its task, read as the runtime reads it (`_after_verify`): the
 * `verdict` of its result when that is pass, fail or partial. A Verifier that ended without one
 * (no result, a failed or canceled task, the runtime's own "unchecked", or a value it does not
 * know) is "unchecked": the run went on without a check, which is not a rejection. Null while it
 * is still checking.
 */
export function verdictOf(task: RunTask): Verdict | null {
  if (!ENDED.has(task.state)) return null;
  const v = (task.result as { verdict?: unknown } | null | undefined)?.verdict;
  return v === "pass" || v === "fail" || v === "partial" ? v : "unchecked";
}

/**
 * The document on the review table: the newest run's newest Verifier task. `finishedLive` says
 * whether that task's verdict came in while the office watched.
 */
export function stampOf(runsNewestFirst: readonly Run[], finishedLive: (run: Run, taskId: string) => boolean, played: ReadonlySet<string>, verifier = "Verifier"): Stamp | null {
  for (const run of runsNewestFirst) {
    const tasks = run.tasks.filter((t) => t.agent === verifier);
    const task = tasks[tasks.length - 1];
    if (!task) continue;
    const verdict = verdictOf(task);
    const id = `stamp:${task.task_id}`;
    return { id, runId: run.run_id, taskId: task.task_id, verdict, animate: verdict !== null && finishedLive(run, task.task_id) && !played.has(id) };
  }
  return null;
}

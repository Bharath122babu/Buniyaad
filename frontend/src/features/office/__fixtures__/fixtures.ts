// Typed access to the recorded backend responses in this folder (see README.md), and `replay`,
// which rebuilds what GET /v1/runs/{id} would have said at any seq of a recorded run: the task
// states follow the run's own task_state events, and the run's status its run_finished event.
import type { Approval } from "../../../lib/api/agents";
import type { Catalog, Run, RunEvent, RunSummary } from "../../../lib/api/runtime";
import catalogJson from "./catalog.json";
import codeJson from "./code.json";
import codeV101Json from "./code_v101.json";
import canceledJson from "./code_canceled.json";
import waitingJson from "./code_waiting.json";
import computerJson from "./computer.json";
import planJson from "./plan.json";
import researchRejectJson from "./research_reject.json";

export interface Recorded {
  run: Run;
  events: RunEvent[];
  approvals: Approval[];
}

export const catalog = catalogJson as unknown as Catalog;
export const code = codeJson as unknown as Recorded;
/** A /code run recorded from the v1.01 backend (the Conductor's root task, goal boards, the L4 cascade row). */
export const codeV101 = codeV101Json as unknown as Recorded;
export const codeWaiting = waitingJson as unknown as Recorded & { runs: RunSummary[] };
export const codeCanceled = canceledJson as unknown as Recorded;
export const computer = computerJson as unknown as Recorded;
export const plan = planJson as unknown as Recorded;
export const researchReject = researchRejectJson as unknown as Recorded;

export function summary(run: Run): RunSummary {
  const answer = run.answer === null ? null : typeof run.answer === "string" ? run.answer : run.answer.text;
  return { run_id: run.run_id, text: run.text, status: run.status, pod: run.pod, created_at: run.created_at, finished_at: run.finished_at, answer_preview: answer ? answer.slice(0, 160) : null };
}

/** The run as the server showed it once events up to `seq` had happened. */
export function replay(rec: Recorded, seq: number): { run: Run; events: RunEvent[] } {
  const events = rec.events.filter((e) => e.seq <= seq);
  const state = new Map<string, string>();
  const born = new Set<string>();
  for (const e of events) {
    if (!e.task_id) continue;
    if (e.kind === "task_created") {
      born.add(e.task_id);
      state.set(e.task_id, "submitted");
    }
    if (e.kind === "task_state") state.set(e.task_id, String(e.data?.to));
  }
  const fin = events.find((e) => e.kind === "run_finished");
  const anyWaiting = [...state.values()].includes("input_required");
  const status = fin ? (String(fin.data?.status) as Run["status"]) : anyWaiting ? "input_required" : "working";
  const tasks = rec.run.tasks
    .filter((t) => born.has(t.task_id))
    .map((t) => {
      const st = state.get(t.task_id) as Run["tasks"][number]["state"];
      const terminal = ["completed", "failed", "canceled", "rejected"].includes(st);
      return { ...t, state: st, result: terminal ? t.result : null };
    });
  return {
    run: { ...rec.run, status, tasks, answer: fin ? rec.run.answer : null, error: fin ? rec.run.error : null, finished_at: fin ? rec.run.finished_at : null },
    events,
  };
}

/** The approval a recorded run asked for, as the pending inbox lists it. */
export function pendingApproval(rec: Recorded, approvalId: string): Approval {
  const ev = rec.events.find((e) => e.kind === "approval_requested" && e.data?.approval_id === approvalId);
  const found = rec.approvals.find((a) => a.approval_id === approvalId);
  if (found) return { ...found, status: "pending", result: null, decided_at: null };
  return {
    approval_id: approvalId,
    goal_id: null,
    run_id: rec.run.run_id,
    step_id: ev?.task_id ?? null,
    kind: (ev?.data?.kind as Approval["kind"]) ?? "question",
    title: String(ev?.data?.title ?? ""),
    // Only the approval's own detail, never its title: the event names none, so there is none.
    detail: typeof ev?.data?.detail === "string" ? ev.data.detail : "",
    payload: { tool: ev?.data?.tool },
    status: "pending",
    created_at: ev?.at ?? rec.run.created_at,
  };
}

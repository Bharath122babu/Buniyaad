// The mission board in her office: the active runs, then the recent ones, with each run's
// request, status, pod and how many of its approvals wait for her; and which agents worked on it, so
// picking a run can fly the camera to them and light them up. Pure.
import type { Approval } from "../../../lib/api/agents";
import { isRunFinished, type Run, type RunSummary } from "../../../lib/api/runtime";
import { deskAgent, leadTask, type Roles } from "./roles";

/** Rows on the board (all active runs first, then recent ones up to this many in all). */
export const MISSION_ROWS = 8;

export interface MissionRow {
  runId: string;
  text: string;
  status: RunSummary["status"];
  pod: string | null;
  active: boolean;
  /** Pending approvals of this run. */
  waiting: number;
  createdAt: string;
  /** Agents with a task in the run (from its record), in the order they joined it. */
  agents: string[];
  /** The agent that did the run's work (the root's last child that is not the Verifier or the Personal Assistant). */
  lead: string | null;
}

export function missionRows(runs: readonly RunSummary[], details: Readonly<Record<string, Run>>, approvals: readonly Approval[], roles: Roles, max = MISSION_ROWS): MissionRow[] {
  const ordered = [...runs].sort((a, b) => (a.created_at < b.created_at ? 1 : a.created_at > b.created_at ? -1 : a.run_id < b.run_id ? 1 : -1));
  const pending = new Map<string, number>();
  for (const a of approvals) if (a.status === "pending" && a.run_id) pending.set(a.run_id, (pending.get(a.run_id) ?? 0) + 1);
  const row = (r: RunSummary): MissionRow => {
    const d = details[r.run_id];
    const status = d?.status ?? r.status;
    const agents: string[] = [];
    for (const t of d?.tasks ?? []) {
      const who = deskAgent(t.agent, roles);
      if (!agents.includes(who)) agents.push(who);
    }
    const lead = d ? leadTask(d, roles) : null;
    return {
      runId: r.run_id,
      text: r.text,
      status,
      pod: d?.pod ?? r.pod,
      active: !isRunFinished(status),
      waiting: pending.get(r.run_id) ?? 0,
      createdAt: r.created_at,
      agents,
      lead: lead ? deskAgent(lead.agent, roles) : null,
    };
  };
  const all = ordered.map(row);
  const active = all.filter((r) => r.active);
  const recent = all.filter((r) => !r.active);
  return [...active, ...recent].slice(0, Math.max(max, active.length));
}

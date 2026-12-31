// The route panel over the Orchestrator's desk: the current run's route decisions (GET /v1/runs/{id} `route`),
// one row per level L0 to L4 in order, lit once the router has decided at that level, with the team, agent and
// tier it chose and the cascade step (L4). The current run is the newest unfinished one, or else the newest. Pure.
import { isRunFinished, type Run, type RunSummary } from "../../../lib/api/runtime";

export const ROUTE_LEVELS = ["L0", "L1", "L2", "L3", "L4"] as const;
export type RouteLevelId = (typeof ROUTE_LEVELS)[number];

export interface RouteRow {
  level: RouteLevelId;
  /** The level's last decision, or null if the router has not decided (or skipped) it. */
  decision: string | null;
  /** The rule or reason it gives, when it gives one. */
  rule: string | null;
  /** How many decisions it made at this level (an L4 tier can be raised once). */
  count: number;
}

export interface RouteView {
  runId: string;
  text: string;
  live: boolean;
  rows: RouteRow[];
  /** How many rows are lit. */
  lit: number;
  /** The team chosen (a team id; v5 runs named a pod). */
  pod: string | null;
  agent: string | null;
  /** L4: the model tier it runs on, and the cascade step (0 the cheapest tier, 1 one retry up). */
  tier: string | null;
  cascade: number | null;
}

const str = (v: unknown): string | null => (typeof v === "string" && v.trim() ? v.trim() : null);

/** The run the front desk shows: the newest unfinished run with its record, or else the newest one. */
export function currentRun(runs: readonly RunSummary[], details: Readonly<Record<string, Run>>): Run | null {
  const ordered = [...runs].sort((a, b) => (a.created_at < b.created_at ? 1 : a.created_at > b.created_at ? -1 : 0));
  const withDetail = ordered.map((r) => details[r.run_id]).filter((r): r is Run => r !== undefined);
  return withDetail.find((r) => !isRunFinished(r.status)) ?? withDetail[0] ?? null;
}

/** The route panel of one run. `teams` are the catalogue's team ids (a level that decides one names it). */
export function routeView(run: Run, teams: readonly string[]): RouteView {
  const rows: RouteRow[] = ROUTE_LEVELS.map((level) => ({ level, decision: null, rule: null, count: 0 }));
  let pod: string | null = run.pod ?? null;
  let agent: string | null = null;
  let tier: string | null = null;
  let cascade: number | null = null;
  for (const entry of run.route ?? []) {
    const row = rows.find((r) => r.level === entry.level);
    if (!row) continue;
    row.decision = str(entry.decision);
    row.rule = str(entry.detail?.rule) ?? str(entry.detail?.why);
    row.count += 1;
    if (entry.level !== "L3" && entry.level !== "L4" && row.decision && teams.includes(row.decision)) pod = row.decision;
    if (entry.level === "L3") {
      agent = row.decision;
      pod = str(entry.detail?.pod) ?? str(entry.detail?.team) ?? pod;
    }
    if (entry.level === "L4") {
      pod = str(entry.detail?.team) ?? pod;
      agent = str(entry.detail?.agent) ?? agent;
      tier = str(entry.detail?.tier) ?? row.decision;
      const step = entry.detail?.cascade_step;
      cascade = typeof step === "number" ? step : cascade;
    }
  }
  return { runId: run.run_id, text: run.text, live: !isRunFinished(run.status), rows, lit: rows.filter((r) => r.decision !== null).length, pod, agent, tier, cascade };
}

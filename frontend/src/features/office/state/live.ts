// The temporary copies of GET /v1/agents/live (docs/V1_01_PLAN.md section 13): a copy above the first (`temp`)
// works at a spare desk of its agent's room or bay; one spawned while she watched (`agent_spawned`) walks in from
// the door, and one retired (`agent_retired`) walks out of it and is gone. A copy's spare desk depends only on
// its agent and copy number, so it never moves when another copy comes or goes. Pure.
import type { Catalog, GoalBoard, LiveAgent, LiveStatus } from "../../../lib/api/runtime";
import { sections, spareId } from "./layout";

export interface TempCopy {
  /** `{agent}#{copy}`. */
  key: string;
  agent: string;
  copy: number;
  status: LiveStatus;
  /** Its spare desk (a layout spare's id), or null when its section has none left for it. */
  deskId: string | null;
  goal: GoalBoard | null;
  lastLine: string;
  /** Spawned while she watched: it comes in from the door. */
  arriving: boolean;
  /** Retired: it walks to the door and leaves (`leave:{run}:{seq}`, reported when it is out). */
  leaving: string | null;
}

/** The spare desk of an agent's n-th copy (n >= 1): the slots of the agents before it in its section, then its own. */
export function spareDeskOf(catalog: Catalog, agent: string, copy: number): string | null {
  const copiesOf = new Map(catalog.agents.map((a) => [a.name, Math.max(1, a.max_copies ?? 1)]));
  for (const [room, parts] of sections(catalog)) {
    for (const part of parts) {
      const at = part.agents.indexOf(agent);
      if (at < 0) continue;
      let slot = 0;
      for (const before of part.agents.slice(0, at)) slot += (copiesOf.get(before) ?? 1) - 1;
      slot += copy - 1;
      return copy >= 1 && copy < (copiesOf.get(agent) ?? 1) && slot < part.spares ? spareId(room, part.bay?.id ?? null, slot) : null;
    }
  }
  return null;
}

/**
 * The copies to draw: every temporary copy the live list has, and every one retired while she watched whose walk
 * out has not ended (`leaving`, not in the list any more). `spawned` holds `{agent}#{copy}` of the copies spawned
 * while she watched.
 */
export function liveCopies(live: readonly LiveAgent[], catalog: Catalog, spawned: ReadonlySet<string>, retired: readonly { id: string; agent: string; copy: number }[]): TempCopy[] {
  const out: TempCopy[] = [];
  const present = new Set<string>();
  for (const row of live) {
    if (!row.temp || row.copy < 1) continue;
    const key = `${row.agent}#${row.copy}`;
    present.add(key);
    out.push({ key, agent: row.agent, copy: row.copy, status: row.status, deskId: spareDeskOf(catalog, row.agent, row.copy), goal: row.goal, lastLine: row.last_line, arriving: spawned.has(key), leaving: null });
  }
  for (const r of retired) {
    const key = `${r.agent}#${r.copy}`;
    if (present.has(key) || out.some((c) => c.key === key)) continue;
    out.push({ key, agent: r.agent, copy: r.copy, status: "idle", deskId: null, goal: null, lastLine: "", arriving: false, leaving: r.id });
  }
  return out.sort((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
}

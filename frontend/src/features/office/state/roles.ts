// Who plays which part in the office, from the catalogue's roles (never from fixed names, apart from the two
// the backend itself names): the Orchestrator routes (the route panel is over its desk, it takes the paper she
// hands over and plans at its board), the Personal Assistant writes her answers and brings them to her, each
// team's lead does its run's work, and the Verifier checks it at the review table. Pure.
import type { Catalog, Run, RunTask } from "../../../lib/api/runtime";
import { VERIFIER } from "./layout";

/**
 * The run's root task: the code that routes (docs/V1_01_API.md notes). It is not an agent and has no desk; the
 * office draws what it sends from the Orchestrator's desk, as the Orchestrator is the agent that routes.
 */
export const CONDUCTOR = "Conductor";

export interface Roles {
  orchestrator: string | null;
  assistant: string | null;
  verifier: string | null;
  /** The lead of each team, by team id. */
  leads: Record<string, string>;
}

export function rolesOf(catalog: Pick<Catalog, "agents" | "teams">): Roles {
  const names = new Set(catalog.agents.map((a) => a.name));
  const leads: Record<string, string> = {};
  for (const t of catalog.teams ?? []) if (names.has(t.lead)) leads[t.id] = t.lead;
  return {
    orchestrator: catalog.agents.find((a) => a.role === "orchestrator")?.name ?? null,
    assistant: catalog.agents.find((a) => a.role === "assistant")?.name ?? null,
    verifier: names.has(VERIFIER) ? VERIFIER : null,
    leads,
  };
}

/** The agent whose desk stands in for `agent`: the Conductor's is the Orchestrator's; everyone else's is their own. */
export const deskAgent = (agent: string, roles: Roles): string => (agent === CONDUCTOR && roles.orchestrator ? roles.orchestrator : agent);

/** The root's helpers: the Verifier checks the work and the Personal Assistant writes it up; neither did it. */
const helper = (agent: string, roles: Roles) => agent === roles.verifier || agent === roles.assistant;

/** The task that did the run's work: the root's last child that is not the Verifier or the Personal Assistant. */
export function leadTask(run: Run, roles: Roles): RunTask | null {
  const root = run.tasks.find((t) => t.parent_id === null) ?? null;
  if (!root) return null;
  const kids = run.tasks.filter((t) => t.parent_id === root.task_id && !helper(t.agent, roles));
  return kids[kids.length - 1] ?? root;
}

/**
 * Who brings a finished run's answer to her tray: the Personal Assistant when it worked on the run (it writes her
 * answer), else the run's lead; never the Conductor, which has no desk (then the Orchestrator).
 */
export function delivererOf(run: Run, roles: Roles): string | null {
  if (roles.assistant && run.tasks.some((t) => t.agent === roles.assistant)) return roles.assistant;
  const lead = leadTask(run, roles)?.agent ?? null;
  return lead ? deskAgent(lead, roles) : roles.orchestrator;
}

/** Agents whose own tasks are never a worker's report: the Conductor and the root's helpers. */
export const isLoopAgent = (agent: string, roles: Roles) => agent === CONDUCTOR || helper(agent, roles);

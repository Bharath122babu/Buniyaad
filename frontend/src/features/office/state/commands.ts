// The command box (docs/V1_01_PLAN.md section 6): every line goes to POST /v1/commands, which answers with a
// `message` for her; `/go` and `/call` also move the office. Autocomplete offers the commands and, after one that
// takes an agent, the catalogue's agent names. Pure.
import type { CommandResult } from "../../../lib/api/runtime";

/** The commands, as the backend's /help lists them; `agent` marks those whose first argument is an agent. */
export const COMMANDS: readonly { name: string; agent: boolean; arg: string | null }[] = [
  { name: "/go", agent: true, arg: null },
  { name: "/call", agent: true, arg: null },
  { name: "/ask", agent: true, arg: "text" },
  { name: "/assign", agent: true, arg: "task" },
  { name: "/pin", agent: true, arg: "task" },
  { name: "/unpin", agent: true, arg: null },
  { name: "/pause", agent: true, arg: null },
  { name: "/resume", agent: true, arg: null },
  { name: "/stop", agent: false, arg: "run" },
  { name: "/status", agent: false, arg: null },
  { name: "/goals", agent: true, arg: null },
  { name: "/inbox", agent: false, arg: null },
  { name: "/team", agent: false, arg: "name" },
  { name: "/route", agent: false, arg: "text" },
  { name: "/cost", agent: false, arg: null },
  { name: "/help", agent: false, arg: null },
  { name: "/project", agent: false, arg: "stock UrbanThread" },
];

export const MAX_COMPLETIONS = 8;

/**
 * What to offer for the text typed so far: commands that start with it (while she types the command's
 * name), else, after a command that takes an agent, the agent names that start with what follows it (case
 * does not matter). Each completion is the whole line to put in the box.
 */
export function completions(text: string, agents: readonly string[], max = MAX_COMPLETIONS): string[] {
  if (!text.startsWith("/")) return [];
  const space = text.indexOf(" ");
  if (space < 0) {
    const t = text.toLowerCase();
    return COMMANDS.filter((c) => c.name.startsWith(t) && c.name !== t).map((c) => `${c.name} `).slice(0, max);
  }
  const name = text.slice(0, space).toLowerCase();
  const cmd = COMMANDS.find((c) => c.name === name);
  if (!cmd?.agent) return [];
  const rest = text.slice(space + 1).toLowerCase();
  // Once a whole agent name is typed (and maybe more), there is nothing left to offer.
  if (agents.some((a) => rest === a.toLowerCase() || rest.startsWith(`${a.toLowerCase()} `))) return [];
  return agents
    .filter((a) => a.toLowerCase().startsWith(rest))
    .map((a) => `${cmd.name} ${a}${cmd.arg ? " " : ""}`)
    .slice(0, max);
}

/** What the office does with a command's answer, besides showing its message. */
export type CommandEffect =
  | { kind: "go"; agent: string }
  | { kind: "call"; agent: string }
  | { kind: "run"; runId: string }
  | { kind: "inbox" }
  | { kind: "none" };

const str = (v: unknown) => (typeof v === "string" && v ? v : null);

/**
 * `/go` can visit a known desk even when its owner is unavailable (otherwise the message says why: busy, paused,
 * offline); `/call` brings the agent to her only when it is coming; plain text started a run (her paper goes to
 * the Orchestrator); `/inbox` opens the inbox.
 */
export function commandEffect(r: CommandResult): CommandEffect {
  if (!r.ok) return { kind: "none" };
  const agent = str(r.result.agent);
  if (r.kind === "go" && agent && (r.result.available === true || r.result.visit_desk === true)) return { kind: "go", agent };
  if (r.kind === "call" && agent && r.result.coming === true) return { kind: "call", agent };
  if (r.kind === "run") {
    const runId = str(r.result.run_id);
    if (runId) return { kind: "run", runId };
  }
  if (r.kind === "inbox") return { kind: "inbox" };
  return { kind: "none" };
}

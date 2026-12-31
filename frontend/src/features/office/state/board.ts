// The plan boards: each team room's whiteboard draws the task tree of that team's active run (its
// tasks and their parent_id, coloured by state). This file picks the run and lays the tree out on
// the board; the scene only draws the result (scene/Boards.tsx). Pure.
import { isRunFinished, type Run, type RunSummary, type RunTask, type TaskState } from "../../../lib/api/runtime";

/** The most tasks drawn on one board (a deeper plan is cut, and the board says how many more). */
export const MAX_BOARD_NODES = 28;

export interface TreeNode {
  taskId: string;
  agent: string;
  state: TaskState;
  depth: number;
  /** Horizontal place, 0 (left) to 1 (right). */
  x: number;
  /** Index of the parent in `nodes`, or -1 for a root. */
  parent: number;
  /** The task belongs to the board's own team (a task's `pod` is its team id). */
  mine: boolean;
}

export interface TaskTreeLayout {
  nodes: TreeNode[];
  depth: number;
  /** Tasks left off the board. */
  hidden: number;
}

export interface BoardView {
  runId: string;
  text: string;
  status: Run["status"];
  tree: TaskTreeLayout;
}

/**
 * Lay a task tree out top-down: each leaf gets the next slot from the left, each parent sits over
 * the middle of its children. Tasks whose parent is not in the list are roots. Order follows the
 * tasks' own order (the server lists them as they were created).
 */
export function layoutTaskTree(tasks: readonly RunTask[], mine: (t: RunTask) => boolean = () => false, max = MAX_BOARD_NODES): TaskTreeLayout {
  const ids = new Set(tasks.map((t) => t.task_id));
  const kids = new Map<string | null, RunTask[]>();
  for (const t of tasks) {
    const p = t.parent_id && ids.has(t.parent_id) ? t.parent_id : null;
    const list = kids.get(p) ?? [];
    list.push(t);
    kids.set(p, list);
  }
  // Breadth-first up to `max`, so a deep branch never pushes the top of the plan off the board.
  const kept = new Set<string>();
  const queue = [...(kids.get(null) ?? [])];
  while (queue.length > 0 && kept.size < max) {
    const t = queue.shift()!;
    kept.add(t.task_id);
    queue.push(...(kids.get(t.task_id) ?? []));
  }
  const nodes: TreeNode[] = [];
  const index = new Map<string, number>();
  const slot = new Map<string, number>();
  let leaves = 0;
  let deepest = 0;
  const visit = (t: RunTask, depth: number, parent: number) => {
    const i = nodes.length;
    index.set(t.task_id, i);
    nodes.push({ taskId: t.task_id, agent: t.agent, state: t.state, depth, x: 0, parent, mine: mine(t) });
    deepest = Math.max(deepest, depth);
    const children = (kids.get(t.task_id) ?? []).filter((c) => kept.has(c.task_id));
    if (children.length === 0) slot.set(t.task_id, leaves++);
    else {
      for (const c of children) visit(c, depth + 1, i);
      const first = slot.get(children[0]!.task_id)!;
      const last = slot.get(children[children.length - 1]!.task_id)!;
      slot.set(t.task_id, (first + last) / 2);
    }
  };
  for (const r of (kids.get(null) ?? []).filter((t) => kept.has(t.task_id))) visit(r, 0, -1);
  for (const n of nodes) n.x = leaves <= 1 ? 0.5 : slot.get(n.taskId)! / (leaves - 1);
  return { nodes, depth: deepest, hidden: tasks.length - kept.size };
}

const newestFirst = (runs: readonly RunSummary[]) => [...runs].sort((a, b) => (a.created_at < b.created_at ? 1 : a.created_at > b.created_at ? -1 : 0));

/**
 * The run each team room's board draws: the newest unfinished run with a task of that team, or else the newest
 * such run. Boards with no run are left out.
 */
export function boardViews(teamIds: readonly string[], runs: readonly RunSummary[], details: Readonly<Record<string, Run>>): Record<string, BoardView> {
  const ordered = newestFirst(runs)
    .map((r) => details[r.run_id])
    .filter((r): r is Run => r !== undefined);
  const out: Record<string, BoardView> = {};
  const pick = (key: string, has: (t: RunTask) => boolean) => {
    const touching = ordered.filter((r) => r.tasks.some(has));
    const run = touching.find((r) => !isRunFinished(r.status)) ?? touching[0];
    if (run) out[key] = { runId: run.run_id, text: run.text, status: run.status, tree: layoutTaskTree(run.tasks, has) };
  };
  for (const team of teamIds) pick(team, (t) => t.pod === team);
  return out;
}

/** Colours of task states on the boards (and the legend). */
export const STATE_COLORS: Record<TaskState, string> = {
  submitted: "#94a3b8",
  working: "#22c55e",
  input_required: "#f59e0b",
  completed: "#38bdf8",
  failed: "#ef4444",
  canceled: "#64748b",
  rejected: "#e11d48",
};

// Adapted from Hermes3D src/features/retro-office/core/navigation.ts (MIT, © 2026 Luke The Dev).
// A walkability grid over the floor and A* on it. Coordinates are metres on the floor plane: x runs
// east, z runs south. Cells are square; a cell is blocked when any obstacle, grown by the walker's
// radius, covers its centre, so a path along free cells keeps a body clear of desks and walls.

export interface Vec2 {
  x: number;
  z: number;
}

/** An axis-aligned box on the floor; x1 < x2 and z1 < z2. */
export interface Rect {
  x1: number;
  z1: number;
  x2: number;
  z2: number;
}

export interface NavGrid {
  cols: number;
  rows: number;
  /** Cell size in metres. */
  cell: number;
  /** 1 = blocked, 0 = free; row-major (row = z). */
  cells: Uint8Array;
}

export function buildNavGrid(width: number, depth: number, cell: number, obstacles: readonly Rect[], pad: number): NavGrid {
  const cols = Math.ceil(width / cell);
  const rows = Math.ceil(depth / cell);
  const cells = new Uint8Array(cols * rows);
  for (const o of obstacles) {
    // Every cell whose centre lies inside the grown box.
    const c1 = Math.max(0, Math.ceil((o.x1 - pad) / cell - 0.5));
    const c2 = Math.min(cols - 1, Math.floor((o.x2 + pad) / cell - 0.5));
    const r1 = Math.max(0, Math.ceil((o.z1 - pad) / cell - 0.5));
    const r2 = Math.min(rows - 1, Math.floor((o.z2 + pad) / cell - 0.5));
    for (let r = r1; r <= r2; r++) for (let c = c1; c <= c2; c++) cells[r * cols + c] = 1;
  }
  // The outer ring is never walkable.
  for (let c = 0; c < cols; c++) {
    cells[c] = 1;
    cells[(rows - 1) * cols + c] = 1;
  }
  for (let r = 0; r < rows; r++) {
    cells[r * cols] = 1;
    cells[r * cols + cols - 1] = 1;
  }
  return { cols, rows, cell, cells };
}

export const cellOf = (g: NavGrid, x: number, z: number) => ({
  c: Math.min(g.cols - 1, Math.max(0, Math.floor(x / g.cell))),
  r: Math.min(g.rows - 1, Math.max(0, Math.floor(z / g.cell))),
});

/** Is the cell holding this point inside the grid and free? */
export function isFree(g: NavGrid, x: number, z: number): boolean {
  const c = Math.floor(x / g.cell);
  const r = Math.floor(z / g.cell);
  if (c < 0 || r < 0 || c >= g.cols || r >= g.rows) return false;
  return g.cells[r * g.cols + c] === 0;
}

/** The nearest free cell to (c, r), searching rings out to `maxRing`; null when none. */
function nearestFree(g: NavGrid, c: number, r: number, maxRing = 12): { c: number; r: number } | null {
  if (g.cells[r * g.cols + c] === 0) return { c, r };
  for (let d = 1; d <= maxRing; d++) {
    for (let dr = -d; dr <= d; dr++) {
      for (let dc = -d; dc <= d; dc++) {
        if (Math.abs(dr) !== d && Math.abs(dc) !== d) continue;
        const nr = r + dr;
        const nc = c + dc;
        if (nr < 0 || nc < 0 || nr >= g.rows || nc >= g.cols) continue;
        if (g.cells[nr * g.cols + nc] === 0) return { c: nc, r: nr };
      }
    }
  }
  return null;
}

const DIRS: readonly [number, number, number][] = [
  [1, 0, 1],
  [-1, 0, 1],
  [0, 1, 1],
  [0, -1, 1],
  [1, 1, Math.SQRT2],
  [1, -1, Math.SQRT2],
  [-1, 1, Math.SQRT2],
  [-1, -1, Math.SQRT2],
];

/**
 * A path of waypoints from (sx, sz) to (ex, ez), ending exactly at the goal; [] when the goal cannot
 * be reached. A start or goal on a blocked cell is moved to the nearest free cell first (a seat may
 * sit just inside a desk's padding). Diagonal steps need both side cells free, so no corner is cut.
 */
export function astar(g: NavGrid, sx: number, sz: number, ex: number, ez: number): Vec2[] {
  const s0 = cellOf(g, sx, sz);
  const e0 = cellOf(g, ex, ez);
  const s = nearestFree(g, s0.c, s0.r);
  const e = nearestFree(g, e0.c, e0.r);
  if (!s || !e) return [];
  if (s.c === e.c && s.r === e.r) return [{ x: ex, z: ez }];
  const { cols, rows, cells, cell } = g;
  const n = cols * rows;
  const gCost = new Float32Array(n).fill(Infinity);
  const parent = new Int32Array(n).fill(-1);
  const visited = new Uint8Array(n);
  const start = s.r * cols + s.c;
  const end = e.r * cols + e.c;
  gCost[start] = 0;

  // Binary min-heap of [index, f].
  const heap: [number, number][] = [];
  const push = (entry: [number, number]) => {
    heap.push(entry);
    let i = heap.length - 1;
    while (i > 0) {
      const p = (i - 1) >> 1;
      if (heap[p]![1] <= entry[1]) break;
      heap[i] = heap[p]!;
      i = p;
    }
    heap[i] = entry;
  };
  const pop = (): [number, number] | undefined => {
    const first = heap[0];
    const last = heap.pop();
    if (first === undefined || last === undefined || heap.length === 0) return first;
    let i = 0;
    for (;;) {
      const l = i * 2 + 1;
      if (l >= heap.length) break;
      const rr = l + 1;
      const m = rr < heap.length && heap[rr]![1] < heap[l]![1] ? rr : l;
      if (heap[m]![1] >= last[1]) break;
      heap[i] = heap[m]!;
      i = m;
    }
    heap[i] = last;
    return first;
  };

  push([start, Math.hypot(e.c - s.c, e.r - s.r)]);
  for (let next = pop(); next !== undefined; next = pop()) {
    const cur = next[0];
    if (visited[cur]) continue;
    visited[cur] = 1;
    if (cur === end) {
      const path: Vec2[] = [];
      for (let node = cur; node !== start; node = parent[node]!) {
        path.push({ x: ((node % cols) + 0.5) * cell, z: (Math.floor(node / cols) + 0.5) * cell });
      }
      path.reverse();
      if (path.length > 0) path[path.length - 1] = { x: ex, z: ez };
      else path.push({ x: ex, z: ez });
      return path;
    }
    const cc = cur % cols;
    const cr = Math.floor(cur / cols);
    for (const [dc, dr, cost] of DIRS) {
      const nc = cc + dc;
      const nr = cr + dr;
      if (nc < 0 || nr < 0 || nc >= cols || nr >= rows) continue;
      const ni = nr * cols + nc;
      if (visited[ni] || cells[ni]) continue;
      if (dc !== 0 && dr !== 0 && (cells[(cr + dr) * cols + cc] || cells[cr * cols + nc])) continue;
      const cost2 = gCost[cur]! + cost;
      if (cost2 < gCost[ni]!) {
        gCost[ni] = cost2;
        parent[ni] = cur;
        push([ni, cost2 + Math.hypot(e.c - nc, e.r - nr)]);
      }
    }
  }
  return [];
}

/** Drop waypoints that lie on a straight line with their neighbours, so walkers turn less often. */
export function simplifyPath(path: Vec2[]): Vec2[] {
  if (path.length < 3) return path;
  const out: Vec2[] = [path[0]!];
  for (let i = 1; i < path.length - 1; i++) {
    const a = out[out.length - 1]!;
    const b = path[i]!;
    const c = path[i + 1]!;
    const cross = (b.x - a.x) * (c.z - b.z) - (b.z - a.z) * (c.x - b.x);
    if (Math.abs(cross) > 1e-6) out.push(b);
  }
  out.push(path[path.length - 1]!);
  return out;
}

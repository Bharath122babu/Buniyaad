// Colours the scene shares: each pod's own colour (its room sign, its chairs, its board and the
// glow of its packets), the model tiers' colours (thought bubbles), and the rack lights.
import type { RackLight } from "../state/devices";
import type { Verdict } from "../state/flow";

export const POD_COLORS: Record<string, string> = {
  business: "#d97706",
  code: "#2563eb",
  computer: "#7c3aed",
  browser: "#0d9488",
  research: "#16a34a",
};
const EXTRA = ["#db2777", "#0891b2", "#65a30d", "#c2410c", "#4f46e5"];
/** The run loop (Router, Planner, Verifier, Composer) and anyone without a pod. */
export const LOOP_COLOR = "#475569";
export const DEVICES_COLOR = "#0e7490";

/** A pod's colour; pods the palette does not name get one of the extra colours, the same every time. */
export function podColor(podId: string | null | undefined): string {
  if (!podId) return LOOP_COLOR;
  const c = POD_COLORS[podId];
  if (c) return c;
  let h = 0;
  for (let i = 0; i < podId.length; i++) h = (h * 31 + podId.charCodeAt(i)) >>> 0;
  return EXTRA[h % EXTRA.length]!;
}

export const TIER_COLORS: Record<string, string> = { small: "#94a3b8", cheap: "#4ade80", strong: "#c084fc", vision: "#22d3ee" };
export const tierColor = (tier: string | null) => (tier ? (TIER_COLORS[tier] ?? "#e2e8f0") : "#e2e8f0");

export const RACK_LIGHT: Record<RackLight, string> = { ready: "#22c55e", busy: "#38bdf8", paused: "#f59e0b", off: "#475569" };
export const VERDICT_COLOR: Record<Verdict, string> = { pass: "#16a34a", fail: "#dc2626", partial: "#d97706", unchecked: "#64748b" };

/** Beams: a lease held, a lease waited for, a wait-die abort. */
export const BEAM_COLORS = { held: "#38bdf8", wait: "#f59e0b", die: "#ef4444" } as const;
export const PACKET_COLORS = { out: "#fde047", back: "#34d399", failed: "#f87171" } as const;

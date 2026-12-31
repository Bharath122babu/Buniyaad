// Who may message whom (GET /v1/catalog `comms`, the backend's comms.yaml). The office walks a message only along
// an allowed edge, exactly as the kernel delivers one; anything else is drawn as a refusal. Pure.
import type { CatalogComms } from "../../../lib/api/runtime";

export interface CommsGraph {
  /** `from\u0000to` of every allowed edge (an edge is one way). */
  edges: ReadonlySet<string>;
}

const key = (from: string, to: string) => `${from}\u0000${to}`;

export function commsGraph(comms: CatalogComms | undefined): CommsGraph {
  return { edges: new Set((comms?.edges ?? []).map(([a, b]) => key(a, b))) };
}

export const canMessage = (g: CommsGraph, from: string, to: string) => from !== to && g.edges.has(key(from, to));


import { describe, expect, it } from "vitest";

import { reduceEvent, type BuildRun } from "./useBuildRun";

const start: BuildRun = { buildId: "b", status: "running", nodes: {}, stats: null, error: null };

describe("build event reducer", () => {
  it("follows nodes through to the end", () => {
    let r = reduceEvent(start, { seq: 1, type: "node_started", payload: { node: "D1" } });
    expect(r.nodes.D1).toBe("running");
    r = reduceEvent(r, { seq: 2, type: "node_done", payload: { node: "D1", outcome: "cutoff" } });
    expect(r.nodes.D1).toBe("cutoff");
    r = reduceEvent(r, { seq: 3, type: "node_skipped", payload: { node: "D2", reason: "memo" } });
    expect(r.nodes.D2).toBe("memo");
    r = reduceEvent(r, { seq: 4, type: "node_blocked", payload: { node: "A5", reason: "plan not ready" } });
    expect(r.nodes.A5).toBe("blocked");
    r = reduceEvent(r, { seq: 5, type: "build_done", payload: { rebuilt: 2, reused: 11 } });
    expect(r.status).toBe("done");
    expect(r.stats?.reused).toBe(11);
  });

  it("marks a failed build", () => {
    expect(reduceEvent(start, { seq: 1, type: "build_failed", payload: { error: "X" } }).status).toBe("failed");
  });
});

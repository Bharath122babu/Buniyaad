// Start a build and follow its events (design v3, F3 flow 3 and the Studio animation).
import { useCallback, useRef, useState } from "react";

import { api } from "../api";
import type { BuildEvent, BuildStats, Outcome } from "../api/types";

export type NodeView = "running" | Outcome;

export interface BuildRun {
  buildId: string | null;
  status: "idle" | "starting" | "running" | "done" | "failed";
  nodes: Record<string, NodeView>;
  stats: BuildStats | null;
  error: string | null;
}

const IDLE: BuildRun = { buildId: null, status: "idle", nodes: {}, stats: null, error: null };

export function reduceEvent(run: BuildRun, e: BuildEvent): BuildRun {
  const node = typeof e.payload.node === "string" ? e.payload.node : null;
  switch (e.type) {
    case "node_started":
      return node ? { ...run, status: "running", nodes: { ...run.nodes, [node]: "running" } } : run;
    case "node_done":
    case "node_skipped":
    case "node_waiting":
    case "node_blocked":
    case "node_failed": {
      if (!node) return run;
      const fallback: Record<string, Outcome> = { node_skipped: "clean", node_waiting: "waiting", node_blocked: "blocked", node_failed: "failed", node_done: "ran" };
      const given = e.type === "node_skipped" ? e.payload.reason : e.payload.outcome;
      const outcome = (typeof given === "string" ? given : fallback[e.type]) as Outcome;
      return { ...run, status: "running", nodes: { ...run.nodes, [node]: outcome } };
    }
    case "build_done":
      return { ...run, status: "done", stats: e.payload as unknown as BuildStats };
    case "build_superseded":
      // A newer change started its own build; this one stops and the newer one carries on.
      return { ...run, status: "done" };
    case "build_failed":
      return { ...run, status: "failed", error: String(e.payload.error ?? "build failed") };
    default:
      return run;
  }
}

export function useBuildRun(onFinished?: (run: BuildRun) => void) {
  const [run, setRun] = useState<BuildRun>(IDLE);
  const abort = useRef<AbortController | null>(null);

  const start = useCallback(
    async (businessId: string, mode: "incremental" | "full" = "incremental") => {
      abort.current?.abort();
      const ctl = new AbortController();
      abort.current = ctl;
      let state: BuildRun = { ...IDLE, status: "starting" };
      setRun(state);
      try {
        const started = await api.startBuild(businessId, mode);
        state = { ...state, buildId: started.build_id, status: "running" };
        setRun(state);
        await api.streamBuild(started.build_id, (e) => {
          state = reduceEvent(state, e);
          setRun(state);
        }, ctl.signal);
        if (state.status !== "failed") {
          const build = await api.getBuild(started.build_id);
          state = { ...state, status: build.status === "failed" ? "failed" : "done", stats: build.stats };
          setRun(state);
        }
      } catch (err) {
        if (ctl.signal.aborted) return;
        state = { ...state, status: "failed", error: err instanceof Error ? err.message : String(err) };
        setRun(state);
      }
      onFinished?.(state);
    },
    [onFinished],
  );

  const reset = useCallback(() => {
    abort.current?.abort();
    setRun(IDLE);
  }, []);

  return { run, start, reset };
}

// Server state of the Workbench, in TanStack Query like the rest of the app.
import { useQuery } from "@tanstack/react-query";

import { runtimeApi, type RunSummary } from "../../lib/api/runtime";

export const wbKeys = {
  all: ["workbench"] as const,
  runs: ["workbench", "runs"] as const,
  /** The same key the approval card refreshes after a decision (agents/queries.ts). */
  run: (runId: string) => ["workbench", "run", runId] as const,
  devices: ["workbench", "devices"] as const,
  browser: ["workbench", "browser"] as const,
  catalog: ["workbench", "catalog"] as const,
  leases: ["workbench", "leases"] as const,
};

/** How often device status, page state and leases are read again while the tab is shown. */
export const STATUS_MS = 2000;
/** How often the recent runs list is read again while one of them is still working. */
export const RUNS_MS = 3000;

const anyWorking = (runs: RunSummary[] | undefined) => (runs ?? []).some((r) => r.status === "working" || r.status === "input_required");

export const useRuns = () =>
  useQuery({ queryKey: wbKeys.runs, queryFn: () => runtimeApi.runs(20), refetchInterval: (q) => (anyWorking(q.state.data) ? RUNS_MS : false) });

/** The run's own record. The events poll refreshes it, so it needs no interval of its own. */
export const useRun = (runId: string) => useQuery({ queryKey: wbKeys.run(runId), queryFn: () => runtimeApi.run(runId) });

// TanStack Query stops interval refetches while the tab is hidden (refetchIntervalInBackground is off).
export const useDevices = () => useQuery({ queryKey: wbKeys.devices, queryFn: () => runtimeApi.devices(), refetchInterval: STATUS_MS });

export const useBrowserState = (enabled: boolean) =>
  useQuery({ queryKey: wbKeys.browser, queryFn: () => runtimeApi.browserState(), enabled, refetchInterval: enabled ? STATUS_MS : false });

// The catalogue changes only when the server restarts.
export const useCatalog = () => useQuery({ queryKey: wbKeys.catalog, queryFn: () => runtimeApi.catalog(), staleTime: Infinity });

export const useLeases = (enabled: boolean) => useQuery({ queryKey: wbKeys.leases, queryFn: () => runtimeApi.leases(), enabled, refetchInterval: enabled ? STATUS_MS : false, retry: false });


// Server state lives in TanStack Query, keyed by business and version (design v3, F6).
import { useQuery, useQueryClient } from "@tanstack/react-query";

import type { Lang } from "./types";
import { api } from "./index";

export const keys = {
  config: ["config"] as const,
  graph: ["graph"] as const,
  business: (id: string, version?: number) => ["business", id, version ?? "head"] as const,
  assets: (id: string) => ["business", id, "assets"] as const,
  asset: (id: string, kind: string, lang?: Lang, version?: number) => ["business", id, "asset", kind, lang ?? "own", version ?? "head"] as const,
  turns: (id: string) => ["business", id, "turns"] as const,
  next: (id: string) => ["business", id, "next"] as const,
  ledger: (id: string) => ["business", id, "ledger"] as const,
  tests: (id: string) => ["business", id, "tests"] as const,
  schemes: (id: string) => ["business", id, "schemes"] as const,
  forks: (id: string) => ["business", id, "forks"] as const,
  events: (id: string) => ["business", id, "events"] as const,
  metrics: (id: string) => ["business", id, "metrics"] as const,
  build: (id: string) => ["build", id] as const,
};

export function useConfig() {
  return useQuery({ queryKey: keys.config, queryFn: () => api.config(), staleTime: Infinity });
}

export function useGraph() {
  return useQuery({ queryKey: keys.graph, queryFn: () => api.graph(), staleTime: Infinity });
}

export function useBusiness(id: string | null, version?: number) {
  return useQuery({
    queryKey: keys.business(id ?? "none", version),
    queryFn: () => api.getBusiness(id as string, version),
    enabled: id !== null && id !== "",
    // While a build is running, look again every two seconds.
    refetchInterval: (q) => (q.state.data?.building ? 2000 : false),
  });
}

const on = (id: string | null) => id !== null && id !== "";

export const useAssets = (id: string | null) =>
  useQuery({ queryKey: keys.assets(id ?? ""), queryFn: () => api.assets(id as string), enabled: on(id) });
export const useAsset = (id: string | null, kind: string, lang?: Lang, version?: number) =>
  useQuery({ queryKey: keys.asset(id ?? "", kind, lang, version), queryFn: () => api.asset(id as string, kind, lang, version), enabled: on(id) });
export const useTurns = (id: string | null) =>
  useQuery({ queryKey: keys.turns(id ?? ""), queryFn: () => api.turns(id as string), enabled: on(id) });
export const useNextQuestion = (id: string | null) =>
  useQuery({ queryKey: keys.next(id ?? ""), queryFn: () => api.nextQuestion(id as string), enabled: on(id) });
export const useLedger = (id: string | null) =>
  useQuery({ queryKey: keys.ledger(id ?? ""), queryFn: () => api.ledger(id as string), enabled: on(id) });
export const useTests = (id: string | null) =>
  useQuery({ queryKey: keys.tests(id ?? ""), queryFn: () => api.tests(id as string), enabled: on(id) });
export const useSchemes = (id: string | null) =>
  useQuery({ queryKey: keys.schemes(id ?? ""), queryFn: () => api.schemes(id as string), enabled: on(id) });
export const useForks = (id: string | null) =>
  useQuery({ queryKey: keys.forks(id ?? ""), queryFn: () => api.forks(id as string), enabled: on(id) });
export const useEvents = (id: string | null) =>
  useQuery({ queryKey: keys.events(id ?? ""), queryFn: () => api.events(id as string), enabled: on(id) });
export const useMetrics = (id: string | null) =>
  useQuery({ queryKey: keys.metrics(id ?? ""), queryFn: () => api.metrics(id as string), enabled: on(id) });

/** After any write, everything about the business may have moved, so look again. */
export function useRefreshBusiness() {
  const qc = useQueryClient();
  return (id: string) => qc.invalidateQueries({ queryKey: ["business", id] });
}

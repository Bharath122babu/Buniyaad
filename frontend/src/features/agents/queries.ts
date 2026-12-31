// Server state of the agent screens, in TanStack Query like the rest of the app.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { agentsApi, type ApprovalDecision, type ApprovalStatus } from "../../lib/api/agents";

export const agentKeys = {
  all: ["agents"] as const,
  goals: (businessId: string) => ["agents", "goals", businessId] as const,
  goal: (goalId: string) => ["agents", "goal", goalId] as const,
  /** Prefix of every approvals list: a decision refreshes them all (pending and approved). */
  approvals: ["agents", "approvals"] as const,
  approvalsBy: (status: ApprovalStatus) => ["agents", "approvals", status] as const,
  status: ["agents", "status"] as const,
  profiles: ["agents", "profiles"] as const,
  tools: ["agents", "tools"] as const,
};

export const useGoals = (businessId: string) =>
  useQuery({ queryKey: agentKeys.goals(businessId), queryFn: () => agentsApi.goals(businessId), enabled: businessId !== "" });

/** The goal's own record. The events poll refreshes it, so it needs no interval of its own. */
export const useGoal = (goalId: string) => useQuery({ queryKey: agentKeys.goal(goalId), queryFn: () => agentsApi.goal(goalId) });

export const usePendingApprovals = () => useQuery({ queryKey: agentKeys.approvalsBy("pending"), queryFn: () => agentsApi.approvals("pending") });

/** Approved items, newest first: an approved message carries the link that sends it. */
export const useApprovedApprovals = (enabled = true) =>
  useQuery({ queryKey: agentKeys.approvalsBy("approved"), queryFn: () => agentsApi.approvals("approved"), enabled });

// The set-up changes only when the server restarts, so read it once a session.
export const useAgentStatus = () => useQuery({ queryKey: agentKeys.status, queryFn: () => agentsApi.status(), staleTime: Infinity });
export const useProfiles = () => useQuery({ queryKey: agentKeys.profiles, queryFn: () => agentsApi.profiles(), staleTime: Infinity });
export const useTools = () => useQuery({ queryKey: agentKeys.tools, queryFn: () => agentsApi.tools(), staleTime: Infinity });

/** Approve, reject, mark done or answer one approval; then the lists and its goal look again. */
export function useDecideApproval() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { approvalId: string; goalId: string | null; runId?: string | null; decision: ApprovalDecision; answer?: string }) =>
      agentsApi.decide(v.approvalId, v.decision, v.answer),
    onSuccess: (_r, v) => {
      void qc.invalidateQueries({ queryKey: agentKeys.approvals });
      if (v.goalId) void qc.invalidateQueries({ queryKey: agentKeys.goal(v.goalId) });
      // A v5 run's item: its run page reads the run again (the Workbench's key, see workbench/queries.ts).
      if (v.runId) void qc.invalidateQueries({ queryKey: ["workbench", "run", v.runId] });
    },
  });
}

// Typed client for the v4 agent system at /v1/agents (docs/BUILD_CONTRACT.md, "API").
// Written by hand from the contract while the backend is built; same session auth as the rest of /v1.
import { useSession } from "../session";
import { createTransport, type ClientOptions } from "./client";

export type Tier = "small" | "cheap" | "strong";
export type ToolTier = "T0" | "T1" | "T2";

export interface AgentStatus {
  /** A tier's model is null when no FF_AGENT_MODEL_* is set: the provider's server picks its default. */
  provider: { kind: string; models: Record<Tier, string | null>; tool_mode: "native" | "structured"; allowed_hosts: string[] };
  features: { web_search: boolean; workspace: boolean };
  budget: { daily_limit: number; used_today: number };
  mcp: { http_path: string; stdio_command: string };
}

export interface AgentProfile {
  name: string;
  purpose: string;
  tier: Tier;
  tools: string[];
  max_tool_calls: number;
  token_budget: number;
  enabled: boolean;
}

export interface AgentTool {
  name: string;
  group: string;
  tier: ToolTier;
  description: string;
  agents: string[];
  input_schema: Record<string, unknown>;
  enabled: boolean;
}

// "cancelling": the founder pressed Cancel and the server is stopping the step that runs now.
export type GoalStatus = "queued" | "planning" | "running" | "waiting" | "cancelling" | "done" | "failed" | "cancelled";
export type StepStatus = "pending" | "running" | "verifying" | "waiting" | "done" | "failed" | "skipped";

export const FINISHED_GOAL: readonly GoalStatus[] = ["done", "failed", "cancelled"];
export const isFinished = (s: GoalStatus) => FINISHED_GOAL.includes(s);

export interface GoalCreated {
  goal_id: string;
  status: GoalStatus;
}

export interface GoalSummary {
  goal_id: string;
  text: string;
  status: GoalStatus;
  created_at: string;
  answer_preview: string | null;
}

export interface VerificationCheck {
  name: string;
  passed: boolean;
  detail: string;
}

export interface PlanStep {
  step_id: string;
  agent: string;
  instruction: string;
  depends_on: string[];
  success: string[];
  status: StepStatus;
  attempts: number;
  result: unknown;
  verification: { passed: boolean; checks: VerificationCheck[] } | null;
}

export interface Goal {
  goal_id: string;
  business_id: string;
  text: string;
  status: GoalStatus;
  /** She pressed Cancel; the server stops at the next safe point. */
  cancel_requested?: boolean;
  route: unknown;
  plan: { steps: PlanStep[] } | null;
  answer: { text: string } | null;
  approvals: string[];
  usage: { tokens_in: number; tokens_out: number; tool_calls: number; model_calls: number };
  error: string | null;
  created_at: string;
  finished_at: string | null;
}

export const EVENT_KINDS = [
  "goal_started",
  "routed",
  "plan_submitted",
  "plan_checked",
  "step_started",
  "model_called",
  "tool_started",
  "tool_finished",
  "tool_refused",
  "verification",
  "repair",
  "approval_requested",
  "approval_decided",
  "step_finished",
  "answer",
  "goal_finished",
  "budget_stop",
] as const;
export type EventKind = (typeof EVENT_KINDS)[number];

export interface GoalEvent {
  seq: number;
  at: string;
  kind: EventKind;
  step_id: string | null;
  agent: string | null;
  data: Record<string, unknown>;
}

// The backend registry's approval kinds (backend/ff/agentsys/tools/registry.py, ApprovalKind), and
// the v5 tool calls' kinds (docs/V5_API.md): desktop, browser, terminal and file changes.
export const APPROVAL_KINDS = [
  "send_message",
  "apply_patch",
  "run_command",
  "handoff",
  "question",
  "confirm_entry",
  "web_request",
  "desktop_action",
  "browser_action",
  "terminal_command",
  "file_change",
  // v1.01 (docs/V1_01_API.md notes): raise a budget, try a fresh copy again, replay a change after a lost
  // device, roll back a deploy. Yes or no; no answer is typed.
  "recovery",
] as const;
export type ApprovalKind = (typeof APPROVAL_KINDS)[number];
export type ApprovalDecision = "approve" | "reject" | "done";
export type ApprovalStatus = "pending" | "approved" | "rejected" | "done" | "cancelled";

/** What the server did once the founder decided: the tool's own result, or why it could not run. */
export interface ApprovalResult {
  ok: boolean;
  /** For an approved message: `{draft_id, status, channel, link, note}`; `link` is a wa.me or mailto link. */
  result?: Record<string, unknown> | null;
  error?: string;
}

export interface Approval {
  approval_id: string;
  /** Null for an approval made through the MCP server or a v5 run rather than a goal. */
  goal_id: string | null;
  /** The v5 run that asked (docs/V5_API.md); absent or null for a v4 goal's item. */
  run_id?: string | null;
  step_id: string | null;
  kind: ApprovalKind;
  title: string;
  /** The exact item, shown to the founder as the server sends it: the backend sends readable text. */
  detail: string | Record<string, unknown>;
  /** Structured parts of the item (for a message: who it goes to). */
  payload?: Record<string, unknown>;
  status: ApprovalStatus;
  answer?: string | null;
  /** Null until decided. */
  result?: ApprovalResult | null;
  created_at: string;
  decided_at?: string | null;
}

/**
 * The link an approved message opens to be sent from the founder's own app, or null. Only a
 * WhatsApp (https://wa.me/) or mailto: link is ever offered; anything else is not shown.
 */
export function sendLink(a: Pick<Approval, "result">): string | null {
  const link = a.result?.ok ? a.result.result?.link : undefined;
  return typeof link === "string" && (link.startsWith("https://wa.me/") || link.startsWith("mailto:")) ? link : null;
}

const enc = encodeURIComponent;
const A = "/v1/agents";

export function createAgentsClient(options: ClientOptions) {
  const { json } = createTransport(options);
  return {
    status: () => json<AgentStatus>("GET", `${A}/status`),
    profiles: () => json<AgentProfile[]>("GET", `${A}/profiles`),
    tools: () => json<AgentTool[]>("GET", `${A}/tools`),
    createGoal: (business_id: string, text: string) => json<GoalCreated>("POST", `${A}/goals`, { business_id, text }),
    goals: (businessId: string) => json<GoalSummary[]>("GET", `${A}/goals?business_id=${enc(businessId)}`),
    goal: (goalId: string) => json<Goal>("GET", `${A}/goals/${enc(goalId)}`),
    /** Poll fallback of the event stream: every event with seq greater than `after`. */
    events: (goalId: string, after: number, signal?: AbortSignal) =>
      json<GoalEvent[]>("GET", `${A}/goals/${enc(goalId)}/events.json?after=${after}`, undefined, undefined, signal),
    cancel: (goalId: string) => json<{ status: GoalStatus }>("POST", `${A}/goals/${enc(goalId)}/cancel`),
    approvals: (status: ApprovalStatus = "pending") => json<Approval[]>("GET", `${A}/approvals?status=${enc(status)}`),
    decide: (approvalId: string, decision: ApprovalDecision, answer?: string) =>
      json<{ status: string }>("POST", `${A}/approvals/${enc(approvalId)}/decision`, answer === undefined ? { decision } : { decision, answer }),
  };
}

export type AgentsApi = ReturnType<typeof createAgentsClient>;

/** Imported only by the lazy agent screens, so it stays out of the founder app's first load. */
export const agentsApi = createAgentsClient({ getToken: () => useSession.getState().token });

// Typed client for the v5 runtime, devices and catalogue (docs/V5_API.md). Written by hand from the
// contract while the backend is built; same session auth (Bearer) as the rest of /v1.
import { useSession } from "../session";
import { createTransport, type ClientOptions } from "./client";

export const PODS = ["business", "code", "computer", "browser", "research"] as const;
/** v1.01 teams, which a run may also be sent to directly (the server maps the v5 pods onto them). */
export const TEAMS = ["engineering", "marketing", "finance", "operations", "front"] as const;
export type Pod = (typeof PODS)[number] | (typeof TEAMS)[number];

export const RUN_STATUSES = ["working", "input_required", "completed", "failed", "canceled"] as const;
export type RunStatus = (typeof RUN_STATUSES)[number];
/** A run in one of these states will not change again. */
export const FINISHED_RUN: readonly RunStatus[] = ["completed", "failed", "canceled"];
export const isRunFinished = (s: RunStatus | undefined) => s !== undefined && FINISHED_RUN.includes(s);

export const TASK_STATES = ["submitted", "working", "input_required", "completed", "failed", "canceled", "rejected"] as const;
export type TaskState = (typeof TASK_STATES)[number];
export type ModelTier = "small" | "cheap" | "strong" | "vision";
export type ToolTier = "T0" | "T1" | "T2";
export type RouteLevel = "L0" | "L1" | "L2" | "L3" | "L4";

export interface RunCreated {
  run_id: string;
  root_task_id: string;
  status: RunStatus;
}

export interface RunSummary {
  run_id: string;
  text: string;
  status: RunStatus;
  /** The team id the run was routed to (v1.01; v5 named a pod). */
  pod: string | null;
  created_at: string;
  finished_at: string | null;
  answer_preview: string | null;
}

export interface RouteDecision {
  level: RouteLevel;
  decision: string;
  detail: Record<string, unknown>;
}

export interface Spend {
  tokens: number;
  tool_calls: number;
}

export interface RunTask {
  task_id: string;
  parent_id: string | null;
  agent: string;
  /** The agent's team id (v1.01). */
  pod: string | null;
  state: TaskState;
  brief: string;
  result: unknown;
  budget: Spend;
  spent: Spend;
  model_tier: ModelTier | string;
}

export interface Run {
  run_id: string;
  text: string;
  status: RunStatus;
  /** The team id the run was routed to (v1.01; v5 named a pod). */
  pod: string | null;
  created_at: string;
  finished_at: string | null;
  route: RouteDecision[];
  tasks: RunTask[];
  /** The contract shows null; a finished run's answer is read as text, or `{text}` like a v4 goal. */
  answer: string | { text: string } | null;
  error: string | null;
  approvals: string[];
}

export interface RunEvent {
  seq: number;
  at: string;
  kind: string;
  task_id: string | null;
  agent: string | null;
  cause_seq: number | null;
  data: Record<string, unknown> | null;
}

export const DESKTOP_MODES = ["dry_run", "sandbox", "drive"] as const;
export type DesktopMode = (typeof DESKTOP_MODES)[number];

export interface TerminalSession {
  id: string;
  name: string;
  alive: boolean;
  cwd: string;
}

export interface Devices {
  /** May this founder see the screen, resume the agent and change the mode (FF_AGENT_OPERATORS)? */
  operator: boolean;
  desktop: {
    available: boolean;
    mode: DesktopMode;
    paused: boolean;
    screen: { width: number; height: number } | null;
    drive_allowed: boolean;
    reason: string | null;
  };
  browser: { available: boolean; reason: string | null; profile: string | null; url: string | null };
  terminal: { available: boolean; sessions: TerminalSession[]; reason?: string | null };
  editor: { available: boolean; command: string | null; reason: string | null };
  workspace: { enabled: boolean; root_name: string | null };
}

export interface DesktopControl {
  paused: boolean;
  mode: DesktopMode;
}

export interface BrowserTab {
  id: string;
  title: string;
  url: string;
  current: boolean;
}

export interface BrowserState {
  url: string | null;
  title: string | null;
  tabs: BrowserTab[];
  state_text: string;
}

export interface TerminalOutput {
  text: string;
  next: number;
}

export interface CatalogPod {
  id: string;
  name: string;
  lead: string;
  agents: string[];
}

export interface CatalogAgent {
  name: string;
  /** v5/v6 name of the team (one release; equals `team`). */
  pod: string | null;
  /** v1.01 (docs/V1_01_API.md): its team, room and, in the engineering hall, its bay. */
  team: string;
  room: string;
  bay: string | null;
  role: "lead" | "worker" | "assistant" | "orchestrator" | string;
  description: string;
  tier: ModelTier | string;
  tools: string[];
  /** Tools granted per task only (the QA Tester's computer tools). */
  task_tools?: string[];
  max_steps: number;
  token_budget: number;
  /** How many copies of it may work at once (temporary copies above the first). */
  max_copies: number;
  can_spawn?: boolean;
  prompt: string;
}

export interface CatalogBay {
  id: string;
  name: string;
}

/** A room of the office, in factory order (front to back). */
export interface CatalogRoom {
  id: string;
  name: string;
  order: number;
  bays: CatalogBay[];
}

export interface CatalogTeam {
  id: string;
  name: string;
  lead: string;
  room: string;
  description?: string;
}

/** Who may message whom (ff/runtime/comms.yaml): the kernel refuses every other edge. */
export interface CatalogComms {
  edges: [string, string][];
  founder_can_reach_all: boolean;
  inbox_from_all: boolean;
  phone_senders: string[];
}

/** MCP-style tool annotations (backend ff/tools/spec.py, Hints). */
export type ToolHints = Partial<Record<"read_only" | "destructive" | "idempotent" | "open_world", boolean>> & Record<string, unknown>;

export interface CatalogTool {
  name: string;
  group: string;
  tier: ToolTier;
  description: string;
  hints: ToolHints;
  input_schema: Record<string, unknown>;
  available: boolean;
}

export interface Catalog {
  rooms: CatalogRoom[];
  teams: CatalogTeam[];
  /** Derived from the teams for v5/v6 clients. */
  pods: CatalogPod[];
  agents: CatalogAgent[];
  comms: CatalogComms;
  tools: CatalogTool[];
}

// ---- v1.01: the office's live state, controls, commands, reports, voice and phone (docs/V1_01_API.md)

export const LIVE_STATUSES = ["idle", "setting_up", "working", "waiting", "paused", "handoff", "delivering", "offline"] as const;
export type LiveStatus = (typeof LIVE_STATUSES)[number];
export type Drift = "ok" | "warn" | "off";

export interface GoalBoard {
  text: string;
  done_criteria: string[];
  step: string | null;
  drift: Drift;
  checked_at: string | null;
}

/** One copy of an agent (GET /v1/agents/live): copy 0 is the fixed one, `temp` a spawned copy. */
export interface LiveAgent {
  agent: string;
  copy: number;
  status: LiveStatus;
  run_id: string | null;
  task_id: string | null;
  goal: GoalBoard | null;
  last_line: string;
  temp: boolean;
  pinned: boolean;
  queued: number;
}

export type Unavailable = "busy" | "paused" | "offline" | "unknown_agent";

export interface Availability {
  available: boolean;
  status: string;
  reason: Unavailable | null;
}

export interface ChatReply {
  reply: string;
  voice: boolean;
  noted: boolean;
}

export const COMMAND_KINDS = ["go", "call", "ask", "assign", "pin", "unpin", "pause", "resume", "stop", "status", "goals", "inbox", "team", "route", "cost", "help", "run"] as const;
export type CommandKind = (typeof COMMAND_KINDS)[number];

export interface CommandResult {
  ok: boolean;
  kind: CommandKind | string;
  result: Record<string, unknown>;
  message: string;
}

export const REPORT_FORMATS = ["md", "pdf", "docx", "xlsx", "csv", "pptx"] as const;
export type ReportFormat = (typeof REPORT_FORMATS)[number];

export interface Report {
  id: string;
  run_id: string;
  agent: string;
  title: string;
  format: ReportFormat | string;
  created_at: string;
  read: boolean;
}

export interface VoiceInfo {
  stt: "browser" | "whisper";
  whisper_available: boolean;
  languages: string[];
}

export interface NotifyInfo {
  channel: "telegram" | "webhook" | "none";
  configured: boolean;
  quiet_hours: string;
}

export interface Lease {
  resource: string;
  holder_task: string;
  agent: string;
  fence: number;
  expires_at: string;
}

const enc = encodeURIComponent;

export function createRuntimeClient(options: ClientOptions) {
  const { json, send, parse } = createTransport(options);

  /** A binary answer, with the session header; a non-2xx answer throws ApiError like every call. */
  async function blob(path: string, signal?: AbortSignal): Promise<Blob> {
    const res = await send("GET", path, { headers: { Accept: "image/png" }, signal });
    if (!res.ok) await parse(res);
    return res.blob();
  }

  /** A file answer with the session header (a report). */
  async function file(path: string): Promise<Blob> {
    const res = await send("GET", path);
    if (!res.ok) await parse(res);
    return res.blob();
  }
  const agent = (name: string) => `/v1/agents/${enc(name)}`;

  return {
    // runs
    /** `pod` left out lets the router choose (L0 slash commands, then L1 to L4). */
    createRun: (text: string, opts: { pod?: Pod; businessId?: string } = {}) => {
      const body: { text: string; pod?: Pod; business_id?: string } = { text };
      if (opts.businessId) body.business_id = opts.businessId;
      if (opts.pod) body.pod = opts.pod;
      return json<RunCreated>("POST", "/v1/runs", body);
    },
    businessRuns: (id: string) => json<RunSummary[]>("GET", `/v1/runs?limit=10&business_id=${enc(id)}`),
    runs: (limit = 20) => json<RunSummary[]>("GET", `/v1/runs?limit=${limit}`),
    run: (runId: string) => json<Run>("GET", `/v1/runs/${enc(runId)}`),
    /** Every event with seq greater than `after`, oldest first. */
    runEvents: (runId: string, after: number, signal?: AbortSignal, limit = 500) =>
      json<RunEvent[]>("GET", `/v1/runs/${enc(runId)}/events?after=${after}&limit=${limit}`, undefined, undefined, signal),
    cancelRun: (runId: string) => json<{ status: RunStatus }>("POST", `/v1/runs/${enc(runId)}/cancel`),
    // devices
    devices: () => json<Devices>("GET", "/v1/devices"),
    /** The desktop agent's latest observation as PNG; 404 (ApiError) while there is none yet. */
    screenshot: (signal?: AbortSignal) => blob("/v1/devices/desktop/screenshot", signal),
    pauseDesktop: () => json<DesktopControl>("POST", "/v1/devices/desktop/pause"),
    resumeDesktop: () => json<DesktopControl>("POST", "/v1/devices/desktop/resume"),
    stopDesktop: () => json<DesktopControl>("POST", "/v1/devices/desktop/stop"),
    setDesktopMode: (mode: DesktopMode) => json<{ mode: DesktopMode }>("POST", "/v1/devices/desktop/mode", { mode }),
    /** 409 (ApiError) when there is no browser. */
    browserState: () => json<BrowserState>("GET", "/v1/devices/browser/state"),
    terminalOutput: (sessionId: string, after: number, signal?: AbortSignal) =>
      json<TerminalOutput>("GET", `/v1/devices/terminal/${enc(sessionId)}/output?after=${after}`, undefined, undefined, signal),
    // catalogue
    catalog: () => json<Catalog>("GET", "/v1/catalog"),
    leases: () => json<Lease[]>("GET", "/v1/leases"),
    // v1.01: the office
    liveAgents: (signal?: AbortSignal) => json<LiveAgent[]>("GET", "/v1/agents/live", undefined, undefined, signal),
    pauseAgent: (name: string) => json<{ status: string }>("POST", `${agent(name)}/pause`),
    resumeAgent: (name: string) => json<{ status: string }>("POST", `${agent(name)}/resume`),
    /** The "something is wrong" key (H): the agent stops before its next step and asks her what to change. */
    flagAgent: (name: string, note?: string) => json<{ status: string; flag_id: string }>("POST", `${agent(name)}/flag`, note ? { note } : {}),
    /** Rate-limited per founder: 429 (ApiError) when she talks too fast. */
    chatAgent: (name: string, text: string) => json<ChatReply>("POST", `${agent(name)}/chat`, { text }),
    availability: (name: string) => json<Availability>("GET", `${agent(name)}/availability`),
    /** `businessId` rides along to any run the command starts, as with createRun. */
    command: (text: string, businessId?: string) =>
      json<CommandResult>("POST", "/v1/commands", businessId ? { text, business_id: businessId } : { text }),
    correspondence: () => json<{id:string,from:string,to:string,kind:string,summary:string,created_at:string,run_id:string}[]>("GET","/v1/correspondence"),
    snapshot: (id:string) => json<{name:string,files:Record<string,string>}>("GET","/v1/projects/snapshots/"+encodeURIComponent(id)),
    archive: (name:string,files:Record<string,string>) => json<{id:string}>("POST","/v1/projects/archive",{name,files}),
    reports: () => json<Report[]>("GET", "/v1/reports"),
    reportFile: (id: string) => file(`/v1/reports/${enc(id)}`),
    markReportRead: (id: string) => json<{ id: string; read: boolean }>("POST", `/v1/reports/${enc(id)}/read`),
    voice: () => json<VoiceInfo>("GET", "/v1/voice"),
    /** 409 (ApiError) when no local Whisper is installed. */
    transcribe: async (audio: Blob, lang?: string) => {
      const fd = new FormData();
      fd.append("audio", audio, "speech.webm");
      if (lang) fd.append("lang", lang);
      const res = await send("POST", "/v1/voice/transcribe", { body: fd });
      return parse<{ text: string }>(res);
    },
    notify: () => json<NotifyInfo>("GET", "/v1/notify"),
    /** Operators only: one test message to the destination set in the server's .env (never shown). */
    notifyTest: () => json<{ sent: boolean }>("POST", "/v1/notify/test"),
  };
}

export type RuntimeApi = ReturnType<typeof createRuntimeClient>;

/** Imported only by the lazy Workbench, so it stays out of the founder app's first load. */
export const runtimeApi = createRuntimeClient({ getToken: () => useSession.getState().token });

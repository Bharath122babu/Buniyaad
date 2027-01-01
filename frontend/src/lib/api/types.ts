// Response shapes of API v1, mirroring backend/ff/api/app.py. Money is integer paise in every field.

export type Lang = "hi" | "en";

export interface Issue {
  path: string;
  code: string;
  severity: "error" | "warning";
  message: string;
}

export interface Problem {
  code: string;
  status: number;
  detail: string;
  issues?: Issue[];
}

export interface Sourced<T> {
  value: T;
  source: "founder_said" | "fact" | "guess" | "computed" | "observed" | "default";
  ref?: string;
  at?: string;
}

export interface CostLine {
  item: string;
  amount: Sourced<number>;
  per: "unit" | "month" | "once";
}

export interface Product {
  id: string;
  name: Partial<Record<Lang, string>>;
  unit: string;
  inputs: CostLine[];
  price?: Sourced<number>;
  prep_minutes?: Sourced<number>;
}

export interface StateDoc {
  schema_version: "3.0";
  business_id: string;
  version: number;
  founder: {
    alias?: string;
    language: Lang;
    mode: "voice" | "text";
    location?: { district: string; state: string; area_type: "urban" | "semi_urban" | "rural" };
    hours_per_day?: Sourced<number>;
    skills: string[];
  };
  idea?: { category: string; description: string; mode: "home" | "stall" | "shop" | "online" };
  money: { savings?: Sourced<number>; max_loss?: Sourced<number>; loan_need?: "none" | "small" | "scheme" };
  products: Product[];
  channels: { kind: string; setup_cost: Sourced<number> }[];
  plan: {
    daily_units: Record<string, Sourced<number>>;
    open_days_per_month?: Sourced<number>;
    fixed_costs: CostLine[];
    one_time_costs: CostLine[];
  };
  derived: Record<string, unknown>;
}

export interface CheckResult {
  rule: string;
  severity: "repair" | "block" | "warn";
  passed: boolean;
  message: string;
}

export interface TextAsset {
  kind: string;
  lang: Lang;
  status: "ready" | "needs_review" | "blocked";
  title?: string;
  headline?: string;
  text?: string;
  whatsapp_text?: string;
  speech_text?: string;
  audio_blob?: string;
  placeholders?: Record<string, number>;
  checks: CheckResult[];
  attempts?: number;
  version?: number;
  ondc?: unknown;
  translation?: { lang: Lang; text: string; machine: boolean; note: string | null };
}

export interface Derived {
  unit_economics?: Record<string, { price: number; unit_cost: number; margin: number; margin_bp: number | null }>;
  capacity?: { minutes_available: number; minutes_needed: number; fits: boolean; used_bp: number | null };
  startup_budget?: { total: number; gap: number };
  monthly_pnl?: {
    open_days: number;
    units_per_day: number;
    revenue: number;
    variable_costs: number;
    fixed_costs: number;
    contribution_per_day: number;
    profit: number;
  };
  breakeven?: { units_per_day: number | null; planned_units_per_day?: number; covered?: boolean; reason?: string };
  runway?: { cash_after_start: number; months: number | null; self_sustaining: boolean };
  price_check?: { products: Record<string, { position: string; low?: number; high?: number; fact_id: string | null }>; demo_data: boolean };
  voice_summary?: TextAsset;
  plan_30_day?: TextAsset;
  [key: string]: unknown;
}

export type Outcome = "ran" | "cutoff" | "clean" | "memo" | "waiting" | "blocked" | "failed";

export interface BuildStats {
  nodes: number;
  rebuilt: number;
  reused: number;
  outcomes: Record<Outcome, number>;
  ms: number;
  tokens_in: number;
  tokens_out: number;
  tokens_full_rerun_estimate?: number;
  facts_reused?: number;
  superseded?: boolean;
}

export interface BuildSummary {
  build_id: string;
  version: number;
  derived: Derived;
  stats: BuildStats;
  status?: string;
}

export interface BuildNode {
  node: string;
  outcome: Outcome;
  inputs_hash: string;
  output_hash: string | null;
  ms: number;
  tokens_in: number;
  tokens_out: number;
  detail: Record<string, unknown> | null;
  name?: string;
  kind?: string;
  reads?: string[];
  deps?: string[];
}

export interface Build extends BuildSummary {
  business_id: string;
  mode: "incremental" | "full";
  status: string;
  nodes: BuildNode[];
}

export interface Business {
  business_id: string;
  version: number;
  state: StateDoc;
  missing_fields: string[];
  build: BuildSummary | null;
  latest_build: BuildSummary | null;
  building: string | null;
}

export interface CreatedBusiness {
  business_id: string;
  version: number;
  state: StateDoc;
  missing_fields: string[];
}

export interface SessionOut {
  founder_id: string;
  token: string;
}

export interface PatchOp {
  [key: string]: unknown;
  op: string;
  path: string;
  value?: unknown;
}

export interface PatchView {
  patch_id: string;
  business_id: string;
  base_version: number;
  ops: PatchOp[];
  source: string;
  status: "proposed" | "approved" | "rejected" | "reverted" | "expired" | "superseded";
  applied_version: number | null;
  warnings: Issue[];
}

export interface RebuildPlan {
  changed_paths: string[];
  dirty: { node: string; because: string[] }[];
  downstream_up_to: string[];
  reused: string[];
  rebuild_up_to: number;
  from_version: number | null;
  to_version: number;
  names: Record<string, string>;
  assets_up_to: string[];
  assets_reused: string[];
}

export interface DecisionResult {
  patch: PatchView;
  new_version: number | null;
  rebuild_plan?: RebuildPlan;
}

export interface Spoken {
  text: string;
  audio_url: string;
}

export interface TurnResult {
  turn_id: string | null;
  transcript: string | null;
  intent: string | null;
  understood: boolean;
  focus_path?: string | null;
  command?: "hisaab" | "badlo" | "suno" | "wapas" | null;
  reply: Spoken | null;
  proposed_patch?: { patch_id: string; ops: PatchOp[]; warnings: Issue[]; readback: Spoken };
  ledger_draft?: LedgerEntry;
  missing_fields: string[];
  progress: number;
}

export interface NextQuestion {
  path: string | null;
  text: string;
  example?: string | null;
  audio_url: string;
  missing_fields: string[];
  progress: number;
  done: boolean;
  version: number;
  skippable?: boolean;
}

export interface Turn {
  turn_id: string;
  role: "founder" | "assistant";
  text: string;
  lang: Lang;
  patch_id: string | null;
  audio_url: string | null;
  at: string;
}

export interface AssetSummary {
  kind: "price_board" | "catalog" | "plan_30_day" | "loan_report" | "voice_summary";
  node: string;
  status: "ready" | "needs_review" | "blocked" | "not_built";
  version: number | null;
  lang: Lang | null;
  title: string | null;
  formats: string[];
  checks_failed: string[];
}

export interface AssetDiff {
  kind: string;
  from_version: number;
  to_version: number;
  changed: { placeholder: string; label: string; before: string; after: string }[];
  text_changed: boolean;
  summary: string;
  summary_audio_url: string;
}

export interface Provenance {
  path: string;
  kind: "input" | "computed";
  value: unknown;
  source?: string;
  ref?: string | null;
  said?: { text: string; at: string };
  node?: string;
  node_name?: string;
  inputs?: { path: string; kind: string; value?: unknown; source?: string | null; node?: string | null }[];
}

export interface LedgerEntry {
  entry_id: string;
  date: string;
  units: Record<string, number>;
  sales_paise: number | null;
  expenses_paise: number | null;
  via: string;
  status: "draft" | "confirmed" | "discarded";
  confidence: Record<string, number>;
  raw_text: string | null;
  readback?: Spoken;
  low_confidence?: string[];
}

export interface TestResult {
  assumption_id: string;
  label: string;
  metric: string;
  product_id: string | null;
  planned: number;
  observed: number | null;
  status: "green" | "red" | "insufficient_data";
  days_of_data: number;
  min_days: number;
  window_days: number;
  snoozed_until: string | null;
  proposal_id: string | null;
  series: { date: string; value: number }[];
}

export interface TestsView {
  tests: TestResult[];
  proposals: { patch_id: string; assumption_id: string; ops: PatchOp[]; warnings: Issue[] }[];
  scale: { unlocked: boolean; needs_green_days: number; green_days: number; profit_positive: boolean; runway_ok: boolean };
}

export interface ConfirmResult extends TestsView {
  entry: LedgerEntry;
}

export interface ForkCreated {
  fork_id: string;
  parent_id: string;
  template: string;
  label: Record<Lang, string>;
}

export interface CompareSide {
  version: number;
  startup_total: number | null;
  monthly_profit: number | null;
  breakeven_units: number | null;
  runway_months: number | null;
  self_sustaining: boolean | null;
}

export interface Comparison {
  current: CompareSide;
  what_if: CompareSide;
  deltas: Record<string, number | null>;
  label: Record<Lang, string>;
}

export interface SchemeMatch {
  id: string;
  name: Record<Lang, string>;
  level: "likely" | "check";
  benefit: Record<Lang, string>;
  documents: Record<Lang, string[]>;
  why: unknown[];
  source_name: string;
  source_url: string | null;
  verified: boolean;
}

export interface AppConfig {
  plan_assistant?: boolean;
  plan_plugins?: ("claude" | "codex")[];
  offline_ai: boolean;
  speech: string;
  env: string;
  facts_version: string;
  schemes_version: string;
  demo_facts: boolean;
}

export interface MetricRow {
  build_id: string;
  version: number;
  mode: string;
  rebuilt: number;
  reused: number;
  tokens: number;
  tokens_full_rerun_estimate: number;
  tokens_saved_pct: number;
  ms: number;
  facts_reused: number;
  failed: number;
  blocked: number;
}

export interface GraphShape {
  levels: string[][];
  nodes: { id: string; name: string; kind: string; is_asset: boolean; reads: string[]; deps: string[] }[];
}

export interface BuildEvent {
  seq: number;
  type: string;
  payload: Record<string, unknown>;
}

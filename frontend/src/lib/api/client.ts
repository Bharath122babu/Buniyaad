// Typed client for the backend API v1 (design v3, B12). Request bodies come from the generated
// OpenAPI schema where FastAPI describes them; response shapes are declared in ./types.
import type { components } from "./schema";
import type * as T from "./types";

type Schemas = components["schemas"];

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly problem: T.Problem,
  ) {
    super(problem.detail || problem.code);
  }

  get code(): string {
    return this.problem.code;
  }
}

export class NetworkError extends Error {}

export interface ClientOptions {
  baseUrl?: string;
  getToken: () => string | null;
  fetchImpl?: typeof fetch;
}

/** A fresh key per logical write; the server replays the first response on retry. */
export function newIdempotencyKey(): string {
  return crypto.randomUUID();
}

/** Auth headers, fetch, and problem+json parsing shared by every typed client (v1 and /v1/agents). */
export function createTransport({ baseUrl = "", getToken, fetchImpl = (...a) => fetch(...a) }: ClientOptions) {
  function headers(extra: Record<string, string> = {}): Record<string, string> {
    const h: Record<string, string> = { Accept: "application/json", ...extra };
    const token = getToken();
    if (token) h.Authorization = `Bearer ${token}`;
    return h;
  }

  async function send(method: string, path: string, init: { body?: BodyInit; headers?: Record<string, string>; signal?: AbortSignal } = {}) {
    try {
      return await fetchImpl(baseUrl + path, { method, headers: headers(init.headers), body: init.body, signal: init.signal });
    } catch (err) {
      if (init.signal?.aborted) throw err;
      throw new NetworkError(err instanceof Error ? err.message : "network error");
    }
  }

  async function parse<R>(res: Response): Promise<R> {
    if (res.status === 204) return undefined as R;
    const text = await res.text();
    const data: unknown = text ? safeJson(text) : undefined;
    if (!res.ok) {
      const problem = isProblem(data) ? data : { code: "http." + res.status, status: res.status, detail: res.statusText };
      throw new ApiError(res.status, problem);
    }
    return data as R;
  }

  async function json<R>(method: string, path: string, body?: unknown, idempotencyKey?: string, signal?: AbortSignal): Promise<R> {
    const h: Record<string, string> = {};
    if (body !== undefined) h["Content-Type"] = "application/json";
    if (idempotencyKey) h["Idempotency-Key"] = idempotencyKey;
    return parse<R>(await send(method, path, { body: body === undefined ? undefined : JSON.stringify(body), headers: h, signal }));
  }

  return { baseUrl, fetchImpl, headers, send, parse, json };
}

export type Transport = ReturnType<typeof createTransport>;

export function createClient(options: ClientOptions) {
  const { baseUrl, fetchImpl, headers, send, parse, json } = createTransport(options);

  async function form<R>(path: string, fields: Record<string, string | Blob | undefined | null>): Promise<R> {
    const fd = new FormData();
    for (const [k, v] of Object.entries(fields)) {
      if (v === undefined || v === null) continue;
      if (v instanceof Blob) fd.append(k, v, k === "photo" ? "photo.jpg" : "clip.webm");
      else fd.append(k, v);
    }
    return parse<R>(await send("POST", path, { body: fd }));
  }

  async function blob(path: string): Promise<Blob> {
    const res = await send("GET", path);
    if (!res.ok) await parse(res);
    return res.blob();
  }

  async function text(path: string): Promise<string> {
    const res = await send("GET", path);
    if (!res.ok) await parse(res);
    return res.text();
  }

  const b = (id: string) => `/v1/businesses/${enc(id)}`;

  return {
    // meta
    config: () => json<T.AppConfig>("GET", "/v1/config"),
    graph: () => json<T.GraphShape>("GET", "/v1/graph"),
    // sessions
    createSession: (body: Schemas["SessionIn"]) => json<T.SessionOut>("POST", "/v1/sessions", body),
    setPin: (pin: string) => json<void>("POST", "/v1/sessions/pin", { pin }),
    deleteMe: () => json<void>("DELETE", "/v1/founders/me"),
    // businesses
    createBusiness: (body: Schemas["BusinessIn"]) => json<T.CreatedBusiness>("POST", "/v1/businesses", body),
    getBusiness: (id: string, version?: number) =>
      json<T.Business>("GET", `${b(id)}${version === undefined ? "" : `?version=${version}`}`),
    events: (id: string) => json<{ events: { seq: number; type: string; payload: Record<string, unknown>; at: string }[]; chain_ok: boolean; patches: (T.PatchView & { rationale: string | null })[] }>("GET", `${b(id)}/events`),
    // conversation
    takeTurn: (id: string, f: { text?: string; audio?: Blob; focus_path?: string | null; intent?: string; skip?: string }) =>
      form<T.TurnResult>(`${b(id)}/turns`, { text: f.text, audio: f.audio, focus_path: f.focus_path ?? undefined, intent: f.intent, skip: f.skip }),
    nextQuestion: (id: string) => json<T.NextQuestion>("GET", `${b(id)}/next-question`),
    turns: (id: string) => json<{ turns: T.Turn[] }>("GET", `${b(id)}/turns`),
    portfolio: () => json<{id:string;name:string;version:number;description:string;brief:string}[]>("GET","/v1/launch"),
    coach: (body:object) => json<{role:string;text:string;model:string;input:number;output:number}[]>("POST","/v1/launch/coach",body),
    launchPreview: (id:string,body:object) => json<{monthly:number;remaining:number;warnings:string[]}>("POST",b(id)+"/launch",body),
    launch: (id:string,body:object) => json<{business_id:string;status:string}>("POST",b(id)+"/launch",{...body,confirm:true}),
    operations: (id: string) => json<import("./shop").Board>("GET", `/v1/businesses/${id}/operations`),
    transact: (id: string, data: object) => json("POST", `/v1/businesses/${id}/operations`, data),
    invite: (id: string) => json<{token:string}>("POST", `/v1/businesses/${id}/operations/invite`),
    planIntent: (id: string, phrase: string) =>
      json<{field: "savings" | "price" | "daily" | "unknown"}>("POST", b(id) + "/plan-intent", {phrase}),
    // patches
    proposePatch: (id: string, body: Schemas["PatchIn"], key = newIdempotencyKey()) =>
      json<T.PatchView>("POST", `${b(id)}/patches`, body, key),
    decide: (patchId: string, body: Schemas["DecisionIn"], key = newIdempotencyKey()) =>
      json<T.DecisionResult>("POST", `/v1/patches/${enc(patchId)}/decision`, body, key),
    revert: (patchId: string) => json<{ new_version: number; rebuild_plan: T.RebuildPlan }>("POST", `/v1/patches/${enc(patchId)}/revert`),
    // builds
    rebuildPlan: (id: string, from?: number, to?: number) => {
      const q = new URLSearchParams();
      if (from !== undefined) q.set("from_version", String(from));
      if (to !== undefined) q.set("to_version", String(to));
      const qs = q.toString();
      return json<T.RebuildPlan>("GET", `${b(id)}/rebuild-plan${qs ? `?${qs}` : ""}`);
    },
    startBuild: (id: string, mode: "incremental" | "full" = "incremental", key = newIdempotencyKey()) =>
      json<{ build_id: string; status: string; events_url: string }>("POST", `${b(id)}/builds`, { mode }, key),
    getBuild: (buildId: string) => json<T.Build>("GET", `/v1/builds/${enc(buildId)}`),
    buildNodes: (buildId: string) => json<{ build_id: string; nodes: T.BuildNode[] }>("GET", `/v1/builds/${enc(buildId)}/nodes`),
    /** Server-sent build events, read with fetch so the session header is sent. Resolves at the end. */
    async streamBuild(buildId: string, onEvent: (e: T.BuildEvent) => void, signal?: AbortSignal): Promise<void> {
      const res = await fetchImpl(`${baseUrl}/v1/builds/${enc(buildId)}/events`, { headers: headers(), signal });
      if (!res.ok || !res.body) {
        await parse(res);
        return;
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let cut: number;
        while ((cut = buffer.indexOf("\n\n")) >= 0) {
          const ev = parseSse(buffer.slice(0, cut));
          buffer = buffer.slice(cut + 2);
          if (ev) onEvent(ev);
        }
      }
    },
    // assets
    assets: (id: string) => json<{ assets: T.AssetSummary[]; build_id: string | null }>("GET", `${b(id)}/assets`),
    asset: (id: string, kind: string, lang?: T.Lang, version?: number) => {
      const q = new URLSearchParams({ format: "json" });
      if (lang) q.set("lang", lang);
      if (version !== undefined) q.set("version", String(version));
      return json<T.TextAsset>("GET", `${b(id)}/assets/${kind}?${q}`);
    },
    assetText: (id: string, kind: string, format: "html" | "svg" | "text", lang?: T.Lang) =>
      text(`${b(id)}/assets/${kind}?format=${format}${lang ? `&lang=${lang}` : ""}`),
    assetBlob: (id: string, kind: string, format: string, lang?: T.Lang) =>
      blob(`${b(id)}/assets/${kind}?format=${format}${lang ? `&lang=${lang}` : ""}`),
    /** Without `from`, compares with the build before the latest one. */
    assetDiff: (id: string, kind: string, from?: number, to?: number) => {
      const q = new URLSearchParams();
      if (from !== undefined) q.set("from_version", String(from));
      if (to !== undefined) q.set("to_version", String(to));
      const qs = q.toString();
      return json<T.AssetDiff>("GET", `${b(id)}/assets/${kind}/diff${qs ? `?${qs}` : ""}`);
    },
    provenance: (id: string, q: { path?: string; placeholder?: string }) =>
      json<T.Provenance>("GET", `${b(id)}/provenance?${new URLSearchParams(q as Record<string, string>)}`),
    // ledger and tests
    ledgerDraft: (id: string, f: { text?: string; audio?: Blob; photo?: Blob; fields?: object; date?: string }) =>
      form<T.LedgerEntry>(`${b(id)}/ledger`, { text: f.text, audio: f.audio, photo: f.photo, fields: f.fields ? JSON.stringify(f.fields) : undefined, date: f.date }),
    ledgerConfirm: (entryId: string, edits?: object) => json<T.ConfirmResult>("POST", `/v1/ledger/${enc(entryId)}/confirm`, { edits: edits ?? null }),
    ledgerUpdate: (entryId: string, fields: object) => json<T.ConfirmResult>("PATCH", `/v1/ledger/${enc(entryId)}`, fields),
    ledgerDiscard: (entryId: string) => json<void>("DELETE", `/v1/ledger/${enc(entryId)}`),
    ledger: (id: string) => json<{ entries: T.LedgerEntry[]; today: string }>("GET", `${b(id)}/ledger`),
    tests: (id: string) => json<T.TestsView>("GET", `${b(id)}/tests`),
    // what-if
    createFork: (id: string, template: Schemas["ForkIn"]["template"]) => json<T.ForkCreated>("POST", `${b(id)}/forks`, { template }),
    forks: (id: string) => json<{ forks: { fork_id: string; template: string; label: Record<T.Lang, string> }[] }>("GET", `${b(id)}/forks`),
    compare: (id: string, forkId: string) => json<T.Comparison>("GET", `${b(id)}/compare/${enc(forkId)}`),
    forkPatch: (forkId: string, ops: T.PatchOp[]) => json<{ version: number }>("POST", `/v1/forks/${enc(forkId)}/patches`, { ops }),
    adopt: (forkId: string) => json<T.PatchView>("POST", `/v1/forks/${enc(forkId)}/adopt`),
    deleteFork: (forkId: string) => json<void>("DELETE", `/v1/forks/${enc(forkId)}`),
    // schemes, speech, export
    schemes: (id: string) => json<{ matches: T.SchemeMatch[]; hidden: string[]; data_version: string; verified: boolean | null }>("GET", `${b(id)}/schemes`),
    dismissScheme: (id: string, schemeId: string) => json<void>("POST", `${b(id)}/schemes/${enc(schemeId)}/dismiss`),
    tts: (textToSay: string, lang: T.Lang, speed = 1) => json<{ audio_url: string }>("POST", "/v1/speech/tts", { text: textToSay, lang, speed }),
    exportZip: (id: string) => blob(`${b(id)}/export`),
    // eval and demo
    metrics: (id: string) => json<{ builds: T.MetricRow[]; offline_ai: boolean }>("GET", `/v1/metrics/summary?business_id=${enc(id)}`),
    metricsCsv: (id: string) => blob(`/v1/metrics/export?business_id=${enc(id)}`),
    baseline: (id: string) => json<Record<string, unknown>>("POST", "/v1/eval/baseline", { business_id: id }),
    seed: (persona: "sunita" | "meena" | "farida") => json<{ business_id: string; build_id: string }>("POST", "/v1/dev/seed", { persona }),
    replayLedger: (id: string, days = 7, pattern: "below_plan" | "on_plan" | "above_plan" = "below_plan") =>
      json<T.TestsView>("POST", "/v1/dev/replay-ledger", { business_id: id, days, pattern }),
  };
}

export type Api = ReturnType<typeof createClient>;

export function parseSse(chunk: string): T.BuildEvent | null {
  let id = 0;
  let type = "message";
  const data: string[] = [];
  for (const line of chunk.split("\n")) {
    if (line.startsWith("id:")) id = Number(line.slice(3).trim());
    else if (line.startsWith("event:")) type = line.slice(6).trim();
    else if (line.startsWith("data:")) data.push(line.slice(5).trim());
  }
  if (data.length === 0) return null;
  return { seq: id, type, payload: safeJson(data.join("\n")) as Record<string, unknown> };
}

function enc(s: string): string {
  return encodeURIComponent(s);
}

function safeJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return { raw: text };
  }
}

function isProblem(x: unknown): x is T.Problem {
  return typeof x === "object" && x !== null && "code" in x && typeof (x as { code: unknown }).code === "string";
}

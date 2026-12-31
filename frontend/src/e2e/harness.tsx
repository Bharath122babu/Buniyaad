// Harness of the live UI suite (src/e2e/*.test.tsx): the real screens in jsdom against the real
// backend that scripts/e2e.sh starts.
//
// What it proves, per route of src/app/routes.tsx:
// - the screen renders with no uncaught error, no error banner (role="alert"), and every request
//   it makes answers 2xx;
// - every enabled button, link, radio, checkbox and graph node is clicked, each in a fresh render
//   (re-seeded on the server whenever an earlier click wrote something), and each click makes no
//   error, gets only 2xx answers, and has an effect someone could see: a request, a navigation, a
//   DOM change, a download, speech, a copy, a file picker or an external link. A click with none
//   is a dead button. Controls that appear only after a click (a readback's Yes, a sheet's Close)
//   are reached by replaying the clicks that led to them.
// - the onboarding (Welcome, Consent, the whole intake by text, "Make my kit"), every example goal
//   of the Ask screen to done or waiting, approvals decided on both screens, a question answered,
//   a goal cancelled, the System screen against the server's own lists, and last, "delete my data".
//
// Browser features jsdom lacks are stood in for, never the app's code: fetch resolves relative
// URLs against the page (as a browser does) and sends jsdom's Blobs as real ones; speech, media,
// microphone, clipboard, file picker and downloads are recorded rather than performed.
// Known product bugs are kept as failing assertions under `it.fails` (see KNOWN_BUGS; none are open now).
// The crawl is split over a few files so vitest runs them in parallel workers, each with its own jsdom.
import { transferableAbortController } from "node:util";
import { Buffer } from "node:buffer";
import { afterAll, beforeAll, describe, expect, inject, it } from "vitest";
import { act, fireEvent, render } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider, createMemoryRouter } from "react-router-dom";

import { routes } from "../app/routes";
import { usePlayer } from "../lib/audio/player";
import { initI18n } from "../lib/i18n";
import { useQueue } from "../lib/offline/queue";
import { useSession } from "../lib/session";

declare module "vitest" {
  export interface ProvidedContext {
    apiUrl: string;
  }
}

export const API = inject("apiUrl");
export const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

// ---- recorders and browser stand-ins ---------------------------------------------------------

interface NetCall {
  gen: number;
  method: string;
  path: string;
  status: number | "pending" | "aborted" | "network-error";
}
interface Effect {
  gen: number;
  kind: "download" | "speech" | "clipboard" | "file-picker" | "external" | "media";
  detail: string;
}

export const rec = {
  gen: 0,
  inflight: 0,
  calls: [] as NetCall[],
  effects: [] as Effect[],
  errors: [] as { gen: number; text: string }[],
  /** Hold back answers whose "METHOD /path?query" matches, to fix the order in which answers arrive. */
  delays: [] as [RegExp, number][],
};
let originalFetch: typeof fetch;
/** The real fetch, for set-up and checks that should not count as the app's calls. */
export const serverFetch = (path: string, init?: RequestInit) => originalFetch(API + path, init);

const recorder = { active: false, startedAt: 0, text: "मेरा नाम सुनीता है" };
let photoText = "22 थाली";

// jsdom's FormData and Files are not built by Node's fetch implementation.
// Encode the same multipart wire format explicitly so native fetch receives exact bytes.
async function toNodeBody(body: BodyInit | null | undefined): Promise<{ body: BodyInit | null | undefined; contentType?: string }> {
  if (!(body instanceof FormData)) return { body };
  const boundary = "ff-live-" + crypto.randomUUID();
  const chunks: Buffer[] = [];
  const quoted = (value: string) => value.replace(/["\r\n]/g, (c) => encodeURIComponent(c));
  for (const [key, value] of body.entries()) {
    const field = quoted(key);
    if (typeof value === "string") {
      chunks.push(Buffer.from(`--${boundary}\r\nContent-Disposition: form-data; name="${field}"\r\n\r\n${value}\r\n`));
    } else {
      const bytes = await new Promise<ArrayBuffer>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result as ArrayBuffer);
        reader.onerror = () => reject(reader.error);
        reader.readAsArrayBuffer(value);
      });
      const name = quoted((value as File).name || "blob");
      const mime = value.type || "application/octet-stream";
      chunks.push(Buffer.from(`--${boundary}\r\nContent-Disposition: form-data; name="${field}"; filename="${name}"\r\nContent-Type: ${mime}\r\n\r\n`),
        Buffer.from(bytes), Buffer.from("\r\n"));
    }
  }
  chunks.push(Buffer.from(`--${boundary}--\r\n`));
  return { body: Buffer.concat(chunks) as unknown as BodyInit, contentType: "multipart/form-data; boundary=" + boundary };
}

/** The app's fetch, as a browser would run it, with every call recorded against the current render. */
function installFetch() {
  const wrapped = async (input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> => {
    const url = new URL(typeof input === "string" || input instanceof URL ? String(input) : input.url, window.location.href);
    const call: NetCall = { gen: rec.gen, method: (init.method ?? "GET").toUpperCase(), path: url.pathname + url.search, status: "pending" };
    rec.calls.push(call);
    rec.inflight += 1;
    let streaming = false;
    // Node fetch uses Node's AbortSignal brand, not jsdom's. Bridge cancellation without
    // changing the application's signals or ignoring canceled network requests.
    const controller = init.signal ? transferableAbortController() : undefined;
    const abort = () => controller?.abort(init.signal?.reason);
    if (init.signal?.aborted) abort();
    else init.signal?.addEventListener("abort", abort, { once: true });
    try {
      const delay = rec.delays.find(([r]) => r.test(`${call.method} ${call.path}`));
      if (delay) await sleep(delay[1]);
      const encoded = await toNodeBody(init.body);
      const headers = new Headers(init.headers);
      if (encoded.contentType) headers.set("Content-Type", encoded.contentType);
      const res = await originalFetch(url.href, { ...init, headers: Object.fromEntries(headers.entries()), body: encoded.body, signal: controller?.signal });
      call.status = res.status;
      if (res.body && (res.headers.get("content-type") ?? "").startsWith("text/event-stream")) {
        // Keep a server-sent stream counted as in flight until it ends.
        streaming = true;
        const reader = res.body.getReader();
        const stream = new ReadableStream<Uint8Array>({
          async pull(ctl) {
            try {
              const { done, value } = await reader.read();
              if (done) {
                rec.inflight -= 1;
                ctl.close();
              } else ctl.enqueue(value);
            } catch (err) {
              rec.inflight -= 1; // aborted when she leaves the screen
              ctl.error(err);
            }
          },
          cancel() {
            rec.inflight -= 1;
            void reader.cancel();
          },
        });
        return new Response(stream, { status: res.status, headers: res.headers });
      }
      return res;
    } catch (err) {
      call.status = init.signal?.aborted ? "aborted" : "network-error";
      if (!init.signal?.aborted) console.warn("Live fetch failed", call.method, call.path, err);
      throw err;
    } finally {
      if (!streaming) rec.inflight -= 1;
    }
  };
  globalThis.fetch = wrapped as typeof fetch;
}

function installBrowserStandIns() {
  // Speech: recorded; it "speaks" until cancelled, as a long sentence would.
  class Utterance {
    lang = "";
    rate = 1;
    onend: (() => void) | null = null;
    onerror: (() => void) | null = null;
    constructor(readonly text: string) {}
  }
  Object.defineProperty(window, "SpeechSynthesisUtterance", { value: Utterance, configurable: true });
  Object.defineProperty(window, "speechSynthesis", {
    configurable: true,
    value: {
      speak: (u: Utterance) => rec.effects.push({ gen: rec.gen, kind: "speech", detail: u.text.slice(0, 60) }),
      cancel: () => undefined,
    },
  });
  window.HTMLMediaElement.prototype.play = function () {
    rec.effects.push({ gen: rec.gen, kind: "media", detail: this.src });
    return Promise.resolve();
  };
  window.HTMLMediaElement.prototype.pause = () => undefined;
  // Downloads: object URLs and the hidden <a download> the app clicks.
  let n = 0;
  URL.createObjectURL = () => `blob:${API}/download-${++n}`;
  URL.revokeObjectURL = () => undefined;
  const anchorClick = HTMLAnchorElement.prototype.click;
  HTMLAnchorElement.prototype.click = function () {
    if (this.download) {
      rec.effects.push({ gen: rec.gen, kind: "download", detail: this.download });
      return;
    }
    anchorClick.call(this);
  };
  // A file picker: the founder picks a photo of her sales slip.
  const inputClick = HTMLInputElement.prototype.click;
  HTMLInputElement.prototype.click = function () {
    if (this.type !== "file") return inputClick.call(this);
    rec.effects.push({ gen: rec.gen, kind: "file-picker", detail: this.accept });
    const file = new File([photoText], "slip.jpg", { type: "image/jpeg" });
    Object.defineProperty(this, "files", { value: [file], configurable: true });
    fireEvent.change(this);
  };
  // Clipboard (Share falls back to copying where the phone cannot share).
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText: async (t: string) => void rec.effects.push({ gen: rec.gen, kind: "clipboard", detail: t.slice(0, 60) }) },
  });
  // Microphone: a recorder whose clip is the words the test says (the offline speech client reads text bytes).
  Object.defineProperty(navigator, "mediaDevices", {
    configurable: true,
    value: { getUserMedia: async () => ({ getTracks: () => [{ stop: () => undefined }] }) },
  });
  class FakeRecorder {
    state = "inactive";
    mimeType = "audio/webm";
    ondataavailable: ((e: { data: Blob }) => void) | null = null;
    onstop: (() => void) | null = null;
    start() {
      this.state = "recording";
      recorder.active = true;
      recorder.startedAt = Date.now();
    }
    stop() {
      this.state = "inactive";
      recorder.active = false;
      this.ondataavailable?.({ data: new Blob([recorder.text], { type: "audio/webm" }) });
      this.onstop?.();
    }
  }
  Object.defineProperty(window, "MediaRecorder", { value: FakeRecorder, configurable: true });
  // React Flow measures its box; jsdom has no layout.
  Object.defineProperty(window, "ResizeObserver", {
    configurable: true,
    value: class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  });
  // A link that leaves the app (a scheme's official page) is recorded, not followed.
  document.addEventListener(
    "click",
    (e) => {
      const a = (e.target as Element | null)?.closest?.("a[href]") as HTMLAnchorElement | null;
      if (a && new URL(a.href, window.location.href).origin !== window.location.origin) {
        e.preventDefault();
        rec.effects.push({ gen: rec.gen, kind: "external", detail: a.href });
      }
    },
    true,
  );
  window.addEventListener("error", (e) => rec.errors.push({ gen: rec.gen, text: `uncaught: ${e.message}` }));
  const consoleError = console.error.bind(console);
  console.error = (...args: unknown[]) => {
    const text = args.map((a) => (a instanceof Error ? a.message : String(a))).join(" ");
    rec.errors.push({ gen: rec.gen, text: `console.error: ${text.slice(0, 300)}` });
    consoleError(...args);
  };
}

// ---- the server, used directly for set-up ----------------------------------------------------

export interface Ctx {
  token: string | null;
  founderId: string | null;
  businessId: string | null;
  path: string;
}
export interface Biz {
  token: string;
  founderId: string;
  businessId: string;
}

export async function call<T>(method: string, path: string, token: string | null, body?: unknown): Promise<T> {
  const res = await originalFetch(API + path, {
    method,
    headers: { ...(token ? { Authorization: `Bearer ${token}` } : {}), ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  if (!res.ok) throw new Error(`set-up ${method} ${path} -> ${res.status}: ${text.slice(0, 200)}`);
  return (text ? JSON.parse(text) : undefined) as T;
}

export async function founder(): Promise<{ token: string; founderId: string }> {
  const s = await call<{ token: string; founder_id: string }>("POST", "/v1/sessions", null, { language: "en" });
  return { token: s.token, founderId: s.founder_id };
}

export async function seeded(persona = "sunita"): Promise<Biz> {
  const f = await founder();
  const b = await call<{ business_id: string }>("POST", "/v1/dev/seed", f.token, { persona });
  return { ...f, businessId: b.business_id };
}

export interface Goal {
  goal_id: string;
  status: string;
  answer: { text: string } | null;
}

export async function goal(c: Biz, text: string): Promise<Goal> {
  const g = await call<{ goal_id: string }>("POST", "/v1/agents/goals", c.token, { business_id: c.businessId, text });
  for (let i = 0; i < 200; i++) {
    const got = await call<Goal>("GET", `/v1/agents/goals/${g.goal_id}`, c.token);
    if (["done", "failed", "cancelled", "waiting"].includes(got.status)) return got;
    await sleep(25);
  }
  throw new Error(`goal ${text} did not settle`);
}

export interface RunRecord {
  run_id: string;
  status: string;
}

/** Start a v5 run (docs/V5_API.md) and wait until it stops working (finished or waiting for her). */
export async function run(c: Biz, text: string): Promise<RunRecord> {
  const r = await call<{ run_id: string }>("POST", "/v1/runs", c.token, { text, business_id: c.businessId });
  for (let i = 0; i < 400; i++) {
    const got = await call<RunRecord>("GET", `/v1/runs/${r.run_id}`, c.token);
    if (got.status !== "working") return got;
    await sleep(25);
  }
  throw new Error(`run ${text} did not settle`);
}

/** The desktop device is one per server: put it back to not paused, in dry-run, before a Screen render. */
export async function resetDesktop(token: string) {
  await call("POST", "/v1/devices/desktop/resume", token);
  await call("POST", "/v1/devices/desktop/mode", token, { mode: "dry_run" });
}

export async function secondBuild(c: Biz) {
  const b = await call<{ version: number }>("GET", `/v1/businesses/${c.businessId}`, c.token);
  const p = await call<{ patch_id: string }>("POST", `/v1/businesses/${c.businessId}/patches`, c.token, {
    base_version: b.version,
    ops: [{ op: "replace", path: "/money/savings/value", value: 2_500_000 }],
  });
  await call("POST", `/v1/patches/${p.patch_id}/decision`, c.token, { decision: "approve", confirm_warnings: true });
  const build = await call<{ build_id: string }>("POST", `/v1/businesses/${c.businessId}/builds`, c.token, { mode: "incremental" });
  for (let i = 0; i < 200; i++) {
    const got = await call<{ status: string }>("GET", `/v1/builds/${build.build_id}`, c.token);
    if (got.status === "done") return;
    await sleep(25);
  }
  throw new Error("second build did not finish");
}

// ---- rendering, settling, observing ---------------------------------------------------------

export interface Mounted {
  router: ReturnType<typeof createMemoryRouter>;
  unmount: () => Promise<void>;
}

/** The page as she sees it: markup plus the state of form controls (React sets `checked` and `value` as properties). */
export function snapshot(): string {
  const fields = Array.from(document.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>("input, textarea"))
    .map((f) => `${(f as HTMLInputElement).checked ? 1 : 0}:${f.value}`)
    .join("|");
  const dialogs = Array.from(document.querySelectorAll("dialog")).map((d) => (d.hasAttribute("open") ? 1 : 0)).join("");
  return `${document.body.innerHTML}\n${fields}\n${dialogs}`;
}

/** Wait until no request is in flight, nothing is loading and the DOM has been still for a moment. */
export async function settle(maxMs = 10_000) {
  const t0 = Date.now();
  let quiet = Date.now();
  let last = snapshot();
  while (Date.now() - t0 < maxMs) {
    await sleep(10);
    const html = snapshot();
    const busy =
      rec.inflight > 0 ||
      html !== last ||
      document.querySelector('[aria-busy="true"]') !== null ||
      (document.body.textContent ?? "").includes("Loading…") || // a lazy screen (the Studio) still loading
      (recorder.active && Date.now() - recorder.startedAt < 800); // she speaks for most of a second
    last = html;
    if (busy) quiet = Date.now();
    else if (Date.now() - quiet >= 50) return;
  }
}

export async function mount(c: Ctx, lang: "en" | "hi" = "en"): Promise<Mounted> {
  rec.gen += 1;
  localStorage.clear();
  usePlayer.setState({ playingId: null });
  recorder.active = false;
  useSession.setState({ token: c.token, founderId: c.founderId, businessId: c.businessId, language: lang, voiceSpeed: 1, textSize: "normal" });
  initI18n(lang);
  const router = createMemoryRouter(routes, { initialEntries: [c.path] });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 10_000 } } });
  const view = render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  await settle();
  return {
    router,
    unmount: async () => {
      view.unmount();
      client.clear();
      rec.gen += 1; // whatever is still in flight belongs to no click
      for (let i = 0; i < 100 && rec.inflight > 0; i++) await sleep(10);
    },
  };
}

interface Control {
  key: string;
  el: HTMLElement;
  scope: "layout" | "page";
  selected: boolean;
}

// Ids differ between set-ups (each fresh business has its own), so they are left out of a control's key.
const IDS = /\b[bgfpl]_[0-9a-f]{8,}\b/g;
const nameOf = (el: HTMLElement) => rawName(el).replace(IDS, "<id>");
const rawName = (el: HTMLElement) => {
  if (el.matches('input[type="checkbox"]')) return (el.closest("label")?.textContent ?? "").replace(/\s+/g, " ").trim();
  // A run in the Workbench's list is named by its request alone: its status chip, time and answer
  // change while the run goes on, so a fresh render would not find the same name.
  const request = el.matches('a[href^="/workbench/runs/"]') ? el.querySelector("span span")?.textContent : null;
  if (request) return `run ${request.replace(/\s+/g, " ").trim()}`;
  if (el.classList.contains("react-flow__node")) return `node ${el.getAttribute("data-id") ?? ""}`;
  return (el.getAttribute("aria-label") ?? el.textContent ?? el.getAttribute("title") ?? "").replace(/\s+/g, " ").trim();
};

/** Every enabled control on the page, keyed by role, name and position among same-named ones. */
export function controls(): Control[] {
  const els = Array.from(
    document.querySelectorAll<HTMLElement>('button, a[href], [role="button"], [role="radio"], input[type="checkbox"], .react-flow__node'),
  ).filter((el) => {
    if ((el as HTMLButtonElement).disabled || el.getAttribute("aria-disabled") === "true") return false;
    if (el.closest("[hidden], [aria-hidden='true']")) return false;
    const dialog = el.closest("dialog");
    return dialog === null || dialog.hasAttribute("open");
  });
  const counts = new Map<string, number>();
  return els.map((el) => {
    const role = el.tagName === "A" ? "link" : el.classList.contains("react-flow__node") ? "node" : el.getAttribute("role") ?? (el.tagName === "INPUT" ? "checkbox" : "button");
    const scope = el.closest("header, nav[aria-label='main']") ? "layout" : "page";
    const base = `${role}:${nameOf(el)}`;
    const i = counts.get(base) ?? 0;
    counts.set(base, i + 1);
    // Already chosen: a pressed option, the checked radio, or a link to the page she is on.
    const selected = el.getAttribute("aria-pressed") === "true" || el.getAttribute("aria-checked") === "true" || el.getAttribute("aria-current") === "page";
    return { key: i === 0 ? base : `${base}#${i}`, el, scope, selected };
  });
}

export type Fill = Record<string, string | ((c: Ctx) => string)>;

function fillInputs(fill: Fill, c: Ctx) {
  for (const [label, v] of Object.entries(fill)) {
    const value = typeof v === "function" ? v(c) : v;
    const el = findField(label);
    if (el && el.value === "" && !el.disabled) fireEvent.change(el, { target: { value } });
  }
}

export function findField(label: string): HTMLInputElement | HTMLTextAreaElement | null {
  const byAria = document.querySelector<HTMLInputElement>(`input[aria-label="${label}"], textarea[aria-label="${label}"]`);
  if (byAria) return byAria;
  for (const l of Array.from(document.querySelectorAll("label"))) {
    if ((l.textContent ?? "").includes(label)) {
      const f = l.querySelector<HTMLInputElement | HTMLTextAreaElement>("input:not([type=checkbox]), textarea");
      if (f) return f;
    }
  }
  return null;
}

/** Where the records stand now, so a click's own problems can be told from earlier ones. */
export const mark = () => ({ calls: rec.calls.length, errors: rec.errors.length, alerts: alerts() });
const alerts = () => Array.from(document.querySelectorAll('[role="alert"]')).map((a) => `alert: ${(a.textContent ?? "").trim().slice(0, 160)}`);

// Answers the contract gives on purpose and the screens show as a plain state, not an error:
// the desktop screenshot is 404 until the desktop agent has looked at the screen (docs/V5_API.md).
const EXPECTED: [RegExp, number][] = [[/^GET \/v1\/devices\/desktop\/screenshot(\?|$)/, 404]];

/** Problems of the current render (since `from`, if given): errors, failed requests, error banners. */
export function problems(gen: number, from?: ReturnType<typeof mark>): string[] {
  const out: string[] = [];
  for (const e of rec.errors.slice(from?.errors ?? 0)) if (e.gen === gen) out.push(e.text);
  for (const c of rec.calls.slice(from?.calls ?? 0)) {
    if (c.gen !== gen || c.status === "aborted") continue;
    // Background polls can still be in flight at the observation point. Only a settled
    // fetch rejection is a network error; pending writes are still flagged.
    if (c.status === "pending" && c.method === "GET") continue;
    if (EXPECTED.some(([r, st]) => st === c.status && r.test(`${c.method} ${c.path}`))) continue;
    if (c.status === "pending" || c.status === "network-error" || c.status < 200 || c.status >= 300) out.push(`HTTP ${c.status} ${c.method} ${c.path}`);
  }
  const before = new Set(from?.alerts ?? []);
  out.push(...alerts().filter((a) => !before.has(a)));
  if (document.body.textContent?.includes("Unexpected Application Error")) out.push("router error screen");
  return out;
}

interface ClickResult {
  scenario: string;
  key: string;
  problems: string[];
  effects: string[];
  navigated: boolean;
  newKeys: string[];
}

// ---- scenarios ----------------------------------------------------------------------------

export interface Scenario {
  name: string;
  setup: () => Promise<Ctx>;
  fill?: Fill;
  mic?: string;
  photo?: string;
  /** Controls not clicked by the crawl (each is tested on its own below). */
  skip?: RegExp[];
  local?: (c: Ctx) => void;
}

const DELETE_YES = /^button:Yes, delete everything/;

const kitScenario = (kind: string): Scenario => ({
  name: `/kit/${kind}`,
  setup: async () => {
    const c = await seeded();
    await secondBuild(c);
    return { ...c, path: `/kit/${kind}` };
  },
});

export const SCENARIOS: Scenario[] = [
  { name: "/welcome", setup: async () => ({ token: null, founderId: null, businessId: null, path: "/welcome" }) },
  { name: "/consent", setup: async () => ({ token: null, founderId: null, businessId: null, path: "/consent" }) },
  {
    name: "/home",
    setup: async () => {
      const c = await seeded();
      await call("POST", "/v1/dev/replay-ledger", c.token, { business_id: c.businessId, days: 7, pattern: "below_plan" });
      return { ...c, path: "/home" };
    },
  },
  {
    name: "/talk (intake)",
    setup: async () => {
      const f = await founder();
      const b = await call<{ business_id: string }>("POST", "/v1/businesses", f.token, { language: "en" });
      return { ...f, businessId: b.business_id, path: "/talk" };
    },
    fill: { "Type here…": "मेरा नाम सुनीता है" },
    mic: "मेरा नाम सुनीता है",
  },
  { name: "/talk (ready to build)", setup: async () => ({ ...(await seeded()), path: "/talk" }) },
  ...["price_board", "catalog", "plan_30_day", "loan_report", "voice_summary"].map(kitScenario),
  {
    name: "/change",
    setup: async () => ({ ...(await seeded()), path: "/change" }),
    fill: { "Type here…": "अब मेरे पास पच्चीस हज़ार हैं" },
    mic: "अब मेरे पास पच्चीस हज़ार हैं",
  },
  {
    name: "/hisaab",
    setup: async () => {
      const c = await seeded();
      await call("POST", "/v1/dev/replay-ledger", c.token, { business_id: c.businessId, days: 3, pattern: "on_plan" });
      return { ...c, path: "/hisaab" };
    },
    fill: { "Type here…": "आज 18 थाली बिकी" },
    mic: "आज 18 थाली बिकी",
    photo: "22 थाली",
  },
  {
    name: "/checks",
    setup: async () => {
      const c = await seeded();
      await call("POST", "/v1/dev/replay-ledger", c.token, { business_id: c.businessId, days: 7, pattern: "below_plan" });
      return { ...c, path: "/checks" };
    },
  },
  {
    name: "/whatif",
    setup: async () => {
      const c = await seeded();
      await call("POST", `/v1/businesses/${c.businessId}/forks`, c.token, { template: "small_loan" });
      return { ...c, path: "/whatif" };
    },
  },
  { name: "/schemes", setup: async () => ({ ...(await seeded()), path: "/schemes" }) },
  { name: "/settings", setup: async () => ({ ...(await seeded()), path: "/settings" }), fill: { "PIN": "1234" }, skip: [DELETE_YES] },
  {
    name: "/offline",
    setup: async () => ({ ...(await seeded()), path: "/offline" }),
    local: (c) =>
      useQueue.setState({ items: [{ id: "q1", businessId: c.businessId ?? "", date: new Date().toISOString().slice(0, 10), fields: { units: { thali: 5 } }, createdAt: new Date().toISOString() }] }),
  },
  {
    name: "/agents",
    setup: async () => {
      const c = await seeded();
      await goal(c, "should I raise price?");
      return { ...c, path: "/agents" };
    },
    fill: { "What should be done?": "kal gas cylinder book karna yaad dilana" },
  },
  {
    name: "/agents/goals/:goalId",
    setup: async () => {
      const c = await seeded();
      const g = await goal(c, "aaj 25 thali biki");
      return { ...c, path: `/agents/goals/${g.goal_id}` };
    },
  },
  {
    name: "/agents/approvals",
    setup: async () => {
      const c = await seeded();
      await goal(c, "aaj 25 thali biki"); // confirm_entry
      await goal(c, "udyam registration karwa do"); // handoff
      await goal(c, "namaste"); // question
      await goal(c, "customer ko reply karo ki kal tiffin 1 baje aayega"); // send_message
      return { ...c, path: "/agents/approvals" };
    },
    fill: { "Your answer": "mujhe sarkari yojana dekhni hai" },
  },
  { name: "/agents/system", setup: async () => ({ ...(await seeded()), path: "/agents/system" }) },
  { name: "/studio", setup: async () => ({ ...(await seeded()), path: "/studio" }), fill: { "Business id": (c) => c.businessId ?? "" } },
  { name: "/studio/:businessId", setup: async () => { const c = await seeded(); return { ...c, path: `/studio/${c.businessId}` }; } },
  {
    name: "/studio/:businessId/history",
    setup: async () => {
      const c = await seeded();
      await secondBuild(c);
      return { ...c, path: `/studio/${c.businessId}/history` };
    },
  },
  { name: "/studio/eval", setup: async () => ({ ...(await seeded()), path: "/studio/eval" }) },
  // v5 Workbench (docs/V5_API.md). Each set-up starts the runs its screen shows.
  {
    name: "/workbench",
    setup: async () => {
      const c = await seeded();
      await run(c, "/research tiffin prices in Gwalior");
      return { ...c, path: "/workbench" };
    },
    fill: { "What should be done?": "/research tiffin prices in Gwalior" },
  },
  {
    name: "/workbench/runs/:runId",
    setup: async () => {
      const c = await seeded();
      const r = await run(c, "/code fix the bug in calc.py");
      return { ...c, path: `/workbench/runs/${r.run_id}` };
    },
    fill: { "Your answer": "use the sample workspace" },
  },
  {
    name: "/workbench/screen",
    setup: async () => {
      const c = await seeded();
      await resetDesktop(c.token);
      await run(c, "/computer open a terminal and type hello");
      await resetDesktop(c.token);
      return { ...c, path: "/workbench/screen" };
    },
  },
  { name: "/workbench/browser", setup: async () => ({ ...(await seeded()), path: "/workbench/browser" }) },
  {
    name: "/workbench/terminal",
    setup: async () => {
      const c = await seeded();
      await run(c, "/computer open a terminal and type hello");
      return { ...c, path: "/workbench/terminal" };
    },
  },
  { name: "/workbench/agents", setup: async () => ({ ...(await seeded()), path: "/workbench/agents" }) },
  // jsdom has no WebGL 2: the office shows its message and the way to the Workbench (office.test.tsx follows a run through it).
  { name: "/office", setup: async () => ({ ...(await seeded()), path: "/office" }) },
];

// Product bugs found by this suite: the crawl leaves these controls alone, and each has its own
// `it.fails` test (live.test.tsx) that clicks it and expects it to be clean, so it fails while the bug stands.
export interface KnownBug {
  id: string;
  scenario: string;
  /** Keys clicked before the control, from a fresh render. */
  path: string[];
  key: RegExp;
  /** Leave the scenario's inputs empty. */
  noFill?: boolean;
}
// Pass 2 fixed BUG-1 to BUG-5: the crawl now clicks those controls like any other (where they are
// enabled), and each has its own regression test under "fixed product bugs" in live.test.tsx.
export const KNOWN_BUGS: KnownBug[] = [];

const LAYOUT_SEEN = new Set<string>();
const SUMMARY = new Map<string, { clicked: number; skipped: number; keys: string[] }>();
const MAX_DEPTH = 6;

interface CrawlState {
  ctx: Ctx | null;
  dirty: boolean;
}

/** Fresh set-up (when needed), render, and replay `path`. Returns the render, or the step that is gone. */
export async function prepare(s: Scenario, state: CrawlState, path: string[]) {
  if (state.dirty || state.ctx === null) {
    state.ctx = await s.setup();
    state.dirty = false;
  }
  const c = state.ctx;
  recorder.text = s.mic ?? recorder.text;
  photoText = s.photo ?? photoText;
  if (s.local) s.local(c);
  else useQueue.setState({ items: [] });
  const m = await mount(c);
  if (s.fill) {
    fillInputs(s.fill, c);
    await settle();
  }
  for (const step of path) {
    const ctl = controls().find((x) => x.key === step);
    if (!ctl) return { m, missing: step };
    await act(async () => void fireEvent.click(ctl.el));
    await settle();
    if (s.fill) {
      fillInputs(s.fill, c);
      await settle();
    }
  }
  return { m, missing: null };
}

const writes = (gen: number) => rec.calls.some((c) => c.gen === gen && c.method !== "GET");

// Controls whose effect jsdom cannot show (it has no layout), so only "no error" is checked for them.
const NO_VISIBLE_EFFECT_IN_JSDOM: RegExp[] = [/^button:Fit View$/];

async function crawl(s: Scenario): Promise<{ results: ClickResult[]; renderProblems: string[]; discovered: number }> {
  const results: ClickResult[] = [];
  const state: CrawlState = { ctx: null, dirty: true };
  const seen = new Set<string>();
  const queue: string[][] = [[]];
  let renderProblems: string[] = [];
  let skipped = 0;
  let discovered = 0;
  const known = KNOWN_BUGS.filter((b) => b.scenario === s.name && !b.noFill);
  while (queue.length > 0) {
    const path = queue.shift()!;
    const first = await prepare(s, state, path);
    if (path.length === 0) {
      renderProblems = problems(rec.gen);
      discovered = controls().length;
    }
    if (writes(rec.gen)) state.dirty = true;
    const todo = first.missing ? [] : controls().filter((c) => !seen.has(c.key));
    await first.m.unmount();
    if (first.missing) {
      results.push({ scenario: s.name, key: path.join(" › "), problems: [`replay: control ${first.missing} is gone`], effects: [], navigated: false, newKeys: [] });
      continue;
    }
    for (const t of todo) {
      seen.add(t.key);
      if (t.scope === "layout" && LAYOUT_SEEN.has(t.key)) continue;
      if (s.skip?.some((r) => r.test(t.key)) || known.some((b) => b.key.test(t.key))) {
        skipped += 1;
        continue;
      }
      if (t.scope === "layout") LAYOUT_SEEN.add(t.key);
      const p = await prepare(s, state, path);
      if (p.missing) {
        results.push({ scenario: s.name, key: [...path, t.key].join(" › "), problems: [`replay: control ${p.missing} is gone`], effects: [], navigated: false, newKeys: [] });
        await p.m.unmount();
        continue;
      }
      const gen = rec.gen;
      const target = controls().find((c) => c.key === t.key);
      if (!target) {
        results.push({ scenario: s.name, key: [...path, t.key].join(" › "), problems: ["control not found on a fresh render"], effects: [], navigated: false, newKeys: [] });
        await p.m.unmount();
        continue;
      }
      const before = new Set(controls().map((c) => c.key));
      const html = snapshot();
      const loc = p.m.router.state.location.pathname + p.m.router.state.location.search;
      const callsBefore = rec.calls.filter((c) => c.gen === gen).length;
      const effectsBefore = rec.effects.filter((e) => e.gen === gen).length;
      const from = mark();
      await act(async () => void fireEvent.click(target.el));
      await settle();
      const after = p.m.router.state.location.pathname + p.m.router.state.location.search;
      const navigated = after !== loc;
      const effects = [
        ...rec.calls.filter((c) => c.gen === gen).slice(callsBefore).map((c) => `${c.method} ${c.path.split("?")[0]} ${c.status}`),
        ...rec.effects.filter((e) => e.gen === gen).slice(effectsBefore).map((e) => `${e.kind}: ${e.detail}`),
        ...(navigated ? [`navigate ${after}`] : []),
        ...(snapshot() !== html ? ["dom changed"] : []),
      ];
      const probs = problems(gen, from);
      // Choosing the option that is already chosen (a pressed choice, the current language) may do nothing.
      if (effects.length === 0 && !target.selected && !NO_VISIBLE_EFFECT_IN_JSDOM.some((r) => r.test(t.key))) probs.push("dead button: no request, navigation or visible change");
      const newKeys = navigated ? [] : controls().map((c) => c.key).filter((k) => !before.has(k) && !seen.has(k));
      if (writes(gen)) state.dirty = true;
      results.push({ scenario: s.name, key: [...path, t.key].join(" › "), problems: probs, effects, navigated, newKeys });
      await p.m.unmount();
      if (newKeys.length > 0 && path.length + 1 < MAX_DEPTH) queue.push([...path, t.key]);
    }
  }
  SUMMARY.set(s.name, { clicked: results.length, skipped, keys: results.map((r) => r.key) });
  return { results, renderProblems, discovered };
}

// ---- helpers for the scripted flows ----------------------------------------------------------

/** Click the one control whose name matches, wait for the screen to settle, and return the problems it caused. */
export async function press(name: RegExp, m?: Mounted, role = "button|link|radio"): Promise<string[]> {
  const gen = rec.gen;
  const from = mark();
  const roles = new RegExp(`^(${role}):`);
  const hit = controls().filter((c) => roles.test(c.key) && name.test(c.key.replace(/^[a-z]+:/, "").replace(/#\d+$/, "")));
  expect(hit.map((c) => c.key), `exactly one control named ${name} on ${m?.router.state.location.pathname ?? "?"}`).toHaveLength(1);
  await act(async () => void fireEvent.click(hit[0]!.el));
  await settle();
  return problems(gen, from);
}

export async function until(check: () => boolean, what: string, ms = 15_000) {
  const t0 = Date.now();
  while (!check()) {
    if (Date.now() - t0 > ms) throw new Error(`timed out waiting for ${what}`);
    await sleep(50);
  }
  await settle();
}

export const text = () => document.body.textContent ?? "";
export const typeInto = (label: string, value: string) => {
  const f = findField(label);
  expect(f, `field ${label}`).not.toBeNull();
  fireEvent.change(f!, { target: { value } });
};

/** Install the stand-ins once per test file and print what the crawl clicked. */
export function useLiveHarness() {
  beforeAll(async () => {
    expect(API, "FF_API_URL must point at a running backend (scripts/e2e.sh starts one)").toMatch(/^http/);
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = false; // as in a browser
    originalFetch = globalThis.fetch.bind(globalThis);
    installFetch();
    installBrowserStandIns();
    const health = await call<{ status: string }>("GET", "/healthz", null);
    expect(health.status).toBe("ok");
  });

  afterAll(() => {
    const rows = [...SUMMARY].map(([k, v]) => `${k.padEnd(30)} clicked ${String(v.clicked).padStart(3)}  skipped ${v.skipped}\n    ${v.keys.join(" | ")}`);
    const total = [...SUMMARY.values()].reduce((a, v) => a + v.clicked, 0);
    console.info(`\nControls clicked per screen (${total} in all):\n${rows.join("\n")}\n`);
  });

}

/** Which file crawls which scenarios (each file runs in its own worker). */
export const CRAWL_SHARDS: Record<"main" | "one" | "two" | "three" | "workbench" | "office", string[]> = {
  main: ["/welcome", "/consent", "/offline", "/schemes", "/agents", "/agents/goals/:goalId", "/agents/approvals", "/agents/system", "/studio",
    "/studio/:businessId/history", "/studio/eval"],
  one: ["/kit/price_board", "/kit/catalog", "/kit/plan_30_day", "/kit/loan_report", "/kit/voice_summary", "/checks"],
  two: ["/hisaab", "/settings", "/home"],
  three: ["/change", "/studio/:businessId", "/whatif", "/talk (intake)", "/talk (ready to build)"],
  workbench: ["/workbench", "/workbench/runs/:runId", "/workbench/screen", "/workbench/browser", "/workbench/terminal", "/workbench/agents"],
  office: ["/office"],
};

/** One test per scenario: render it, then click every control. */
export function crawlSuite(names: string[]) {
  describe("every route: render, then click every control", () => {
    const list = names.map((n) => SCENARIOS.find((s) => s.name === n)!);
    it.each(list.map((s) => [s.name, s] as const))("%s", async (_name, s) => {
      const { results, renderProblems, discovered } = await crawl(s);
      expect(renderProblems, "problems on first render").toEqual([]);
      expect(discovered, "controls on the screen").toBeGreaterThan(0);
      const bad = results.filter((r) => r.problems.length > 0).map((r) => ({ control: r.key, problems: r.problems, effects: r.effects }));
      expect(bad).toEqual([]);
    });
  });
}

export const ANSWERS: Record<string, string> = {
  "/founder/alias": "मेरा नाम सुनीता है",
  "/idea": "घर से टिफ़िन का काम",
  "/founder/location": "ग्वालियर",
  "/money/savings": "चालीस हज़ार",
  "/founder/hours_per_day": "चार घंटे",
  "/products/0": "थाली",
  "/products/0/price": "साठ रुपये",
  "/products/0/inputs/0": "23 रुपये",
  "/products/0/prep_minutes": "6 मिनट",
  "/plan/daily_units": "30",
  "/plan/open_days_per_month": "26 दिन",
  "/plan/one_time_costs/0": "बर्तन और टिफ़िन डिब्बे, 18 हज़ार रुपये",
  "/plan/fixed_costs/0": "गैस 1800 रुपये महीना",
  "/money/loan_need": "नहीं चाहिए",
};

// A small fetch stand-in for screen tests: routes are "METHOD /path" (query string ignored) or a
// RegExp over "METHOD /path?query"; each answers JSON, or a function of the call. Every call is kept.
import { vi } from "vitest";

export interface Call {
  method: string;
  path: string;
  url: string;
  body: unknown;
  headers: Record<string, string>;
}

type Reply = unknown | ((call: Call) => unknown);
export type Routes = [string | RegExp, Reply][];

export class Status {
  constructor(
    readonly status: number,
    readonly body?: unknown,
  ) {}
}

export function installFetch(routes: Routes) {
  const calls: Call[] = [];
  const fn = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = String(input);
    const u = new URL(url, "http://test");
    const method = (init.method ?? "GET").toUpperCase();
    const body = typeof init.body === "string" ? (JSON.parse(init.body) as unknown) : init.body;
    const call: Call = { method, path: u.pathname, url: u.pathname + u.search, body, headers: (init.headers ?? {}) as Record<string, string> };
    calls.push(call);
    const hit = routes.find(([m]) => (typeof m === "string" ? m === `${method} ${u.pathname}` : m.test(`${method} ${u.pathname}${u.search}`)));
    if (!hit) return new Response(JSON.stringify({ code: "not_found", status: 404, detail: `${method} ${url}` }), { status: 404 });
    let out = typeof hit[1] === "function" ? (hit[1] as (c: Call) => unknown)(call) : hit[1];
    let status = 200;
    if (out instanceof Status) {
      status = out.status;
      out = out.body;
    }
    return new Response(out === undefined ? null : JSON.stringify(out), { status, headers: { "Content-Type": "application/json" } });
  });
  vi.stubGlobal("fetch", fn);
  return {
    calls,
    /** Calls matching "METHOD /path". */
    to: (key: string) => calls.filter((c) => `${c.method} ${c.path}` === key),
  };
}

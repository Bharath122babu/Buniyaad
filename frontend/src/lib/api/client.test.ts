import { describe, expect, it, vi } from "vitest";

import { ApiError, NetworkError, createClient } from "./client";

function fakeFetch(status: number, body: unknown) {
  return vi.fn(async () => new Response(body === undefined ? null : JSON.stringify(body), { status }));
}

describe("api client", () => {
  it("sends the bearer token, JSON body and an idempotency key on writes", async () => {
    const fetchImpl = fakeFetch(201, { patch_id: "p_1" });
    const api = createClient({ getToken: () => "tok", fetchImpl });
    await api.proposePatch("b 1", { base_version: 0, ops: [{ op: "add", path: "/x", value: 1 }], source: "form" }, "key-1");
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    const headers = init.headers as Record<string, string>;
    expect(url).toBe("/v1/businesses/b%201/patches");
    expect(init.method).toBe("POST");
    expect(headers.Authorization).toBe("Bearer tok");
    expect(headers["Idempotency-Key"]).toBe("key-1");
    expect(JSON.parse(init.body as string).base_version).toBe(0);
  });

  it("turns problem+json into ApiError with issues", async () => {
    const api = createClient({
      getToken: () => null,
      fetchImpl: fakeFetch(422, { code: "patch.invalid", status: 422, detail: "bad", issues: [{ path: "/a", code: "x", severity: "error", message: "m" }] }),
    });
    const err = await api.getBusiness("b").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).code).toBe("patch.invalid");
    expect((err as ApiError).problem.issues).toHaveLength(1);
  });

  it("handles non-problem errors and network failures", async () => {
    const api = createClient({ getToken: () => null, fetchImpl: fakeFetch(500, undefined) });
    await expect(api.getBusiness("b")).rejects.toMatchObject({ status: 500, problem: { code: "http.500" } });
    const down = createClient({ getToken: () => null, fetchImpl: vi.fn(async () => { throw new TypeError("offline"); }) });
    await expect(down.getBusiness("b")).rejects.toBeInstanceOf(NetworkError);
  });

  it("returns undefined for 204", async () => {
    const api = createClient({ getToken: () => "t", fetchImpl: vi.fn(async () => new Response(null, { status: 204 })) });
    await expect(api.deleteMe()).resolves.toBeUndefined();
  });
});

describe("missing field names", () => {
  it("names every required path", async () => {
    const { fieldKey } = await import("../fields");
    for (const p of ["/founder/alias", "/idea", "/founder/location", "/money/savings", "/founder/hours_per_day", "/products/0",
      "/products/0/price", "/products/1/inputs/0", "/products/0/prep_minutes", "/plan/daily_units", "/plan/open_days_per_month",
      "/plan/one_time_costs/0", "/plan/fixed_costs/0", "/money/loan_need"]) {
      expect(fieldKey(p), p).not.toBeNull();
    }
    expect(fieldKey("/products/1/inputs/0")).toBe("fields.inputs");
  });
});

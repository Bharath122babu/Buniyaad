// The office feed: what one poll asks the server and keeps, and the polling hook's timing (never
// two polls at once, slower while hidden, stops on unmount, `refresh` polls now).
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, renderHook, waitFor } from "@testing-library/react";

import { runtimeApi, type LiveAgent, type Run, type RunEvent, type RunSummary } from "../../lib/api/runtime";
import { useSession } from "../../lib/session";
import { installFetch, Status, type Call } from "../../test/fetchMock";
import { code, codeWaiting, replay, summary } from "./__fixtures__/fixtures";
import { ApiError } from "../../lib/api/client";
import { EMPTY_FEED, MAX_RUNS, RUN_LIMIT, backoffMs, mergeRunList, pollOnce, useOfficeFeed, type FeedData } from "./state/feed";

const done = summary(code.run);
const waiting = replay(code, code.events.find((e) => e.kind === "approval_requested")!.seq);

/** Routes for a server whose runs are given by `runs` (mutable), each with its detail and events, and `live` as its GET /v1/agents/live. */
function server(runs: { summary: RunSummary; run: Run; events: RunEvent[] }[], live: LiveAgent[] = []) {
  return installFetch([
    ["GET /v1/runs", () => runs.map((r) => r.summary)],
    ["GET /v1/agents/live", () => live],
    [/^GET \/v1\/runs\/[^/]+\/events/, (c: Call) => {
      const id = decodeURIComponent(c.path.split("/")[3]!);
      const after = Number(new URL(c.url, "http://x").searchParams.get("after"));
      return runs.find((r) => r.run.run_id === id)!.events.filter((e) => e.seq > after);
    }],
    [/^GET \/v1\/runs\/[^/]+$/, (c: Call) => runs.find((r) => r.run.run_id === decodeURIComponent(c.path.split("/")[3]!))!.run],
  ]);
}

beforeEach(() => useSession.setState({ token: "t", businessId: "b_1", founderId: "f_1" }));
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

describe("one poll", () => {
  it("first poll: a finished run is all history (its record, no events); an unfinished one is followed and its history is what it has so far", async () => {
    const wid = "run_live";
    const live = { summary: { ...summary(waiting.run), run_id: wid, status: "input_required" as const }, run: { ...waiting.run, run_id: wid }, events: waiting.events };
    const net = server([{ summary: done, run: code.run, events: code.events }, live]);
    const d = await pollOnce(runtimeApi, EMPTY_FEED, true);
    expect(d.loaded).toBe(true);
    expect(d.history).toEqual({ [code.run.run_id]: "all", [wid]: waiting.events.at(-1)!.seq });
    expect(d.done).toEqual({ [code.run.run_id]: true });
    expect(Object.keys(d.details).sort()).toEqual([code.run.run_id, wid].sort());
    expect(net.calls.filter((c) => c.path.endsWith("/events")).map((c) => c.path)).toEqual([`/v1/runs/${wid}/events`]);
    expect(d.events[wid]!.events).toHaveLength(waiting.events.length);
    expect(d.catchUp).toEqual({});
    // Every call carries the session header.
    expect(net.calls.every((c) => c.headers.Authorization === "Bearer t")).toBe(true);
  });

  it("next polls read events after the last seq, re-read a run whose status changed, and stop at run_finished", async () => {
    const rec: { summary: RunSummary; run: Run; events: RunEvent[] } = { summary: { ...summary(waiting.run), status: "input_required" }, run: waiting.run, events: waiting.events };
    const net = server([rec]);
    let d = await pollOnce(runtimeApi, EMPTY_FEED, false); // a run first seen after the office opened: all live
    expect(d.history).toEqual({});
    const last = d.events[code.run.run_id]!.lastSeq;
    // The server moves on: the run finishes.
    rec.summary = done;
    rec.run = code.run;
    rec.events = code.events;
    const before = net.calls.length;
    d = await pollOnce(runtimeApi, d, false);
    const calls = net.calls.slice(before).map((c) => c.url);
    expect(calls).toEqual(expect.arrayContaining([`/v1/runs/${code.run.run_id}`, `/v1/runs/${code.run.run_id}/events?after=${last}&limit=500`]));
    expect(d.events[code.run.run_id]!.events).toHaveLength(code.events.length);
    expect(d.done[code.run.run_id]).toBe(true);
    expect(d.details[code.run.run_id]!.status).toBe("completed");
    // Finished and complete: only the list is read from now on, and nothing changed.
    const n = net.calls.length;
    const again = await pollOnce(runtimeApi, d, false);
    expect(net.calls.slice(n).map((c) => c.path)).toEqual(["/v1/runs", "/v1/agents/live"]);
    expect(again).toBe(d);
  });

  it("a run that cannot be read now is marked as an error and read again next time; a failed list throws", async () => {
    const id = codeWaiting.run.run_id;
    let fail = true;
    installFetch([
      ["GET /v1/runs", [summary(codeWaiting.run)]],
      ["GET /v1/agents/live", []],
      [/^GET \/v1\/runs\/[^/]+\/events/, () => (fail ? new Status(500, { detail: "down" }) : codeWaiting.events)],
      [/^GET \/v1\/runs\/[^/]+$/, codeWaiting.run],
    ]);
    const first = await pollOnce(runtimeApi, EMPTY_FEED, true);
    expect(first.error).toBe(true);
    expect(first.catchUp).toEqual({ [id]: true }); // its history waits for its events
    expect(first.history[id]).toBeUndefined();
    fail = false;
    const second = await pollOnce(runtimeApi, first, false);
    expect(second.error).toBe(false);
    expect(second.history[id]).toBe(codeWaiting.events.at(-1)!.seq);
    installFetch([["GET /v1/runs", new Status(503, { detail: "no" })]]);
    await expect(pollOnce(runtimeApi, second, false)).rejects.toThrow();
  });

  it("reads every copy of every agent (GET /v1/agents/live) each poll, kept only when it changed", async () => {
    const row: LiveAgent = { agent: "Backend Builder", copy: 1, status: "working", run_id: null, task_id: null, goal: null, last_line: "", temp: true, pinned: false, queued: 0 };
    const rows = [row];
    server([{ summary: done, run: code.run, events: code.events }], rows);
    const d = await pollOnce(runtimeApi, EMPTY_FEED, true);
    expect(d.live).toEqual([row]);
    const again = await pollOnce(runtimeApi, d, false);
    expect(again).toBe(d);
    rows.push({ ...row, copy: 2 });
    expect((await pollOnce(runtimeApi, again, false)).live).toHaveLength(2);
  });

  it("back after being cut off: the live state and the events after the last seq are read, and what happened meanwhile is history (no walks replayed)", async () => {
    const rec: { summary: RunSummary; run: Run; events: RunEvent[] } = { summary: { ...summary(waiting.run), status: "input_required" }, run: waiting.run, events: waiting.events };
    const net = server([rec]);
    const d = await pollOnce(runtimeApi, EMPTY_FEED, false); // seen live
    const last = d.events[code.run.run_id]!.lastSeq;
    expect(d.history).toEqual({});
    // Offline for a while; meanwhile the run went on and a new one finished.
    const other = { ...code.run, run_id: "run_other", created_at: "2026-12-29T23:00:00Z" };
    rec.events = code.events.slice(0, code.events.length - 5);
    const offline: FeedData = { ...d, error: true, offline: true, attempt: 3 };
    const before = net.calls.length;
    const after = await pollOnce(
      { ...runtimeApi, runs: async () => [rec.summary, summary(other)], run: async (id: string) => (id === "run_other" ? other : rec.run), runEvents: runtimeApi.runEvents, liveAgents: runtimeApi.liveAgents },
      offline,
      false,
      true,
    );
    expect(after).toMatchObject({ offline: false, attempt: 0, error: false });
    // Its events are read from where it was, not from 0, and everything that came is history.
    expect(net.calls.slice(before).map((c) => c.url)).toContain(`/v1/runs/${code.run.run_id}/events?after=${last}&limit=500`);
    expect(after.history[code.run.run_id]).toBe(rec.events.at(-1)!.seq);
    expect(after.history.run_other).toBe("all");
    expect(net.calls.slice(before).some((c) => c.path === "/v1/agents/live")).toBe(true);
  });

  it("waits longer after each failed try while offline: doubling from the retry wait to at most 30 s, with up to 20% jitter", () => {
    expect([1, 2, 3, 4, 5, 6, 9].map((n) => backoffMs(n, 3000, 30_000, () => 0))).toEqual([3000, 6000, 12000, 24000, 30000, 30000, 30000]);
    expect(backoffMs(1, 3000, 30_000, () => 0.999)).toBe(Math.round(3000 * 1.1998));
    expect(backoffMs(1, 3000, 30_000, () => 0.5)).toBe(3300);
  });

  it("keeps runs that dropped off the server's list, newest first, at most 50", () => {
    const mk = (i: number): RunSummary => ({ ...done, run_id: `r${i}`, created_at: `2026-12-29T10:${String(i).padStart(2, "0")}:00Z` });
    const merged = mergeRunList(Array.from({ length: 45 }, (_, i) => mk(i)), [mk(50), mk(51), { ...mk(3), status: "failed" }]);
    expect(merged).toHaveLength(47);
    expect(merged[0]!.run_id).toBe("r51");
    expect(merged.find((r) => r.run_id === "r3")!.status).toBe("failed");
    expect(mergeRunList([], Array.from({ length: 60 }, (_, i) => mk(i)))).toHaveLength(50);
  });
});

describe("long visits", () => {
  const at = (i: number) => `2026-12-29T${String(10 + Math.floor(i / 60)).padStart(2, "0")}:${String(i % 60).padStart(2, "0")}:00Z`;
  const finished = (i: number): RunSummary => ({ ...done, run_id: `r${i}`, created_at: at(i) });
  /** A server of runs r0, r1, …: `status` per run (completed unless set), the newest RUN_LIMIT listed. */
  function fake() {
    const status: Record<string, Run["status"]> = {};
    let count = 0;
    const gone = new Set<string>();
    const reads: string[] = [];
    const summaryOf = (i: number): RunSummary => ({ ...finished(i), status: status[`r${i}`] ?? "completed" });
    const api = {
      runs: vi.fn(async (limit: number) => Array.from({ length: count }, (_, i) => summaryOf(i)).reverse().slice(0, limit)),
      run: vi.fn(async (id: string) => {
        reads.push(id);
        if (gone.has(id)) throw new ApiError(404, { code: "not_found", status: 404, detail: "no such run" } as never);
        const i = Number(id.slice(1));
        return { ...code.run, run_id: id, created_at: at(i), status: summaryOf(i).status, finished_at: summaryOf(i).status === "completed" ? at(i) : null } as Run;
      }),
      runEvents: vi.fn(async (id: string) => {
        reads.push(`${id}/events`);
        return [] as RunEvent[];
      }),
    };
    return {
      api: api as unknown as typeof runtimeApi,
      reads,
      add: (n: number, s?: Run["status"]) => {
        for (let k = 0; k < n; k++) {
          if (s) status[`r${count}`] = s;
          count += 1;
        }
      },
      finish: (id: string) => {
        status[id] = "completed";
      },
      remove: (id: string) => gone.add(id),
    };
  }

  it("a run still going after newer ones pushed it off the server's list is still read, until it finishes", async () => {
    const f = fake();
    f.add(1, "working");
    let d = await pollOnce(f.api, EMPTY_FEED, true);
    expect(d.catchUp).toEqual({});
    expect(d.history).toEqual({ r0: 0 });
    f.add(RUN_LIMIT); // twenty newer runs, all finished: r0 is no longer listed
    d = await pollOnce(f.api, d, false);
    expect(d.runs).toHaveLength(RUN_LIMIT + 1);
    f.reads.length = 0;
    d = await pollOnce(f.api, d, false);
    expect(f.reads).toEqual(expect.arrayContaining(["r0", "r0/events"]));
    expect(d.runs.find((r) => r.run_id === "r0")!.status).toBe("working");
    // It finishes: its listed status follows its record, its log is complete, and it is left alone.
    f.finish("r0");
    d = await pollOnce(f.api, d, false);
    expect(d.runs.find((r) => r.run_id === "r0")).toMatchObject({ status: "completed", finished_at: at(0) });
    d = await pollOnce(f.api, d, false);
    expect(d.done.r0).toBe(true);
    f.reads.length = 0;
    const again = await pollOnce(f.api, d, false);
    expect(f.reads.filter((r) => r.startsWith("r0"))).toEqual([]);
    expect(again).toBe(d);
  });

  it("a followed run the server no longer has is left alone, without an error", async () => {
    const f = fake();
    f.add(1, "working");
    let d = await pollOnce(f.api, EMPTY_FEED, true);
    f.add(RUN_LIMIT);
    d = await pollOnce(f.api, d, false);
    f.remove("r0");
    d = await pollOnce(f.api, d, false);
    expect(d.error).toBe(false);
    expect(d.done.r0).toBe(true);
    f.reads.length = 0;
    await pollOnce(f.api, d, false);
    expect(f.reads.filter((r) => r.startsWith("r0"))).toEqual([]);
  });

  it("forgets the records, events and marks of runs that fell out of the last MAX_RUNS", async () => {
    const f = fake();
    f.add(1, "working");
    let d = await pollOnce(f.api, EMPTY_FEED, true);
    expect(Object.keys(d.details)).toEqual(["r0"]);
    // r0 is still going when MAX_RUNS newer runs come in, RUN_LIMIT at a time.
    for (let k = 0; k < MAX_RUNS / RUN_LIMIT + 1; k++) {
      f.add(RUN_LIMIT);
      d = await pollOnce(f.api, d, false);
    }
    const held = new Set(d.runs.map((r) => r.run_id));
    expect(held.size).toBe(MAX_RUNS);
    expect(held.has("r0")).toBe(false);
    for (const rec of [d.details, d.events, d.done, d.history, d.catchUp]) {
      expect(Object.keys(rec).every((id) => held.has(id))).toBe(true);
      expect(rec).not.toHaveProperty("r0");
    }
    expect(Object.keys(d.details).length).toBeLessThanOrEqual(MAX_RUNS);
  });
});

describe("useOfficeFeed", () => {
  function fakeApi(delayMs = 15) {
    let inFlight = 0;
    let maxInFlight = 0;
    const calls: string[] = [];
    const slow = <T,>(v: T, what: string) =>
      new Promise<T>((resolve) => {
        inFlight += 1;
        maxInFlight = Math.max(maxInFlight, inFlight);
        calls.push(what);
        setTimeout(() => {
          inFlight -= 1;
          resolve(v);
        }, delayMs);
      });
    const api = {
      runs: vi.fn(() => slow<RunSummary[]>([], "runs")),
      run: vi.fn(() => slow(code.run, "run")),
      runEvents: vi.fn(() => slow<RunEvent[]>([], "events")),
    };
    return { api: api as unknown as typeof runtimeApi, calls, max: () => maxInFlight };
  }

  it("polls again and again, never two at once, and stops when unmounted", async () => {
    const f = fakeApi();
    const { result, unmount } = renderHook(() => useOfficeFeed({ enabled: true, api: f.api, fastMs: 5, hiddenMs: 1000, retryMs: 5 }));
    await waitFor(() => expect(f.calls.length).toBeGreaterThanOrEqual(4));
    expect(result.current.data.loaded).toBe(true);
    // Calls during refreshes while one is in flight do not start a second poll.
    act(() => {
      result.current.refresh();
      result.current.refresh();
    });
    await new Promise((r) => setTimeout(r, 60));
    expect(f.max()).toBe(1);
    unmount();
    const n = f.calls.length;
    await new Promise((r) => setTimeout(r, 80));
    expect(f.calls.length).toBeLessThanOrEqual(n + 1); // at most the one already in flight
  });

  it("waits the slow interval while the tab is hidden, and polls at once when it is shown again", async () => {
    const f = fakeApi(1);
    const vis = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    const { unmount } = renderHook(() => useOfficeFeed({ enabled: true, api: f.api, fastMs: 5, hiddenMs: 10_000, retryMs: 5 }));
    await waitFor(() => expect(f.calls).toContain("runs"));
    await new Promise((r) => setTimeout(r, 80));
    expect(f.calls.filter((c) => c === "runs")).toHaveLength(1);
    vis.mockReturnValue("visible");
    act(() => void document.dispatchEvent(new Event("visibilitychange")));
    await waitFor(() => expect(f.calls.filter((c) => c === "runs").length).toBeGreaterThanOrEqual(2));
    unmount();
    vis.mockRestore();
  });

  it("goes offline when the list cannot be read, tries again with a growing wait, and is back (attempt 0) on the next answer", async () => {
    // Measure scheduled delays independently of OS load.
    vi.useFakeTimers();
    let down = true;
    const tries: number[] = [];
    const api = {
      runs: vi.fn(async () => {
        tries.push(Date.now());
        if (down) throw new Error("network");
        return [] as RunSummary[];
      }),
      run: vi.fn(async () => code.run),
      runEvents: vi.fn(async () => [] as RunEvent[]),
      liveAgents: vi.fn(async () => [] as LiveAgent[]),
    };
    const { result, unmount } = renderHook(() => useOfficeFeed({ enabled: true, api: api as unknown as typeof runtimeApi, fastMs: 5, hiddenMs: 1000, retryMs: 10 }));
    await act(async () => { await vi.advanceTimersByTimeAsync(37); });
    expect(result.current.data.attempt).toBe(3);
    expect(result.current.data).toMatchObject({ offline: true, error: true });
    // Each wait is longer than the one before (10, 20, 40 ms ... with jitter).
    const gaps = tries.slice(1).map((t, i) => t - tries[i]!);
    expect(gaps[1]!).toBeGreaterThan(gaps[0]! * 1.3);
    down = false;
    await act(async () => { await vi.advanceTimersByTimeAsync(50); });
    expect(result.current.data.offline).toBe(false);
    expect(result.current.data.attempt).toBe(0);
    expect(api.liveAgents).toHaveBeenCalled();
    unmount();
  });

  it("does nothing while disabled", async () => {
    const f = fakeApi(1);
    const { result } = renderHook(() => useOfficeFeed({ enabled: false, api: f.api }));
    await new Promise((r) => setTimeout(r, 30));
    expect(f.calls).toEqual([]);
    expect(result.current.data).toBe(EMPTY_FEED satisfies FeedData);
  });
});

// The office's live feed of runs: GET /v1/runs about every 2 s while the tab is shown (10 s while
// hidden), each listed run's record, and the events of every run that is not finished, read from
// the last seq seen. Polls never overlap; a finished run is read once more and then left alone.
// The first read marks what had already happened ("history"), so the office does not replay old
// walks: a run already finished is "all" history, an unfinished one is history up to its last seq.
// Each poll also reads GET /v1/agents/live (every copy of every agent: goal boards, pauses, pins and the
// temporary copies). When the list cannot be read (the server or the network is gone) the feed is
// offline: it tries again with a growing wait (backoff with jitter, up to RECONNECT_MAX_MS) and the
// office shows "reconnecting". The first poll that gets through reads the live state and every run's
// events after the last seq it had, and marks all of it history, so nothing that happened while she
// was cut off is walked out again (docs/V1_01_PLAN.md section 12).
import { useEffect, useRef, useState } from "react";

import { ApiError } from "../../../lib/api/client";
import { isRunFinished, type LiveAgent, type Run, type RunSummary, type RuntimeApi } from "../../../lib/api/runtime";
import { INITIAL_RUN_EVENTS, appendRunEvents, type RunEventsState } from "../../workbench/polling";

export const FEED_MS = 2000;
export const FEED_HIDDEN_MS = 10_000;
export const FEED_RETRY_MS = 3000;
/** The longest wait between two tries while offline. */
export const RECONNECT_MAX_MS = 30_000;
/** Runs asked for per poll (the newest). */
export const RUN_LIMIT = 20;
/** Runs kept (older ones stay in the inbox after they drop off the server's list). */
export const MAX_RUNS = 50;
export const EVENT_PAGE = 500;
export const MAX_PAGES = 10;
/** Events kept per run (the newest). */
export const MAX_EVENTS = 2000;

export interface FeedData {
  /** The first poll has answered. */
  loaded: boolean;
  /** The last poll, or part of it, failed (it is retried). */
  error: boolean;
  /** The run list itself could not be read: the office is reconnecting. */
  offline: boolean;
  /** Tries that failed in a row (0 while connected). */
  attempt: number;
  /** GET /v1/agents/live, as of the last poll that read it. */
  live: LiveAgent[];
  /** Newest first. */
  runs: RunSummary[];
  details: Record<string, Run>;
  events: Record<string, RunEventsState>;
  /** Runs whose event log is complete: no more reads. */
  done: Record<string, true>;
  history: Record<string, number | "all">;
  /** Unfinished at the first poll, and their events not read yet: their history is still open. */
  catchUp: Record<string, true>;
}

export const EMPTY_FEED: FeedData = { loaded: false, error: false, offline: false, attempt: 0, live: [], runs: [], details: {}, events: {}, done: {}, history: {}, catchUp: {} };

type FeedApi = Pick<RuntimeApi, "runs" | "run" | "runEvents"> & Partial<Pick<RuntimeApi, "liveAgents">>;

/** The wait before try number `attempt` (1, 2, ...) while offline: doubling from `base`, at most `max`, with up to 20% jitter. */
export function backoffMs(attempt: number, base = FEED_RETRY_MS, max = RECONNECT_MAX_MS, random: () => number = Math.random): number {
  const plain = Math.min(max, base * 2 ** Math.max(0, attempt - 1));
  return Math.round(plain * (1 + 0.2 * random()));
}

const byNewest = (a: RunSummary, b: RunSummary) => (a.created_at < b.created_at ? 1 : a.created_at > b.created_at ? -1 : a.run_id < b.run_id ? 1 : -1);

/** The runs seen so far updated with a new list: newest first, at most `max`. */
export function mergeRunList(prev: readonly RunSummary[], list: readonly RunSummary[], max = MAX_RUNS): RunSummary[] {
  const map = new Map(prev.map((r) => [r.run_id, r]));
  for (const r of list) map.set(r.run_id, r);
  return [...map.values()].sort(byNewest).slice(0, max);
}

const same = (a: unknown, b: unknown) => a === b || JSON.stringify(a) === JSON.stringify(b);

/** The entries of a record whose key is in `keep`: the same object when none is dropped. */
function only<V>(rec: Record<string, V>, keep: ReadonlySet<string>): Record<string, V> {
  const keys = Object.keys(rec);
  if (keys.every((k) => keep.has(k))) return rec;
  const out: Record<string, V> = {};
  for (const k of keys) if (keep.has(k)) out[k] = rec[k]!;
  return out;
}

/**
 * One poll. Returns `data` itself when nothing changed, so React renders nothing new. Throws only
 * when the list itself cannot be read; a run that cannot be read now is tried again next time.
 *
 * Besides the newest RUN_LIMIT runs the server lists, every run the office already holds whose
 * events are not complete is read too (at most MAX_RUNS - RUN_LIMIT of them, as the office holds
 * MAX_RUNS), so a run pushed off the list by newer ones still finishes on screen; its listed status
 * is updated from its record. One the server no longer has (404) is left alone. Records, events and
 * marks of runs the office no longer holds are dropped.
 */
export async function pollOnce(api: FeedApi, data: FeedData, first: boolean, resume = false): Promise<FeedData> {
  const list = await api.runs(RUN_LIMIT);
  const merged = mergeRunList(data.runs, list);
  const details = { ...data.details };
  const events = { ...data.events };
  const done = { ...data.done };
  const history = { ...data.history };
  const catchUp = { ...data.catchUp };
  let failed = false;
  let changed = false;
  if (data.offline) changed = true;
  if (first) {
    for (const r of list) {
      if (isRunFinished(r.status)) {
        history[r.run_id] = "all";
        done[r.run_id] = true;
      } else catchUp[r.run_id] = true;
    }
    changed = true;
  } else if (resume) {
    // Back after being cut off: what happened meanwhile is history, like everything at the first poll.
    const held = new Set(data.runs.map((r) => r.run_id));
    for (const r of [...list, ...merged.filter((m) => !done[m.run_id])]) {
      if (!held.has(r.run_id) && isRunFinished(r.status)) {
        history[r.run_id] = "all";
        done[r.run_id] = true;
      } else if (!done[r.run_id]) catchUp[r.run_id] = true;
    }
    changed = true;
  }
  let live = data.live;
  if (api.liveAgents) {
    try {
      const rows = await api.liveAgents();
      if (!same(rows, data.live)) {
        live = rows;
        changed = true;
      }
    } catch {
      failed = true;
    }
  }
  const listed = new Set(list.map((r) => r.run_id));
  const followed = merged.filter((r) => !listed.has(r.run_id) && !done[r.run_id]);

  await Promise.all(
    [...list, ...followed].map(async (r) => {
      try {
        const prev = details[r.run_id];
        if (!prev || prev.status !== r.status || !isRunFinished(r.status)) {
          const d = await api.run(r.run_id);
          if (!prev || !same(prev, d)) {
            details[r.run_id] = d;
            changed = true;
          }
        }
        if (done[r.run_id]) return;
        const finishedBefore = isRunFinished(details[r.run_id]?.status);
        let st: RunEventsState = events[r.run_id] ?? INITIAL_RUN_EVENTS;
        const start = st;
        for (let page = 0; page < MAX_PAGES; page++) {
          const batch = await api.runEvents(r.run_id, st.lastSeq, undefined, EVENT_PAGE);
          st = appendRunEvents(st, batch, MAX_EVENTS);
          if (batch.length < EVENT_PAGE) break;
        }
        if (st !== start) {
          events[r.run_id] = st;
          changed = true;
        }
        if (catchUp[r.run_id]) {
          history[r.run_id] = st.lastSeq;
          delete catchUp[r.run_id];
          changed = true;
        }
        // Complete once run_finished is in, or the run was finished and nothing new came.
        if (st.finished || (finishedBefore && st === start)) {
          done[r.run_id] = true;
          changed = true;
        }
      } catch (e) {
        if (e instanceof ApiError && e.status === 404 && !listed.has(r.run_id)) {
          done[r.run_id] = true;
          changed = true;
        } else failed = true;
      }
    }),
  );
  // A followed run is no longer listed: its status in the list comes from its own record.
  const runs = merged.map((r) => {
    const d = details[r.run_id];
    return !listed.has(r.run_id) && d && (d.status !== r.status || d.finished_at !== r.finished_at) ? { ...r, status: d.status, finished_at: d.finished_at } : r;
  });
  const held = new Set(runs.map((r) => r.run_id));
  const kept = { details: only(details, held), events: only(events, held), done: only(done, held), history: only(history, held), catchUp: only(catchUp, held) };
  if (!data.loaded || !same(runs, data.runs) || failed !== data.error) changed = true;
  if (kept.details !== details || kept.events !== events || kept.done !== done || kept.history !== history || kept.catchUp !== catchUp) changed = true;
  if (!changed) return data;
  return { loaded: true, error: failed, offline: false, attempt: 0, live, runs, ...kept };
}

const hidden = () => typeof document !== "undefined" && document.visibilityState === "hidden";

export interface FeedOptions {
  enabled: boolean;
  api: FeedApi;
  fastMs?: number;
  hiddenMs?: number;
  retryMs?: number;
}

/** Follow the runs while `enabled`. `refresh()` polls now (or right after the poll in flight), also while offline. */
export function useOfficeFeed({ enabled, api, fastMs = FEED_MS, hiddenMs = FEED_HIDDEN_MS, retryMs = FEED_RETRY_MS }: FeedOptions) {
  const [data, setData] = useState<FeedData>(EMPTY_FEED);
  const refreshRef = useRef<() => void>(() => undefined);
  const apiRef = useRef(api);
  useEffect(() => {
    apiRef.current = api;
  });

  useEffect(() => {
    if (!enabled) return;
    let stopped = false;
    let inFlight = false;
    let again = false;
    let first = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let current = EMPTY_FEED;
    const later = (ms: number) => {
      timer = setTimeout(() => void tick(), ms);
    };

    async function tick() {
      timer = undefined;
      inFlight = true;
      again = false;
      try {
        const next = await pollOnce(apiRef.current, current, first, current.offline);
        if (stopped) return;
        first = false;
        current = next;
        setData(next);
        later(again ? 0 : hidden() ? hiddenMs : fastMs);
      } catch {
        if (stopped) return;
        // The list could not be read: offline, and the next try waits longer each time.
        current = { ...current, error: true, offline: true, attempt: current.attempt + 1 };
        setData(current);
        later(backoffMs(current.attempt, retryMs));
      } finally {
        inFlight = false;
      }
    }

    refreshRef.current = () => {
      if (stopped) return;
      if (inFlight) again = true;
      else if (timer !== undefined) {
        clearTimeout(timer);
        void tick();
      }
    };
    const onVisibility = () => {
      if (!hidden()) refreshRef.current();
    };
    document.addEventListener("visibilitychange", onVisibility);
    void tick();
    return () => {
      stopped = true;
      refreshRef.current = () => undefined;
      document.removeEventListener("visibilitychange", onVisibility);
      clearTimeout(timer);
    };
  }, [enabled, fastMs, hiddenMs, retryMs]);

  return { data, refresh: () => refreshRef.current() };
}

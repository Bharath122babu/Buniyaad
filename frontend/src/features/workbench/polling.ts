// The Workbench's three live feeds: a run's event log, the desktop agent's latest screenshot and a
// terminal session's output. Each one polls with the session header (EventSource cannot send it),
// never overlaps two requests, asks only for what is new, and stops when nothing more can come.
import { useEffect, useRef, useState } from "react";

import { ApiError } from "../../lib/api/client";
import { isRunFinished, runtimeApi, type RunEvent, type RunStatus } from "../../lib/api/runtime";

const hidden = () => typeof document !== "undefined" && document.visibilityState === "hidden";

// ---- run events ------------------------------------------------------------------------------

export const RUN_POLL_MS = 1000;
export const RUN_SLOW_MS = 5000;
export const RUN_RETRY_MS = 3000;
/** The timeline keeps at most this many rows in the DOM; also the page size asked of the server. */
export const MAX_RUN_EVENTS = 500;

/**
 * The wait before the next events poll, or null to stop: every second while the run works, every
 * 5 s while it waits for her (or the tab is hidden), and no more polls once it has finished.
 */
export function runPollDelay(status: RunStatus | undefined, isHidden: boolean): number | null {
  if (isRunFinished(status)) return null;
  return status === "input_required" || isHidden ? RUN_SLOW_MS : RUN_POLL_MS;
}

export interface RunEventsState {
  events: RunEvent[];
  /** How many events arrived in all, including those dropped from the front of the list. */
  total: number;
  lastSeq: number;
  finished: boolean;
  error: boolean;
}

export const INITIAL_RUN_EVENTS: RunEventsState = { events: [], total: 0, lastSeq: 0, finished: false, error: false };

/**
 * Append a batch: drop anything already seen, keep seq order, keep only the newest `cap`. Existing
 * event objects are reused, so memoised rows do not render again.
 */
export function appendRunEvents(state: RunEventsState, batch: RunEvent[], cap = MAX_RUN_EVENTS): RunEventsState {
  const fresh = batch.filter((e) => e.seq > state.lastSeq).sort((a, b) => a.seq - b.seq);
  if (fresh.length === 0) return state.error ? { ...state, error: false } : state;
  const joined = state.events.concat(fresh);
  return {
    events: joined.length > cap ? joined.slice(joined.length - cap) : joined,
    total: state.total + fresh.length,
    lastSeq: fresh[fresh.length - 1]!.seq,
    finished: state.finished || fresh.some((e) => e.kind === "run_finished"),
    error: false,
  };
}

/**
 * Follow a run's events. `status` is the run's own status (from GET /v1/runs/{id}); `onBatch` runs
 * once per poll that brought new events, so the page can read the run and its approvals again.
 */
export function useRunEvents(runId: string, { status, onBatch }: { status: RunStatus | undefined; onBatch?: (batch: RunEvent[]) => void }) {
  const [state, setState] = useState<RunEventsState>(INITIAL_RUN_EVENTS);
  const statusRef = useRef(status);
  const onBatchRef = useRef(onBatch);
  const retimeRef = useRef<(ms: number) => void>(() => undefined);
  useEffect(() => {
    statusRef.current = status;
    onBatchRef.current = onBatch;
  });

  // The first poll waits for the run's own status, so a finished run is read once and not polled.
  const known = status !== undefined;

  useEffect(() => {
    setState(INITIAL_RUN_EVENTS);
    if (!known) return;
    let stopped = false;
    let inFlight = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let after = 0;
    const ctl = new AbortController();
    const later = (ms: number) => {
      timer = setTimeout(poll, ms);
    };
    const finish = () => {
      stopped = true;
      setState((s) => (s.finished ? s : { ...s, finished: true }));
    };

    async function poll() {
      timer = undefined;
      inFlight = true;
      try {
        const batch = await runtimeApi.runEvents(runId, after, ctl.signal, MAX_RUN_EVENTS);
        if (stopped) return;
        const fresh = batch.filter((e) => e.seq > after);
        if (fresh.length > 0) {
          after = Math.max(...fresh.map((e) => e.seq));
          setState((s) => appendRunEvents(s, fresh));
          onBatchRef.current?.(fresh);
          if (fresh.some((e) => e.kind === "run_finished")) return finish();
          // A full page, or a run that has finished: read on at once until nothing new is left.
          if (fresh.length >= MAX_RUN_EVENTS || isRunFinished(statusRef.current)) return later(0);
        } else {
          setState((s) => (s.error ? { ...s, error: false } : s));
          if (isRunFinished(statusRef.current)) return finish();
        }
        later(runPollDelay(statusRef.current, hidden()) ?? 0);
      } catch {
        if (stopped) return;
        setState((s) => (s.error ? s : { ...s, error: true }));
        later(RUN_RETRY_MS);
      } finally {
        inFlight = false;
      }
    }

    // Only a poll waiting on its timer is moved: never a second one beside one in flight.
    const retime = (ms: number) => {
      if (stopped || inFlight || timer === undefined) return;
      clearTimeout(timer);
      if (ms === 0) void poll();
      else later(ms);
    };
    retimeRef.current = retime;
    const onVisibility = () => retime(hidden() ? RUN_SLOW_MS : 0);
    document.addEventListener("visibilitychange", onVisibility);
    void poll();
    return () => {
      stopped = true;
      retimeRef.current = () => undefined;
      document.removeEventListener("visibilitychange", onVisibility);
      ctl.abort();
      clearTimeout(timer);
    };
  }, [runId, known]);

  // Waiting for her: the next poll moves to the slow wait. Working again, or finished: look now.
  useEffect(() => {
    if (status === undefined) return;
    retimeRef.current(status === "input_required" ? RUN_SLOW_MS : 0);
  }, [status]);

  return state;
}

// ---- desktop screenshot ----------------------------------------------------------------------

export const SHOT_MS = 1000;
export const SHOT_RETRY_MS = 3000;

export type ShotState = "loading" | "ready" | "none" | "error";

const sameBytes = (a: Uint8Array | null, b: Uint8Array | null) => {
  if (a === null || b === null || a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return false;
  return true;
};

/**
 * The latest desktop screenshot as an object URL, read again every second while the tab is shown.
 * The image is fetched as a blob with the session header (an <img src> could not send it). A new
 * picture gets a new object URL and the old one is revoked; the same picture keeps its URL. The
 * last URL is revoked when the screen closes.
 */
export function useScreenshot(enabled: boolean) {
  const [shot, setShot] = useState<{ url: string | null; state: ShotState }>({ url: null, state: "loading" });

  useEffect(() => {
    if (!enabled) return;
    let stopped = false;
    let inFlight = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let url: string | null = null;
    let bytes: Uint8Array | null = null;
    const ctl = new AbortController();
    const drop = () => {
      if (url !== null) URL.revokeObjectURL(url);
      url = null;
      bytes = null;
    };
    const later = (ms: number) => {
      // While the tab is hidden nothing is fetched; showing it again fetches at once.
      if (!hidden()) timer = setTimeout(poll, ms);
    };

    async function poll() {
      timer = undefined;
      inFlight = true;
      try {
        const blob = await runtimeApi.screenshot(ctl.signal);
        if (stopped) return;
        const next = typeof blob.arrayBuffer === "function" ? new Uint8Array(await blob.arrayBuffer()) : null;
        if (stopped) return;
        if (url === null || !sameBytes(bytes, next)) {
          const fresh = URL.createObjectURL(blob);
          drop();
          url = fresh;
          bytes = next;
          setShot({ url: fresh, state: "ready" });
        }
        later(SHOT_MS);
      } catch (err) {
        if (stopped) return;
        if (err instanceof ApiError && err.status === 404) {
          drop();
          setShot({ url: null, state: "none" });
          later(SHOT_MS);
        } else {
          setShot((s) => ({ url: s.url, state: s.url === null ? "error" : s.state }));
          later(SHOT_RETRY_MS);
        }
      } finally {
        inFlight = false;
      }
    }

    const onVisibility = () => {
      if (stopped) return;
      if (hidden()) {
        clearTimeout(timer);
        timer = undefined;
      } else if (!inFlight && timer === undefined) void poll();
    };
    document.addEventListener("visibilitychange", onVisibility);
    void poll();
    return () => {
      stopped = true;
      document.removeEventListener("visibilitychange", onVisibility);
      ctl.abort();
      clearTimeout(timer);
      drop();
    };
  }, [enabled]);

  return enabled ? shot : { url: null, state: "loading" as ShotState };
}

// ---- terminal output -------------------------------------------------------------------------

export const TERM_MS = 1000;
export const TERM_SLOW_MS = 5000;
export const TERM_RETRY_MS = 3000;
/** The output shown is cut to its last this many characters. */
export const MAX_TERMINAL_CHARS = 200_000;

export interface TerminalState {
  text: string;
  trimmed: boolean;
  error: boolean;
  /** No more output can come: the session has ended and a poll brought nothing new. */
  done: boolean;
}

const INITIAL_TERMINAL: TerminalState = { text: "", trimmed: false, error: false, done: false };

/** Append output, keeping only the last `cap` characters. */
export function appendOutput(state: TerminalState, text: string, cap = MAX_TERMINAL_CHARS): TerminalState {
  if (text === "") return state.error ? { ...state, error: false } : state;
  const joined = state.text + text;
  const cut = joined.length > cap;
  return { ...state, text: cut ? joined.slice(joined.length - cap) : joined, trimmed: state.trimmed || cut, error: false };
}

/**
 * Follow one terminal session's output, from its start. Every second while the session is open (5 s
 * while the tab is hidden); once it has ended, polls stop after one that brings nothing new.
 */
export function useTerminalOutput(sessionId: string | null, alive: boolean) {
  const [state, setState] = useState<TerminalState>(INITIAL_TERMINAL);
  const aliveRef = useRef(alive);
  useEffect(() => {
    aliveRef.current = alive;
  });

  useEffect(() => {
    setState(INITIAL_TERMINAL);
    if (sessionId === null) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let after = 0;
    const ctl = new AbortController();

    async function poll() {
      timer = undefined;
      try {
        const out = await runtimeApi.terminalOutput(sessionId!, after, ctl.signal);
        if (stopped) return;
        const moved = out.next !== after || out.text !== "";
        after = out.next;
        setState((s) => appendOutput(s, out.text));
        if (!aliveRef.current && !moved) {
          setState((s) => ({ ...s, done: true }));
          return;
        }
        timer = setTimeout(poll, hidden() ? TERM_SLOW_MS : TERM_MS);
      } catch {
        if (stopped) return;
        setState((s) => (s.error ? s : { ...s, error: true }));
        timer = setTimeout(poll, TERM_RETRY_MS);
      }
    }

    void poll();
    return () => {
      stopped = true;
      ctl.abort();
      clearTimeout(timer);
    };
  }, [sessionId]);

  return state;
}

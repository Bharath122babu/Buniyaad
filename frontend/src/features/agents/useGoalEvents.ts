// The live timeline of one goal.
//
// How events arrive: this app authenticates with an `Authorization: Bearer` header, and the
// browser's EventSource cannot send headers, so the goal page polls the contract's fallback
// `GET /v1/agents/goals/{id}/events.json?after=<last seq>`, with the same header as every other
// call. Each poll asks only for events after the last one seen, so nothing is fetched twice; polls
// never overlap (the next one is scheduled only after the previous one ends); polling stops for
// good once a `goal_finished` event arrives, or once the goal itself is finished and a poll brings
// nothing new.
//
// How often: every second while the goal runs; every 5 s while it waits for the founder (which can
// be hours) or while the tab is hidden. When it starts running again, or the tab is shown again,
// the next poll goes out at once rather than at the end of the slow wait.
import { useEffect, useRef, useState } from "react";

import { agentsApi, type GoalEvent } from "../../lib/api/agents";

export const POLL_MS = 1000;
export const SLOW_POLL_MS = 5000;
export const RETRY_MS = 3000;

/** The wait before the next poll: slow while the goal waits for the founder or the tab is hidden. */
export const pollDelay = (slow: boolean, hidden: boolean) => (slow || hidden ? SLOW_POLL_MS : POLL_MS);
/** The timeline keeps at most this many rows in the DOM. */
export const MAX_EVENTS = 300;

export interface EventsState {
  events: GoalEvent[];
  /** How many events arrived in all, including those dropped from the front of the list. */
  total: number;
  lastSeq: number;
  finished: boolean;
  error: boolean;
}

export const INITIAL_EVENTS: EventsState = { events: [], total: 0, lastSeq: 0, finished: false, error: false };

/**
 * Append a batch: drop anything already seen (seq not above lastSeq), keep seq order, and keep only
 * the newest `cap` events. Existing event objects are reused, so memoised rows do not re-render.
 */
export function appendEvents(state: EventsState, batch: GoalEvent[], cap = MAX_EVENTS): EventsState {
  const fresh = batch.filter((e) => e.seq > state.lastSeq).sort((a, b) => a.seq - b.seq);
  if (fresh.length === 0) return state.error ? { ...state, error: false } : state;
  const joined = state.events.concat(fresh);
  return {
    events: joined.length > cap ? joined.slice(joined.length - cap) : joined,
    total: state.total + fresh.length,
    lastSeq: fresh[fresh.length - 1]!.seq,
    finished: state.finished || fresh.some((e) => e.kind === "goal_finished"),
    error: false,
  };
}

/**
 * Follow a goal's events. `onBatch` runs once per poll that brought new events (to refresh the goal);
 * `goalFinished` is the goal's own status, used to stop if the server never sends goal_finished;
 * `slow` (the goal waits for the founder) stretches the wait between polls.
 */
export function useGoalEvents(
  goalId: string,
  { goalFinished, slow = false, onBatch }: { goalFinished: boolean; slow?: boolean; onBatch?: (batch: GoalEvent[]) => void },
) {
  const [state, setState] = useState<EventsState>(INITIAL_EVENTS);
  const onBatchRef = useRef(onBatch);
  const goalFinishedRef = useRef(goalFinished);
  const slowRef = useRef(slow);
  /** Move the next poll to `ms` from now (0: now), if a poll is only waiting for its timer; set by the polling effect. */
  const retimeRef = useRef<(ms: number) => void>(() => undefined);
  useEffect(() => {
    onBatchRef.current = onBatch;
    goalFinishedRef.current = goalFinished;
    slowRef.current = slow;
  });

  useEffect(() => {
    let stopped = false;
    let inFlight = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let after = 0;
    const ctl = new AbortController();
    setState(INITIAL_EVENTS);
    const later = (ms: number) => {
      timer = setTimeout(poll, ms);
    };
    const hidden = () => typeof document !== "undefined" && document.visibilityState === "hidden";

    async function poll() {
      timer = undefined;
      inFlight = true;
      try {
        const batch = await agentsApi.events(goalId, after, ctl.signal);
        if (stopped) return;
        const fresh = batch.filter((e) => e.seq > after);
        if (fresh.length > 0) {
          after = Math.max(...fresh.map((e) => e.seq));
          setState((s) => appendEvents(s, fresh));
          onBatchRef.current?.(fresh);
          if (fresh.some((e) => e.kind === "goal_finished")) return;
        } else {
          setState((s) => (s.error ? { ...s, error: false } : s));
          if (goalFinishedRef.current) {
            setState((s) => (s.finished ? s : { ...s, finished: true }));
            return;
          }
        }
        later(pollDelay(slowRef.current, hidden()));
      } catch {
        if (stopped) return;
        setState((s) => (s.error ? s : { ...s, error: true }));
        later(RETRY_MS);
      } finally {
        inFlight = false;
      }
    }

    // Only a poll waiting on its timer is moved: never a second one beside one in flight, and never
    // one after polling has stopped for good.
    const retime = (ms: number) => {
      if (stopped || inFlight || timer === undefined) return;
      clearTimeout(timer);
      if (ms === 0) void poll();
      else later(ms);
    };
    retimeRef.current = retime;
    const onVisibility = () => retime(hidden() ? SLOW_POLL_MS : 0);
    document.addEventListener("visibilitychange", onVisibility);

    void poll();
    return () => {
      stopped = true;
      retimeRef.current = () => undefined;
      document.removeEventListener("visibilitychange", onVisibility);
      ctl.abort();
      clearTimeout(timer);
    };
  }, [goalId]);

  // The goal started waiting for her: the next poll moves to the slow wait. It stopped waiting (she
  // approved something): look for its next events at once.
  useEffect(() => {
    retimeRef.current(slow ? SLOW_POLL_MS : 0);
  }, [slow]);

  // The goal itself finished: fetch its last events at once, so the timeline never lags the status.
  useEffect(() => {
    if (goalFinished) retimeRef.current(0);
  }, [goalFinished]);

  return state;
}

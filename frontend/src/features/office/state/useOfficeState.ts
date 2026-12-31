// The office's derived state from the feed, the catalogue, the pending approvals and what the
// office has seen (store.ts): the one place the screen and the live tests build it.
import { useMemo } from "react";

import type { Approval } from "../../../lib/api/agents";
import type { Catalog } from "../../../lib/api/runtime";
import type { FeedData } from "./feed";
import { deriveOffice, type OfficeState } from "./reducer";
import { useOffice } from "./store";

const keysOf = (m: Readonly<Record<string, true>>) => new Set(Object.keys(m));

export function useOfficeState(feed: FeedData, catalog: Catalog | undefined, approvals: readonly Approval[]): OfficeState | null {
  const trips = useOffice((s) => s.trips);
  const delivered = useOffice((s) => s.delivered);
  const read = useOffice((s) => s.read);
  const played = useOffice((s) => s.played);
  const handovers = useOffice((s) => s.handovers);
  const calls = useOffice((s) => s.calls);
  const replyMarks = useOffice((s) => s.replies);
  const replies = useMemo(() => Object.fromEntries(Object.entries(replyMarks).map(([k, v]) => [k, v.text])), [replyMarks]);
  const seen = useMemo(() => ({ trips: keysOf(trips), delivered: keysOf(delivered), read: keysOf(read), played: keysOf(played) }), [trips, delivered, read, played]);
  const events = useMemo(() => Object.fromEntries(Object.entries(feed.events).map(([k, v]) => [k, v.events])), [feed.events]);
  return useMemo(
    () => (catalog ? deriveOffice({ catalog, runs: feed.runs, details: feed.details, events, approvals, history: feed.history, seen, handovers, live: feed.live, calls, replies }) : null),
    [catalog, feed.runs, feed.details, feed.history, feed.live, events, approvals, seen, handovers, calls, replies],
  );
}

// Keypad entries made without internet wait here and are sent when the phone is back online
// (design v3, F8 "Offline"). Only typed counts are queued; voice and photos need the server.
import { create } from "zustand";
import { persist } from "zustand/middleware";

import type { Api } from "../api/client";

export interface QueuedEntry {
  id: string;
  businessId: string;
  date: string;
  fields: { units?: Record<string, number>; sales_paise?: number; expenses_paise?: number };
  createdAt: string;
  lastError?: string;
}

interface QueueState {
  items: QueuedEntry[];
  add: (e: Omit<QueuedEntry, "id" | "createdAt">) => void;
  remove: (id: string) => void;
  markFailed: (id: string, error: string) => void;
}

export const useQueue = create<QueueState>()(
  persist(
    (set) => ({
      items: [],
      add: (e) => set((s) => ({ items: [...s.items, { ...e, id: crypto.randomUUID(), createdAt: new Date().toISOString() }] })),
      remove: (id) => set((s) => ({ items: s.items.filter((i) => i.id !== id) })),
      markFailed: (id, error) => set((s) => ({ items: s.items.map((i) => (i.id === id ? { ...i, lastError: error } : i)) })),
    }),
    { name: "ff-offline-queue" },
  ),
);

/** Send every queued entry in order; stop at the first network failure. Returns how many went. */
export async function flushQueue(api: Pick<Api, "ledgerDraft" | "ledgerConfirm">): Promise<number> {
  let sent = 0;
  for (const item of [...useQueue.getState().items]) {
    try {
      const draft = await api.ledgerDraft(item.businessId, { fields: item.fields, date: item.date });
      await api.ledgerConfirm(draft.entry_id);
      useQueue.getState().remove(item.id);
      sent += 1;
    } catch (err) {
      useQueue.getState().markFailed(item.id, err instanceof Error ? err.message : String(err));
      break;
    }
  }
  return sent;
}

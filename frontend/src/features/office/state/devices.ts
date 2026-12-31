// The device room: one rack per device (desktop, browser, terminal, editor). Each rack shows what
// GET /v1/devices says (available, the desktop's pause and mode, the reason it is off), who holds
// it (GET /v1/leases: one beam per lease, from the rack to the holder's desk), who waits for it
// (`lease_wait`: an amber dashed beam) and who just lost it to wait-die (`die`: a red flash). Pure.
import type { Devices, Lease } from "../../../lib/api/runtime";
import type { RackId } from "./layout";
import type { Gesture, LeaseWait } from "./flow";

export type RackLight = "ready" | "busy" | "paused" | "off";

export interface RackState {
  id: RackId;
  available: boolean;
  /** What the lights show: free, held by an agent, paused (the desktop), or off. */
  light: RackLight;
  /** The desktop's mode (dry_run, sandbox, drive); null for the other racks. */
  mode: string | null;
  paused: boolean;
  reason: string | null;
  /** Agents holding one of its resources now. */
  holders: { agent: string; resource: string }[];
  /** Agents waiting for one. */
  waiters: LeaseWait[];
  /** Wait-die aborts to flash (not played yet). */
  dies: Gesture[];
}

/**
 * The rack a resource id belongs to: desktop:N, browser:PROFILE, terminal:SESSION, and file:PATH
 * (the files the editor and the file tools change). Others (the ledger) have no rack.
 */
export function rackOf(resource: string): RackId | null {
  const kind = resource.split(":", 1)[0];
  switch (kind) {
    case "desktop":
      return "desktop";
    case "browser":
      return "browser";
    case "terminal":
      return "terminal";
    case "file":
    case "editor":
      return "editor";
    default:
      return null;
  }
}

export function rackStates(devices: Devices | undefined, leases: readonly Lease[] | undefined, waits: readonly LeaseWait[], dies: readonly Gesture[]): RackState[] {
  const base: Record<RackId, { available: boolean; reason: string | null; mode: string | null; paused: boolean }> = {
    desktop: { available: devices?.desktop.available === true, reason: devices?.desktop.reason ?? null, mode: devices?.desktop.mode ?? null, paused: devices?.desktop.paused === true },
    browser: { available: devices?.browser.available === true, reason: devices?.browser.reason ?? null, mode: null, paused: false },
    terminal: { available: devices?.terminal.available === true, reason: devices?.terminal.reason ?? null, mode: null, paused: false },
    editor: { available: devices?.editor.available === true, reason: devices?.editor.reason ?? null, mode: null, paused: false },
  };
  return (["desktop", "browser", "terminal", "editor"] as const).map((id) => {
    const b = base[id];
    const holders = (leases ?? []).filter((l) => l.agent && rackOf(l.resource) === id).map((l) => ({ agent: l.agent, resource: l.resource }));
    const light: RackLight = b.paused ? "paused" : !b.available && holders.length === 0 ? "off" : holders.length > 0 ? "busy" : "ready";
    return {
      id,
      available: b.available,
      light,
      mode: b.mode,
      paused: b.paused,
      reason: b.available ? null : b.reason,
      holders,
      waiters: waits.filter((w) => rackOf(w.resource) === id),
      dies: dies.filter((d) => d.resource !== null && rackOf(d.resource) === id),
    };
  });
}

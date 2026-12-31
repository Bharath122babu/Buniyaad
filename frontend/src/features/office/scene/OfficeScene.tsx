import { attachRoom } from "./proximity";
import { Interiors } from "./Interiors";
// Everything inside the canvas: the building, furniture, desks, plan boards, the route panel over the
// Orchestrator's desk, the mission board, the device room and its beams, the floor tracks and task packets,
// the review table's stamp, paper in flight, the goal boards and goal wall, the phone dock, refusal signs,
// rack lights, the agents (and their temporary copies) and the player. It takes derived state only;
// nothing here talks to the server. What it plays once (packets, gestures, stamps, drops, the
// handover) it reports to the store, which the derivation then leaves out.
import { memo, useMemo, useEffect } from "react";

import { Player } from "../player/Player";
import type { RackState } from "../state/devices";
import type { OfficeLayout } from "../state/layout";
import type { OfficeState } from "../state/reducer";
import { useOffice } from "../state/store";
import { Agents } from "./Agents";
import { Boards } from "./Boards";
import { createBus } from "./bus";
import { DeviceRoom } from "./DeviceRoom";
import { Desks, InboxTray } from "./Desks";
import { OfficeEnvironment } from "./Environment";
import { Packets, Tracks } from "./Flow";
import { Furniture } from "./Furniture";
import { podColor } from "./palette";
import { Drops, Handover, ReviewStamp } from "./Papers";
import { MissionBoard, RoutePanel } from "./Panels";
import { GoalBoards, GoalWall, OutageSigns, PhoneDock, RackLights, RefusalSigns } from "./Office101";
import { QUALITY, type QualityTier } from "./quality";

export interface OfficeSceneProps {
  layout: OfficeLayout;
  office: OfficeState;
  /** The racks of the device room (GET /v1/devices and /v1/leases, with the runs' lease waits). */
  racks?: readonly RackState[];
  /** The desktop's latest screenshot, for the agent using the desktop (operators only). */
  shot: { agent: string; url: string } | null;
  onTrip: (tripId: string) => void;
  /** Load the GLB furniture and the HDR (off in tests, which have no files or WebGL). */
  assets?: boolean;
  /** Mount the player and its cameras (off in tests that drive the agents alone). */
  player?: boolean;
  tier?: QualityTier;
}

const NO_RACKS: readonly RackState[] = [];

/** Memoised: it draws again when the derived office, the layout or the tier changes, never for the HUD. */
export const OfficeScene = memo(function OfficeScene({ layout, office, racks = NO_RACKS, shot, onTrip, assets = true, player = true, tier = "medium" }: OfficeSceneProps) {
  const bus = useMemo(() => createBus(layout), [layout]);
  useEffect(()=>attachRoom(layout,bus),[layout,bus]);
  const markPlayed = useOffice((s) => s.markPlayed);
  const focusRun = useOffice((s) => s.focusRun);
  const third = useOffice((s) => s.camera.mode === "third");
  const highlight = useMemo(() => {
    const row = focusRun ? office.mission.find((r) => r.runId === focusRun) : undefined;
    return row ? { agents: new Set(row.agents), color: row.pod ? podColor(row.pod) : "#fbbf24" } : null;
  }, [focusRun, office.mission]);
  const q = QUALITY[tier];
  const deskOrder = useMemo(() => layout.desks.map((d) => d.agent), [layout]);
  return (
    <>
      <color attach="background" args={["#192735"]} />
      <OfficeEnvironment layout={layout} hdr={assets} roomLights={q.roomLights} />
      {assets && <Interiors layout={layout} />}
      <Furniture layout={layout} models={assets} />
      <Desks layout={layout} agents={office.agents} shot={shot} />
      <InboxTray layout={layout} delivered={office.documents.filter((d) => d.delivered).length} unread={office.counts.unread} landing={office.drops.length} />
      <Boards layout={layout} boards={office.boards} />
      {layout.routePanel && <RoutePanel panel={layout.routePanel} view={office.route} />}
      <MissionBoard panel={layout.mission} rows={office.mission} focus={focusRun} />
      <DeviceRoom layout={layout} racks={racks} />
      <Tracks layout={layout} busy={office.packets.length > 0} />
      <Packets layout={layout} packets={office.packets} bus={bus} onPlayed={markPlayed} />
      <ReviewStamp layout={layout} stamp={office.stamp} onPlayed={markPlayed} />
      <Handover layout={layout} handover={office.handover} bus={bus} onPlayed={markPlayed} />
      <Drops layout={layout} drops={office.drops} bus={bus} onPlayed={markPlayed} />
      <GoalBoards layout={layout} agents={office.agents} flashes={office.flashes} onPlayed={markPlayed} />
      <GoalWall panel={layout.goalWall} agents={office.agents} order={deskOrder} />
      <PhoneDock layout={layout} flashes={office.flashes} onPlayed={markPlayed} />
      <RefusalSigns bus={bus} flashes={office.flashes} onPlayed={markPlayed} />
      <RackLights layout={layout} flashes={office.flashes} onPlayed={markPlayed} />
      <OutageSigns layout={layout} agents={office.agents} />
      <Agents layout={layout} agents={office.agents} bus={bus} gestures={office.gestures} onTrip={onTrip} onPlayed={markPlayed} highlight={highlight} showYou={third} copies={office.copies} />
      {player && <Player layout={layout} bus={bus} office={office} />}
    </>
  );
});

// What the scene's parts share every frame without React: each agent's actor (where its body is,
// stepped by Agents.tsx), and the player (where her body is and where the camera is, written by
// Player.tsx). Task packets ride on the actors, beacons and beams follow them, typing clicks are
// placed by the distance from the camera, and agents turn their heads toward her.
import { createActor, type Actor } from "../state/motion";
import type { OfficeLayout } from "../state/layout";

export interface PlayerPose {
  x: number;
  z: number;
  yaw: number;
  /** Metres per second over the last frame. */
  speed: number;
}

export interface SceneBus {
  actors: Map<string, Actor>;
  /** Her body (first and third person). */
  player: PlayerPose;
  /** The camera (the listener for sounds); yaw is where it looks on the floor. */
  listener: { x: number; y: number; z: number; yaw: number };
  /** Her body as an actor, for the third-person view. */
  you: Actor;
}

export const YOU = "__you__";

export function createBus(layout: OfficeLayout): SceneBus {
  const you = createActor(YOU, layout);
  you.x = layout.spawn.x;
  you.z = layout.spawn.z;
  you.facing = layout.spawn.yaw + Math.PI;
  you.pose = "stand";
  you.sit = 0;
  return {
    actors: new Map(layout.desks.map((d) => [d.agent, createActor(d.agent, layout)])),
    player: { x: layout.spawn.x, z: layout.spawn.z, yaw: layout.spawn.yaw, speed: 0 },
    listener: { x: layout.spawn.x, y: 1.6, z: layout.spawn.z, yaw: layout.spawn.yaw },
    you,
  };
}

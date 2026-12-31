# Credits for the 3D office (v6)

## Code

Parts of this folder are adapted from **Hermes3D** (MIT licence, © 2026 Luke The Dev). The full
licence text is in `LICENSES/HERMES3D-LICENSE`. The built app carries it too: the office's chunk
holds the notice as a `/*! @license */` comment (from `index.ts`), and this file and the licence
are served at `/office-assets/CREDITS.md` and `/office-assets/HERMES3D-LICENSE.txt` (copies in
`public/office-assets/`, kept identical by `credits.test.ts`). Every file that ports Hermes3D code starts with a
one-line header naming the Hermes3D file it comes from. What was taken, and changed:

| This folder | Hermes3D source | What changed |
| --- | --- | --- |
| `state/navigation.ts` | `src/features/retro-office/core/navigation.ts` | Grid A* kept (binary heap, no corner cutting, nearest free cell); grid size and cell size are parameters in metres instead of a fixed 1800×1800 canvas; Hermes's routes (gym, booths, janitors, ping-pong) left out |
| `scene/AgentModel.tsx` | `src/features/retro-office/objects/agents.tsx` | The code-built character (box body, swinging arms and legs, face texture); added a seated typing pose, a waiting pose and a carried paper; workouts, dancing, janitor tools, paddles and context menus left out |
| `scene/Furniture.tsx` | `src/features/retro-office/objects/furniture.tsx` | GLB template cache, tinting and instancing of repeated pieces; the furniture editor, drag handles and per-item persistence left out |
| `scene/Environment.tsx` | `src/features/retro-office/systems/atmosphere.tsx` | Image-based lighting from the bundled HDR plus one key light; the outdoor grounds, trees, fog and day/night cycle left out |
| `scene/SceneErrorBoundary.tsx` | `src/features/retro-office/systems/SceneErrorBoundary.tsx` | Same retry idea; the final message explains that WebGL 2 is needed and links to the Workbench |
| `state/reducer.ts` | `src/lib/office/eventTriggers.ts` | Only the pattern: the scene draws derived state, it is never changed imperatively by events. The event kinds are this backend's own run events |

Not taken from Hermes3D: the 2D pixel office (`src/features/pixel-office`) and any 2D fallback, the
gateway client, janitors, gym, ATM, jukebox and Spotify, phone and SMS booths, ping-pong, the
furniture editor, layout persistence and its migrations, voice and chatter audio, its post-processing
chain and the remote office preview.

Written for this project, not ported: the device room and its beams (`scene/DeviceRoom.tsx`), the
floor tracks and task packets (`scene/Flow.tsx`), the plan boards (`scene/Boards.tsx`), the route
panel and mission board (`scene/Panels.tsx`), the stamp and the flying papers (`scene/Papers.tsx`),
the cameras (`player/camera.ts`), the sound (`audio/`), the quality tiers (`scene/quality.ts`) and the
state behind them (`state/flow.ts`, `route.ts`, `board.ts`, `mission.ts`, `devices.ts`, `paths.ts`).

## Libraries added for the office

- `@react-three/postprocessing` 3.2.3 (MIT) and `postprocessing` 6.39.6 (zlib), for bloom, the
  vignette and the ACES tone mapping (`scene/Effects.tsx`). `@react-three/postprocessing` also brings `n8ao` (CC0) and `maath`
  (MIT) as its own dependencies; the office does not use them.

## Assets

- `public/office-assets/models/furniture/*.glb`: twelve furniture models shipped in the Hermes3D
  repository. Their names match Kenney's Furniture Kit (CC0), but the Hermes3D repository does not
  state where they come from, so their original source and licence are **unverified**.
- `public/office-assets/env/office_env_1k.hdr`: an HDR environment map shipped in the Hermes3D
  repository, which calls it CC0 but does not name where it came from. Its original source, and so
  its licence, are **unverified** too.

Both stay unverified until their original sources are found; replace them with assets of a known
source before any release that needs a clean licence trail.

No font is bundled: labels are drawn with the browser's own fonts on canvas textures, so the office
needs no network and shows Hindi with the system's Devanagari font.

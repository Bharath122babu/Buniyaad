# Founders Factory v6: the 3D office

> **v1.01 changes to this design** (the rest still holds; README.md's v1.01 section describes the office as it is now):
> - The floor is built from the catalogue's `rooms`, `teams` and `agents`, no longer from pods: seven rooms in
>   factory order west to east along one corridor (your office, the front office, the engineering hall with its
>   five bays, marketing, finance, operations, the device room with the lounge), spare desks for temporary copies,
>   room and bay signs, a goal wall and a phone dock in your office, a deploy rack in the deploy bay. The Router,
>   Planner and Composer are gone: the route panel hangs over the Orchestrator's desk, the Orchestrator plans at
>   its room's board and takes the paper you hand over, the Personal Assistant brings a run's answer, and the
>   Conductor (the run's root, not an agent) has no desk (its packets leave from the Orchestrator's).
> - New derived state (`state/live.ts`, `state/comms.ts`, `state/roles.ts`, `state/commands.ts`, `state/voice.ts`,
>   and in `state/flow.ts` and `state/reducer.ts`): goal boards, pauses, pins, temporary copies, messages walked
>   along `comms` edges, refusals, dropped files, the phone, every recovery visual, her calls and chat replies.
>   The feed also reads `GET /v1/agents/live` and reconnects with backoff without replaying walks.
> - Keys: H is now the flag (the keys card is the dock's Keys button), T is talk (hold), / alone opens the
>   command box, and I, E then P and E then Y are new. The command box sends `/...` to `POST /v1/commands`.
> - Tests: `v101.test.ts`, `v101scene.test.tsx` and `v101hud.test.tsx`; the recorded v6 runs in `__fixtures__` were
>   renamed to the v1.01 roster (see its README) and a real v1.01 run was added.

v6 makes the desktop home screen a 3D office in three.js. Bharath asked for a game-like office for
PCs and laptops, not phones. You walk around it. Each agent sits at its own desk with its own
computer, and agents at work look like they are typing. You walk up to an agent and press E to see
its computer. An agent waiting for you shows it. When an agent finishes, it walks over and drops a
document for you to read.

The office is 3D only. There is no 2D office, no 2D fallback, no map and no minimap.

The second pass ("cook it hard") made the floor busier and more alive, still from real data only:
the Router's route panel, task packets on glowing floor tracks, a device room with racks and lease
beams, plan boards, a mission board, the Verifier's stamp, more acted-out events, a beacon and an
edge arrow for approvals, her task handed to the Router, four cameras, procedural sound, bloom and
quality tiers, an intro sweep, and windows, a kitchen corner and pod colours.

The code adapts parts of Hermes3D (MIT, © 2026 Luke The Dev); see
`frontend/src/features/office/CREDITS.md` and `LICENSES/HERMES3D-LICENSE`.

## Where it lives

`frontend/src/features/office/` is one lazy chunk (`index.ts`), loaded only on `/office`. It has its
own stylesheet (`office.css`), like the Workbench.

| Folder | What |
| --- | --- |
| `state/layout.ts` | `buildOfficeLayout(catalog)`: the floor, generated from `GET /v1/catalog`; the floor tracks (`trackRoute`) |
| `state/navigation.ts` | The walk grid and A* (ported from Hermes3D) |
| `state/reducer.ts` | `deriveOffice(...)`: what each agent is doing, the documents, and everything below |
| `state/flow.ts` | Task packets, gestures, lease waits, stuck, thinking, the Verifier's stamp |
| `state/route.ts` | The Router's route panel (the current run's `route`) |
| `state/board.ts` | The plan boards: which run each draws, and the task tree laid out |
| `state/mission.ts` | The mission board's rows |
| `state/devices.ts` | The racks: `/v1/devices` and `/v1/leases` with the runs' lease waits and wait-die aborts |
| `state/paths.ts` | 3D paths: packets on the tracks, lease beams overhead, papers in an arc |
| `state/feed.ts` | The live feed of runs, events and approvals |
| `state/motion.ts` | Where each agent's body goes, one step of walking, sitting down and getting up |
| `state/store.ts` | What the office saw happen (walks, deliveries, what it played), what she has read, the camera, the open window, her settings |
| `state/useOfficeState.ts` | Feed + catalogue + approvals + store, into `deriveOffice` |
| `player/` | Movement and collision (`controller.ts`), E targeting and keys (`interaction.ts`), the cameras as math (`camera.ts`), the player and camera in the scene (`Player.tsx`) |
| `scene/` | Canvas and quality tiers, post-processing, building and light, GLB furniture, the character, monitors, the inbox tray, boards, panels, the device room, tracks and packets, papers and the stamp, labels |
| `audio/` | When sounds play and how loud (`schedule.ts`), and the WebAudio engine (`engine.ts`) |
| `hud/` | DOM over the canvas: status bar, prompt, command box, dock, keys card, camera chip, edge arrow, settings card, the agent's computer, the inbox, the mission board, the device panels, the no-WebGL message |
| `strings.ts` | English and Hindi |

## The floor

`buildOfficeLayout` is pure and deterministic (unit-tested: one desk per agent, no overlaps, every
seat, view spot, visit spot, the tray and the lounge reachable from the entrance).

- **Pod rooms, in catalogue order** (Business, Code, Computer, Browser, Research). Each room has a
  desk, chair and computer per agent (the lead first), a door, and a sign with its number key.
- **The run loop's pod** (the one without a lead) is not a room:
  - Router and Planner sit at the front desk.
  - The Verifier sits at a review table.
  - The Composer, and any agent without a pod, sit at desks near the front.
- **The founder's desk** is beside the entrance, with an inbox tray.
- **A lounge** in the front hall's west, with six seats on a rug, and a kitchen corner (cabinet,
  coffee machine, fridge, counter with a sink, water cooler).
- **The device room**, after the pod rooms in the north row, with the next number key: four racks
  (Desktop, Browser, Terminal, Editor) along its north wall.
- **Plan boards:** a whiteboard on each pod room's north wall (the wall its agents face), and one on
  legs east of the front desk for the Planner, with a spot in front of it to stand and write.
- **The Router's route panel:** a sheet of light over the front desk, facing the entrance.
- **The mission board:** a big screen on a stand west of the entrance aisle, turned to face it.
- **Floor tracks:** a line down the corridor, and from every desk and rack a branch to it (out of a
  north room along its lane and through its door). `trackRoute(a, b)` is the way between any two.
- **Windows** on the outer walls where nothing stands against them, onto a drawn dusk sky; a wall
  clock with real hands; pod colours on the room signs and on each pod's chairs.
- **Outputs:** walls with door gaps, a closed glass entrance, and a nav grid with 0.25 m cells and
  obstacles grown by the body radius (racks, boards on legs, the mission board's stand, the counter
  and the cooler included).

## How events become animations

The reducer (`deriveOffice`) reads:

- the catalogue;
- the runs (`GET /v1/runs`) with their tasks (`GET /v1/runs/{id}`);
- each run's events (`GET /v1/runs/{id}/events`);
- the pending approvals (`GET /v1/agents/approvals`);
- what the office has seen: walks that ended, documents delivered, documents read;
- `history`: what had already happened when the office opened. A run already finished is all
  history. An unfinished one is history up to its last seq. Old runs never replay their walks.

It gives one activity per agent, highest priority first:

| Activity | From | In the scene |
| --- | --- | --- |
| `waiting` | A pending approval of one of the agent's tasks (matched by `step_id`, or by the `approval_requested` event), or a task in `input_required` | Stands beside the desk, turned to the aisle, hand raised, with a "!" and the approval's title |
| `handoff` | A live `delegated` event (`agent` = the parent, `data.agent` = the child) whose walk has not ended. The newest per agent | Walks to the child's desk, stands there 1.2 s, then walks back |
| `delivering` | A document from this agent not yet in the tray | Walks to the founder's desk holding a sheet, stands 1 s, then the documents are in the tray |
| `tool` | An open tool call: a `tool_started` with no `tool_finished` or `tool_refused` for its `call_id` yet. The device comes from the tool group (computer, browser, terminal, editor, web, files; `task.*` has none) | Seated, typing; the monitor shows the tool; the bubble says "Using {tool}" |
| `working` | A task in `submitted`, `working` or `input_required` in an unfinished run | Seated, typing. The bubble shows the brief, or "Waiting for {agents}" after a `tool_finished` with status `waiting_for_children` |
| `lounge` | Idle, after a live `task_finished`. Six seats; the most recent first | Sits in the lounge |
| `planning` | The Planner's task is working and not parked on its workers | Stands at its board beside the front desk and writes on it |
| `receiving` | The Router, while the paper of a run she started from the command box is in the air | Stands beside its desk turned to her desk, hands out |
| `idle` | Nothing | Seated at the desk, hands resting |

`receiving` comes after `waiting` and before a walk; `planning` after a tool, before `working`.

An agent gets up from its chair before it walks and sits down when it arrives (0.45 s each way),
walks with a bob and a sway, and turns its head toward her (at most 43°) when she is within 3 m.

### Every event kind and what the office does with it

| Event | Data it reads | In the office |
| --- | --- | --- |
| `routed` | `level`, `decision`, `detail.pod`, `detail.rule` (also `GET /v1/runs/{id}` `route`) | The route panel lights that level's row (L0 to L4, in order; a row lit while she watches glows for 0.8 s), with the pod and agent chosen. While the current run is live, the Router's chair turns toward the agent chosen at L3 |
| `task_started` | (the task's record) | The agent's task becomes active: it goes to its desk and works |
| `model_called` | `tier` | While the task waits for its model between tool calls, a thought bubble over the agent in that tier's colour (small grey, cheap green, strong violet, vision cyan) |
| `tool_started` / `tool_finished` | `tool`, `call_id`, `ok`, `status`, `result.waiting_for` | The open call: kind `tool`, the device, the monitor. `waiting_for_children` parks it ("Waiting for …"). A successful finish clears `stuck` |
| `tool_refused` | `call_id` | A shake of the head (1 s, once) |
| `approval_requested` / `approval_decided` | `approval_id` | With the pending list: `waiting`, a "!" and a beacon over the agent (drawn over the walls), the HUD's edge arrow, a chime when one comes in |
| `delegated` | `agent` (the parent), `data.agent`, `data.child` | The parent walks to the child's desk (`handoff`), and a task packet travels from its desk to the child's along the floor tracks, in step with the walk (the share of the path walked). The tracks pulse while any packet is in flight |
| `task_finished` | `state`, `summary`, `reason` | For a delegated task, a packet back to the parent's desk (green, or red when it did not complete). The agent may go to the lounge; its report goes to the tray |
| `lease_acquired` | `resources` | Ends a lease wait. The lease itself is drawn from `GET /v1/leases`: a beam from the rack, overhead under the door lintels, down onto the holder's monitor |
| `lease_wait` | `resource`, `holder_agent`, `rule` | Until the task gets the lease (or dies, or moves on): the agent taps its foot, and an amber dashed beam crawls from the rack to it |
| `die` | `resource` | Wait-die aborted the call: the agent flinches, a red flash around it, and the beam from that rack flashes red (1.2 s, once) |
| `stuck` | `stuck` | A red "?" over the agent, "Stuck" in its bubble, and it scratches its head, until a tool call succeeds or the task ends |
| `compacted` | (none needed) | A paper shuffle (1.4 s, once) |
| `answer` / `run_finished` | `status`, `error` | The run's documents: walked to the tray, then each arcs into it with a ding and the stack grows. The Verifier's task result gives the stamp |

The Verifier's stamp: while the newest run's newest Verifier task works, a document lies on the
review table under the stamp; its result's `verdict` (pass, fail, partial; a failed task is a
fail) is stamped on it, green PASS, red REJECTED or amber PARTIAL. The stamp comes down only for a
verdict that came in while she watched.

Her own action: when she starts a run from the command box, a sheet flies from her desk to the
Router, which stands up to take it (`receiving`), then walks the run to its pod.

**Played once.** Packets, gestures, the stamp, the papers into the tray and her paper to the
Router are played by the scene, which reports each (`markPlayed`); the derivation then leaves it
out. Nothing from before the office opened (`history`) is played. An outgoing packet carried by a
walk ends with the walk.

**Documents:**

- Each finished run gives one document. It is delivered by the run's lead, the root task's last
  child other than the Verifier and Composer.
  - A completed run's document is its answer.
  - A failed or canceled run's document says what failed: the answer, if any, and `error`.
- Each worker's terminal task with a summary or a failure reason gives a report, delivered by that
  worker. Reports that repeat the answer are dropped.
- An unread failure puts a red marker on the deliverer's monitor.

**Walks:**

- The scene reports a walk's end to the store (`completeTrip`). The reducer then drops that trip,
  so the agent walks back.
- A document whose walk has not ended within 60 s goes to the tray anyway. This covers a hidden tab
  or a scene that never ran.

All of these are also in the agent's computer (Run tab, steps) and in the Workbench.

### Boards, route panel and mission board

- **Plan boards** (`state/board.ts`): each pod's board draws the newest unfinished run with a task
  in that pod, or else the newest such run; the Planner's board the newest run with a Planner task.
  The tree is laid out top-down (each leaf the next slot from the left, each parent over the middle
  of its children), at most 28 tasks (breadth-first, then "+N more"), each box coloured by its state
  and the pod's own tasks outlined in the pod's colour.
- **Route panel** (`state/route.ts`): the current run is the newest unfinished one, else the newest.
- **Mission board** (`state/mission.ts`): the active runs first, then recent ones, eight rows (or
  as many as there are active runs): request, status, pod, and how many of its approvals wait for
  her. E on it opens the list; "Show its agents" flies the camera to frame the run's agents and puts
  a ring in the pod's colour under each; "Stop lighting them up" takes the rings away.

### The device room

`state/devices.ts` gives each rack:

- **Its lights** from `GET /v1/devices` (polled every 2 s, the Workbench's own query): green when
  free, blue while an agent holds it, amber while the desktop is paused, grey when off (with the
  reason). The desktop's label gives its mode. The LEDs blink while it is in use.
- **Who holds it**, from `GET /v1/leases` (operators only; for anyone else the leases are not read
  and the panel says why). `desktop:*`, `browser:*`, `terminal:*` and `file:*` resources map to the
  Desktop, Browser, Terminal and Editor racks.
- **Who waits for it** (`lease_wait`) and **who just lost it** (`die`), from the runs' events.

E on a rack opens its panel: who holds and waits, then the Workbench's own Screen, Browser or
Terminal (the same operator rules), or for the Editor, VS Code's status, the workspace folder and
the files leased now.

The unit tests use event logs recorded from the real backend (`__fixtures__`): `/code` (running,
waiting, approved, finished, canceled), a failed Planner run, a dry-run `/computer` run and a
declined `/research` run.

## The feed

`useOfficeFeed` polls:

- `GET /v1/runs?limit=20` every 2 s while the tab is shown and every 10 s while it is hidden. Polls
  never overlap, and `refresh()` polls now.
- `GET /v1/runs/{id}` for every unfinished run and once for each finished one.
- The events of every unfinished run, from the last seq it has, with the Workbench's
  `appendRunEvents`.

A run whose log is complete (it has `run_finished`, or the run is finished and nothing new came) is
not read again. Approvals are a TanStack query on the inbox's own key every 2 s, so a decision made
anywhere refreshes them at once. The catalogue is read once.

## Controls

| Key | What it does |
| --- | --- |
| Click the office | Start walking (pointer lock) |
| Esc | Stop walking, or close a window |
| W A S D or the arrows | Walk (and bring the camera back from following, the overview or a run's view) |
| Shift | Walk faster |
| Mouse | Look |
| Tab / Shift+Tab | Glide to the next / previous desk (while walking; otherwise Tab moves focus as usual) |
| 1 to 9 | Glide to a room (the pods, then the device room) |
| E | Open what the crosshair is on: an agent's desk within 2 m, your inbox tray, a rack, or the mission board. While following, the followed agent's computer |
| V | First person or third person (her own body seen from behind, the camera pulled in short of walls) |
| F | Follow an agent from behind its shoulder: the one aimed at, else the lead of the run picked on the mission board, else the nearest agent waiting for her. F again comes back |
| O | Fly up to an overview of the whole floor (the ceiling's lights are hidden from above), and back |
| M | Sound on or off |
| T or / | The command box |
| H | The keys card |
| Any key, or a click | Skips the intro sweep (the first visit only) |

The cameras are pure math (`player/camera.ts`): each mode gives a shot (a position and a point to
look at); the player eases from one shot to the next and copies the walking shots exactly once it
has arrived. The dock has **Graphics and sound** (the settings card) and a sound button.

Collision is a circle against the floor's boxes, x then z, so the body slides along walls. Eye
height is 1.6 m.

E on an agent's desk opens its computer. Its tabs:

- **Run:** its task now or its last one: the request, the brief, the steps from the event log, and
  the spend, with a link to the run in the Workbench.
- **Approvals:** the approval's own detail, with Approve and Decline. These call
  `POST /v1/agents/approvals/{id}/decision`. Typed text is never shown.
- **Screen, Browser, Terminal:** the Workbench's own device screens, with the same operator rules.
  Each shows only for agents whose tools use that device.
- **Prompt:** the system prompt and the tools.

E at the founder's desk opens the inbox. It shows documents in the tray, newest first, and those on
their way. A document shows the agent, the run, the time and a link to the run. Opening one marks
it read.

## Quality tiers

| Tier | Pixel ratio | Post-processing | Extras |
| --- | --- | --- | --- |
| Low | 1 | none | none |
| Medium | 1 to 1.25 | bloom (mip-map blur, threshold 0.92) | none |
| High | 1 to 2 | bloom (threshold 0.85), vignette, 4× multisampling | a lamp per room |

**Auto** (the default) starts at Medium and steps one tier down or up as drei's
`PerformanceMonitor` sees the frame rate (Low if it gives up). A manual choice in the settings card
sticks. The choice is kept in localStorage. Bloom picks up what is drawn brighter than white: the
working screens (which also flicker), the tracks, packets, beams, beacons, rack strips, the ceiling
lights, the route panel's projector and the thought bubbles. Post-processing is
`@react-three/postprocessing` (MIT) on `postprocessing` (zlib).

## Sound

Procedural WebAudio, with no audio files (`audio/`):

- **Key clicks** near each typing agent: filtered noise in bursts with pauses between words, as loud
  as the agent is near the camera (full within 1.5 m, silent past 14 m) and placed left or right.
- **Footsteps:** hers, one per 0.72 m stride, and walking agents' by distance.
- **A ding** when a document lands in the tray, and **a soft chime** (three notes) when an approval
  comes in (not the ones already waiting when the office opened).
- **M** or the dock mutes it, kept in localStorage. The audio context is made only on her first
  click or key press (browser autoplay rules); at most 30 clicks and steps start per second.

## Performance

- **Lazy chunk:** the office chunk loads only on `/office`.
- **Device pixel ratio:** by quality tier, stepped by drei's `PerformanceMonitor` on Auto.
- **Hidden tab:** the frame loop stops (`frameloop="never"`).
- **No realtime shadows.**
- **Instancing:** one instanced mesh per GLB part (seventeen desks cost what one does; chairs get
  their pod colour per instance), and one each for walls, ceiling lights, windows, tracks and the
  racks' 96 LEDs.
- **Pools:** 16 packets with their trails and 6 flying sheets are made once and reused.
- **Light:** image-based lighting from the bundled HDR plus one directional light (and a lamp per
  room on High).
- **Per frame:** the work writes into existing objects (vectors, colours, shots, the focus points);
  no arrays or objects are made in a frame callback. Paths are planned only when a goal changes; a
  packet's path when it starts. Canvas textures (boards, panels, screens) are drawn again only when
  what they show changes. WebAudio needs new nodes for each sound, so a click makes a few small
  nodes (rate-limited); the noise buffer is made once.
- **Labels:** drawn on canvas textures with the system's fonts. drei's `<Text>` fetches glyphs from
  a CDN when no font is bundled, and the app must work offline and show Hindi.

Sizes from `npm run build`:

| Chunk | Before v6 | v6 | v6, second pass |
| --- | --- | --- | --- |
| Founder first-load JavaScript | 492.61 kB (152.95 kB gzip) | 492.91 kB (153.08 kB gzip) | 492.91 kB (153.08 kB gzip) |
| Founder first-load CSS | 17.96 kB (4.72 kB gzip) | 18.08 kB (4.71 kB gzip) | 18.08 kB (4.71 kB gzip) |
| Office chunk | none | 1,100 kB (304 kB gzip) | 1,316 kB (374 kB gzip), with post-processing |
| Office CSS | none | 15.5 kB (3.4 kB gzip) | 17.9 kB (3.7 kB gzip) |

## Routing and the desktop layout

- `/` and unknown paths go to `/office` for a session. Without a session they go to Welcome as
  before.
- `/office` is full screen, outside the founder layout. Its dock links to Home, Talk, Sales,
  Checks, Ask, Settings and the Workbench.
- The founder layout is a desktop one: a left sidebar (Office first, then Home, Talk, Sales, Checks,
  Ask, Settings) and content up to 1200 px wide. Welcome and Consent are 768 px wide.
- Sheets are centred dialogs. The 430 px column and the bottom tab bar are gone.
- The target is screens 1280 px wide and up.

## Licences

- **Code:** adapted from Hermes3D (MIT, © 2026 Luke The Dev). Each ported file starts with a header
  naming its source file.
- **Furniture:** twelve GLB models shipped by Hermes3D. Their names match Kenney's Furniture Kit
  (CC0). Their origin is not stated in that repository, so it is unverified.
- **HDR:** `office_env_1k.hdr`, which Hermes3D states is CC0.

**Libraries:** `@react-three/postprocessing` 3.2.3 (MIT) and `postprocessing` 6.39.6 (zlib), added
for bloom. Everything listed in "Every event kind" above, the device room, tracks, boards, panels,
cameras, sound and quality tiers were written for this project, not ported.

**Left out of Hermes3D:**

- the 2D Phaser pixel office;
- the gateway, janitors, gym, ATM, jukebox and Spotify;
- phone and SMS booths, ping-pong;
- the furniture editor, layout persistence and migrations;
- voice and chatter audio, post-processing, the remote layout preview.

## Tests

`scripts/test.sh` passes: backend 1,077 (1 skipped, unchanged), frontend unit 311 (1 skipped; 162
before v6, 237 after its first pass), typecheck, build, and the live suite 60 (57 before v6).

- **Unit tests (jsdom, `npm test`), nine files under `features/office`:**
  - `state.test.ts`: layout, grid, walking, controller math, targeting, keys.
  - `reducer.test.ts`: recorded event logs.
  - `flow.test.ts`: every new mapping from events to behaviour (packets out and back, gestures,
    lease waits, stuck, thinking, the Planner at its board, the Router taking her paper and turning
    to its pod, the stamp, drops), the route panel, the board's tree layout and run choice, the
    mission rows, the racks, the device room and the other new parts of the floor, tracks and 3D
    paths, sitting down and getting up. Recorded runs where they show it; where none does (a lease
    wait, wait-die, stuck, a compaction, a refusal), events shaped as `backend/ff/runtime` emits them.
  - `controls.test.ts`: camera keys and shots, the edge arrow, quality tiers, sound scheduling, the
    sound engine on a mock `AudioContext`, and the store's settings, camera and play marks.
  - `feed.test.tsx`: one poll against the fetch mock, and the hook's timing.
  - `hud.test.tsx` and `hudv6.test.tsx`: the screen with the canvas stood in for; the HUD; V, F, O
    and M; the settings card; the intro; the chime; the mission board; the device panels (operator
    and not); the edge arrow; the handover.
  - `nowebgl.test.tsx`.
- **Scene graph** (`scene.test.tsx` and `scene3d.test.tsx`, `@react-three/test-renderer`): the
  first pass's tests, and racks lit from device status with LEDs blinking, held, dashed (crawling)
  and red beams, a packet riding the Router's walk in step, packets back played once, the tracks
  pulsing, the boards' trees, the route panel's rows and flash, the mission board, the stamp coming
  down, the beacon drawn over walls, the thought bubble in its tier's colour, stuck, the tapping
  foot, a head shake, the Router turned to its pod, the Planner at its board, her paper's arc, pod
  colours on chairs, typing clicks by distance, the head turn, the screen glow, the cameras (third
  person, overview, follow, a run's focus, the intro) and the edge arrow.
- **Live** (`src/e2e/office.test.tsx`, run by `scripts/e2e.sh`):
  - the `/office` crawl;
  - a real `/research` run, followed by the office feed and reducer to waiting, approved from the
    agent's computer, finished, and its document in the inbox;
  - a real `/code` run that delegates (Router → Code lead → Coder and Code reviewer, then the
    Verifier and the Composer): one packet out per `delegated` event and one back per delegated
    task, each with a track between the desks; the code room's board equal to the run's task tree;
    the route panel equal to its `route`; the stamp equal to the Verifier's result; its mission row;
    every leased resource on a rack; and each lease seen in `GET /v1/leases` while it ran (the
    Coder's `file:calc.py` and `terminal:t2` in every run so far) a beam to the holder's desk.

## What is untested or limited

- **The 3D view was never seen rendered.** This environment has no browser and no GPU. The scene
  graph, animations, walks, cameras and sound scheduling are tested without WebGL or audio. How it
  looks and sounds has not been checked by eye or ear: colours, bloom strength, model scale and
  orientation (Kenney models are taken to face +z), label sizes, the windows' sky, the beams' width,
  the camera shots' framing, the sounds themselves, and frame rate on each tier. Neither has pointer
  lock in a real browser.
- **Post-processing never ran:** `EffectComposer` needs WebGL, so `scene/Effects.tsx` is not mounted
  in any test (the scene tests run with it off).
- **WebGL context loss** is handled (a DOM message with Try again) but was not triggered for real.
- **The screenshot on a monitor** uses `useScreenshot` from the Workbench and is not exercised in
  the scene tests.
- **In the live tests** the walk's end is reported by the test, because jsdom has no canvas; the
  packets and boards are checked in the derived state, not drawn.
- **Lease waits and wait-die** come from events no recorded run has (a single scripted run never
  waits for a lease); they are tested with events shaped as the backend emits them.
- **Without WebGL 2** the office is a message with links. There is no reduced office.
- **The first-person camera** needs a mouse to turn. With the keyboard alone you can walk, use
  1 to 9, Tab, E, V, F and O, but not turn.
- **One agent, one desk:** an agent busy in two runs at once shows its newest work.
- **Leases are for operators:** for other founders the racks show device status only, no beams of
  held leases (waits and aborts from her own runs still show).
- **The live suite prints a three.js warning.** Importing drei's index under Node pulls UMD builds
  of its dependencies, which load a second copy of three. The production bundle has one copy.

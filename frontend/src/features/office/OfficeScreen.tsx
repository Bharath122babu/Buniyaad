// /office: the founder's desktop home. The 3D office of agents at work, drawn from the real runs,
// with the DOM over it (status, command box, dock, keys, the camera chip, the edge arrow, the
// settings card) and the windows E opens (an agent's computer, the inbox, the mission board, a
// rack's device panel). It also plays the office's sounds that come from the DOM side: the chime
// when an approval comes in, and it unlocks audio on her first click or key press. Without WebGL 2
// it says so and points to the Workbench; there is no 2D office. v1.01 adds the keys of section 6 of
// docs/V1_01_PLAN.md (I to look, E then P to pause, E then Y to message, T held to talk, H to flag),
// the command box's /go and /call, the chat, flag and phone windows, voice replies, and the
// "reconnecting" banner while the feed is offline.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";

import { ErrorBanner } from "../../components/States";
import { agentsApi } from "../../lib/api/agents";
import { runtimeApi } from "../../lib/api/runtime";
import { registerAgentStrings } from "../agents/strings";
import { agentKeys } from "../agents/queries";
import { useScreenshot } from "../workbench/polling";
import { STATUS_MS, useDevices, wbKeys } from "../workbench/queries";
import { errText } from "../workbench/ui";
import { registerWorkbenchStrings } from "../workbench/strings";
import { officeAudio } from "./audio/engine";
import { newApprovals } from "./audio/schedule";
import { AgentComputer } from "./hud/AgentComputer";
import { AttentionArrow, CameraChip, IntroHint, SettingsCard } from "./hud/Extras";
import { Aim, CommandBox, Dock, HelpCard, StartHint, TopBar } from "./hud/Hud";
import { Inbox } from "./hud/Inbox";
import {Floor} from "./Floor";
import { NoWebGL } from "./hud/NoWebGL";
import { DevicePanel, MissionDialog } from "./hud/Rooms";
import { deskView, focusedAgent, isTyping, keyAction, keyUpAction } from "./player/interaction";
import { ChatDialog, FlagDialog, NoticeLine, PeekCard, PhonePanel, ReconnectBanner } from "./hud/Office101";
import { recipient, resetBody } from "./scene/proximity";
import { useTalk } from "./hud/Voice";
import type { CommandEffect } from "./state/commands";
import { useIntroSkip } from "./player/useIntroSkip";
import { OfficeCanvas, supportsWebGL2 } from "./scene/OfficeCanvas";
import { SceneErrorBoundary } from "./scene/SceneErrorBoundary";
import { rackStates } from "./state/devices";
import { FEED_MS, useOfficeFeed, type FeedData } from "./state/feed";
import { buildOfficeLayout } from "./state/layout";
import type { OfficeState } from "./state/reducer";
import { useOfficeState } from "./state/useOfficeState";
import { useOffice } from "./state/store";
import "./office.css";
// The Workbench screens shown in an agent's computer bring their own utilities.
import "../workbench/workbench.css";

registerAgentStrings();
registerWorkbenchStrings();

/** A document an agent has not brought within this long goes to the tray anyway. */
export const DELIVERY_TIMEOUT_MS = 60_000;

/** How long a notice line stays. */
export const NOTICE_MS = 6000;

/** The agent F follows: the one she looks at, else the lead of the run she picked, else the nearest waiting one. */
function followCandidate(office: OfficeState, target: { kind: string; agent: string | null } | null, focusRun: string | null): string | null {
  if (target?.kind === "agent" && target.agent && office.agents[target.agent]) return target.agent;
  const lead = focusRun ? office.mission.find((r) => r.runId === focusRun)?.lead : null;
  if (lead && office.agents[lead]) return lead;
  return Object.values(office.agents).find((a) => a.kind === "waiting")?.agent ?? null;
}

/** Sound from the DOM side: audio starts on her first click or key press; a chime for each new approval. */
function useOfficeSounds(approvalIds: readonly string[], ready: boolean) {
  const muted = useOffice((s) => s.muted);
  useEffect(() => {
    officeAudio().setMuted(muted);
  }, [muted]);
  useEffect(() => {
    const unlock = () => officeAudio().unlock();
    // In the capture phase, so the key that skips the intro (which stops there) still unlocks it.
    window.addEventListener("pointerdown", unlock, true);
    window.addEventListener("keydown", unlock, true);
    return () => {
      window.removeEventListener("pointerdown", unlock, true);
      window.removeEventListener("keydown", unlock, true);
      // Leaving the office closes its audio context (the next visit makes a new one on her first key).
      officeAudio().dispose();
    };
  }, []);
  const seen = useRef<Set<string> | null>(null);
  const key = approvalIds.join(",");
  useEffect(() => {
    if (!ready) return;
    const ids = key ? key.split(",") : [];
    if (newApprovals(seen.current, ids).length > 0 && officeAudio().unlocked) officeAudio().play("chime", 0.8, 0);
    seen.current = new Set(ids);
  }, [key, ready]);
}

/** Documents still on their way after DELIVERY_TIMEOUT_MS go to the tray (a walk that never ended). */
function useDeliveryTimeout(office: OfficeState | null) {
  const firstSeen = useRef(new Map<string, number>());
  const pending = (office?.documents ?? []).filter((d) => !d.delivered).map((d) => d.id).join("\n");
  useEffect(() => {
    const ids = pending ? pending.split("\n") : [];
    // Only documents still on their way are timed: one that arrived (or left the feed) is forgotten.
    const on = new Set(ids);
    for (const id of firstSeen.current.keys()) if (!on.has(id)) firstSeen.current.delete(id);
    if (ids.length === 0) return;
    const now = Date.now();
    for (const id of ids) if (!firstSeen.current.has(id)) firstSeen.current.set(id, now);
    const check = () => {
      const late = ids.filter((id) => Date.now() - (firstSeen.current.get(id) ?? Date.now()) >= DELIVERY_TIMEOUT_MS);
      if (late.length > 0) useOffice.getState().deliver(late);
    };
    check();
    const timer = setInterval(check, 2000);
    return () => clearInterval(timer);
  }, [pending]);
}

/** The scene's marks of runs the feed has let go of are dropped, so they do not pile up over a long visit. */
function usePruneScene(feed: FeedData) {
  useEffect(() => {
    if (!feed.loaded) return;
    const tasks = new Set<string>();
    for (const d of Object.values(feed.details)) for (const t of d.tasks) tasks.add(t.task_id);
    useOffice.getState().pruneScene({ runs: new Set(feed.runs.map((r) => r.run_id)), tasks });
  }, [feed.loaded, feed.runs, feed.details]);
}

function Office() {
  const { t } = useTranslation();
  const catalog = useQuery({ queryKey: wbKeys.catalog, queryFn: () => runtimeApi.catalog(), staleTime: Infinity });
  // The same key as the inbox screens, so a decision made anywhere refreshes it at once.
  const approvals = useQuery({ queryKey: agentKeys.approvalsBy("pending"), queryFn: () => agentsApi.approvals("pending"), refetchInterval: FEED_MS });
  // The racks: the Workbench's own device status (shared with its panels), and the leases for operators.
  const devices = useDevices();
  const leases = useQuery({ queryKey: wbKeys.leases, queryFn: () => runtimeApi.leases(), enabled: devices.data?.operator === true, refetchInterval: STATUS_MS, retry: false });
  const { data: feed, refresh } = useOfficeFeed({ enabled: true, api: runtimeApi });
  const pendingApprovals = useMemo(() => approvals.data ?? [], [approvals.data]);
  const voice = useQuery({ queryKey: ["office", "voice"], queryFn: () => runtimeApi.voice(), staleTime: Infinity, retry: false });
  const selected = useRef<string|null>(null);
  const talk = useTalk(voice.data, (name)=>recipient(layoutRef.current,name)===name);
  const inboxOpen = useOffice((s) => s.overlay?.kind === "inbox");
  const reports = useQuery({ queryKey: ["office", "reports"], queryFn: () => runtimeApi.reports(), refetchInterval: inboxOpen ? 3000 : 15_000 });
  const layout = useMemo(() => (catalog.data ? buildOfficeLayout(catalog.data) : null), [catalog.data]);
  const office = useOfficeState(feed, catalog.data, pendingApprovals);
  useDeliveryTimeout(office);
  usePruneScene(feed);
  useIntroSkip();
  useOfficeSounds(
    useMemo(() => pendingApprovals.filter((a) => a.status === "pending").map((a) => a.approval_id), [pendingApprovals]),
    approvals.isSuccess,
  );
  const leaseList = devices.data?.operator === true ? leases.data : undefined;
  const racks = useMemo(
    () => rackStates(devices.data, leaseList, office?.leaseWaits ?? [], (office?.gestures ?? []).filter((g) => g.kind === "die")),
    [devices.data, leaseList, office?.leaseWaits, office?.gestures],
  );

  // Not the aim's target nor the edge arrow: they change while she turns, so only Aim and
  // AttentionArrow read them (a change here would draw the whole scene again).
  const overlay = useOffice((s) => s.overlay);
  const help = useOffice((s) => s.help);
  const locked = useOffice((s) => s.locked);
  const read = useOffice((s) => s.read);
  const camera = useOffice((s) => s.camera);
  const follow = useOffice((s) => s.follow);
  const focusRun = useOffice((s) => s.focusRun);
  const settings = useOffice((s) => s.settings);
  const quality = useOffice((s) => s.quality);
  const autoTier = useOffice((s) => s.autoTier);
  const muted = useOffice((s) => s.muted);
  const voiceReplies = useOffice((s) => s.voiceReplies);
  const peek = useOffice((s) => s.peek);
  const notice = useOffice((s) => s.notice);
  const [lost, setLost] = useState(false);
  const onLost = useCallback(() => setLost(true), []);
  const [canvasKey, setCanvasKey] = useState(0);
  const commandRef = useRef<HTMLInputElement>(null);

  // A new visit starts with no walks or deliveries seen (read marks are kept).
  useEffect(() => {
    useOffice.getState().resetScene();
    return () => useOffice.getState().resetScene();
  }, []);

  // A notice line fades after NOTICE_MS; replies over the agents' heads after REPLY_MS.
  useEffect(() => {
    if (!notice) return;
    const timer = setTimeout(() => useOffice.getState().setNotice(null), NOTICE_MS);
    return () => clearTimeout(timer);
  }, [notice]);
  useEffect(() => {
    const timer = setInterval(() => useOffice.getState().expireReplies(Date.now()), 2000);
    return () => clearInterval(timer);
  }, []);

  // A decision changes the pending list: read the runs again now rather than in two seconds.
  const pendingIds = pendingApprovals.map((a) => a.approval_id).join(",");
  useEffect(() => {
    refresh();
  }, [pendingIds]); // eslint-disable-line react-hooks/exhaustive-deps

  // A window over the view frees the mouse.
  useEffect(() => {
    if (overlay && document.pointerLockElement) document.exitPointerLock?.();
  }, [overlay]);

  const openTarget = useCallback(() => {
    const s = useOffice.getState();
    if (!s.target) return;
    if (s.target.kind === "inbox") s.open({ kind: "inbox" });
    else if (s.target.kind === "mission") s.open({ kind: "mission" });
    else if (s.target.kind === "rack" && s.target.rack) s.open({ kind: "device", rack: s.target.rack });
    else if (s.target.agent) s.open({ kind: "agent", agent: s.target.agent });
  }, []);

  // The agent she means without pointing (T, H, I): the one she aims at, follows, or stands nearest to.
  const focused = useCallback(() => {
    const s = useOffice.getState();
    return focusedAgent(s.target?.kind === "agent" ? s.target.agent : null, s.camera.mode === "follow" ? s.follow : null, s.you, layoutRef.current?.desks ?? []);
  }, []);
  const togglePause = useCallback(
    async (agent: string) => {
      const s = useOffice.getState();
      const paused = officeRef.current?.agents[agent]?.kind === "paused";
      s.setNotice(t(paused ? "office.computer.actions.resuming" : "office.computer.actions.pausing"));
      try {
        await (paused ? runtimeApi.resumeAgent(agent) : runtimeApi.pauseAgent(agent));
        refresh();
      } catch (err) {
        s.setNotice(errText(err, t("errors.generic")), "error");
      }
    },
    [refresh, t],
  );

  // The office's own keys (the player handles walking, Tab and the digits).
  useEffect(() => {
    const down = (e: KeyboardEvent) => {
      const s = useOffice.getState();
      if (s.camera.mode === "intro") return;
      const agentOverlay = s.overlay?.kind === "agent" ? s.overlay.agent : null;
      if(!e.repeat && !e.ctrlKey && !e.altKey && !e.metaKey && !s.overlay && !isTyping(document.activeElement)){
        if(e.code==="KeyK"){
          e.preventDefault();document.exitPointerLock?.();s.toggleHelp();return;
        }
        if(e.code==="Escape" && (s.help || s.settings)){s.toggleHelp(false);s.toggleSettings(false);return;}
        if(e.code==="KeyM"){
          const who=recipient(layoutRef.current,null,true);
          selected.current=who;
          s.setNotice(who ? who+" selected · Hold T to talk (3 m)" : "Move within 3 m of an agent in this room.");return;
        }
        if(e.code==="KeyR"){
          const who=recipient(layoutRef.current,s.target?.agent??selected.current);
          if(who && resetBody(layoutRef.current,who)) s.setNotice(who+" returned to the entrance. Work was preserved.");
          else s.setNotice("Aim at a nearby agent to reset its avatar.");
          return;
        }
      }
      const action = keyAction(e, { overlay: s.overlay !== null, agentOverlay: agentOverlay !== null, typing: isTyping(document.activeElement), locked: s.locked });
      if (!action) return;
      if (action.type === "close") s.close();
      else if (action.type === "interact") openTarget();
      else if (action.type === "view") s.setPeek(s.peek ? null : focused());
      else if (action.type === "pause" && agentOverlay) void togglePause(agentOverlay);
      else if (action.type === "message" && agentOverlay) {
        e.preventDefault();
        s.open({ kind: "chat", agent: agentOverlay });
      } else if (action.type === "talk") {
        if(s.camera.mode!=="first" && s.camera.mode!=="third")return;
        const chosen=s.target?.agent??selected.current;
        const who=recipient(layoutRef.current,chosen);
        if(!who) selected.current=null;
        talk.start(who);
      }
      else if (action.type === "flag") {
        const agent = focused();
        if (agent) s.open({ kind: "flag", agent });
        else s.setNotice(t("office.talk.noAgent"), "error");
      } else if (action.type === "mute") s.setMuted(!s.muted);
      else if (action.type === "camera") {
        const o = officeRef.current;
        s.cameraKey(action.key, action.key === "F" && o ? followCandidate(o, s.target, s.focusRun) : null);
        if (action.key !== "V" && document.pointerLockElement) document.exitPointerLock?.();
      }
      else if (action.type === "command") {
        e.preventDefault();
        if (document.pointerLockElement) document.exitPointerLock?.();
        commandRef.current?.focus();
      }
    };
    const up = (e: KeyboardEvent) => {
      if (keyUpAction(e)?.type === "talkEnd") talk.stop();
    };
    window.addEventListener("keydown", down);
    window.addEventListener("keyup", up);
    return () => {
      window.removeEventListener("keydown", down);
      window.removeEventListener("keyup", up);
    };
  }, [openTarget, focused, togglePause, talk, t]);

  // What a command does to the office besides its message.
  const onCommand = useCallback(
    (effect: CommandEffect, text: string) => {
      const s = useOffice.getState();
      if (effect.kind === "go") {
        const d = layoutRef.current?.deskByAgent[effect.agent];
        if (d && layoutRef.current) {
          const pose = deskView(layoutRef.current, d);
          selected.current = null;
          s.glideTo(pose.x, pose.z, pose.yaw, /^\/talk /i.test(text) ? effect.agent : undefined);
        }
      } else if (effect.kind === "call") s.call(effect.agent);
      else if (effect.kind === "run") {
        s.handover(effect.runId);
        refresh();
      } else if (effect.kind === "inbox") {void reports.refetch(); s.open({ kind: "inbox" });}
    },
    [refresh],
  );

  // The desktop's screenshot on the screen of the agent using it, for operators only.
  const shotAgent = office ? (Object.values(office.agents).find((a) => a.kind === "tool" && a.device === "computer")?.agent ?? null) : null;
  const canSee = devices.data?.operator === true && devices.data.desktop.available;
  const shot = useScreenshot(shotAgent !== null && canSee);
  const shotFor = useMemo(() => (shotAgent && shot.url ? { agent: shotAgent, url: shot.url } : null), [shotAgent, shot.url]);

  const officeRef = useRef(office);
  const layoutRef = useRef(layout);
  useEffect(() => {
    officeRef.current = office;
    layoutRef.current = layout;
  });
  const onTrip = useCallback((tripId: string) => {
    const trip = Object.values(officeRef.current?.agents ?? {}).find((a) => a.trip?.id === tripId)?.trip;
    useOffice.getState().completeTrip(trip ?? { id: tripId, kind: tripId.startsWith("deliver:") ? "deliver" : "handoff", docIds: [] });
  }, []);

  if (catalog.isError)
    return (
      <main className="flex min-h-dvh items-center justify-center bg-slate-900 p-8">
        <div className="w-full max-w-xl">
          <ErrorBanner message={errText(catalog.error, t("workbench.loadError"))} onRetry={() => void catalog.refetch()} />
        </div>
      </main>
    );
  if (lost) return <NoWebGL kind="lost" onRetry={() => { setLost(false); setCanvasKey((k) => k + 1); }} />;

  const agentOverlay = overlay?.kind === "agent" ? overlay : null;
  const activity = agentOverlay && office ? office.agents[agentOverlay.agent] : undefined;
  const run = activity?.runId ? feed.details[activity.runId] : undefined;
  const pods = layout?.rooms.filter((r) => r.key !== null) ?? [];
  const agentNames = catalog.data?.agents.map((a) => a.name) ?? [];

  return (
    <main className="fixed inset-0 overflow-hidden bg-slate-900" aria-label={t("office.title")}>
      {/* Behind an open window (aria-modal) the view and the HUD are inert: no focus, no clicks, not read out. */}
      <div inert={overlay !== null} className="contents" data-testid="office-hud">
      <div className="absolute inset-0">
        {layout && office ? (
          <SceneErrorBoundary
            retrying={<p className="p-8 text-white">{t("office.lost.retrying")}</p>}
            fallback={(retry) => <NoWebGL onRetry={retry} />}
          >
            <OfficeCanvas key={canvasKey} label={t("office.title")} layout={layout} office={office} racks={racks} shot={shotFor} onTrip={onTrip} onLost={onLost} />
          </SceneErrorBoundary>
        ) : (
          <p aria-busy="true" className="p-8 text-white">
            {t("office.loading")}
          </p>
        )}
      </div>
      {office && (
        <>
          <div className="astra-top">
            <button onClick={()=>{document.exitPointerLock?.();useOffice.getState().open({kind:"floor"})}}>✳ Company</button>
            <button onClick={()=>{document.exitPointerLock?.();useOffice.getState().open({kind:"floor",tab:"Terminal"})}}>›_ Terminal</button>
            <button onClick={()=>{document.exitPointerLock?.();useOffice.getState().toggleHelp()}}>K · Keys</button>
          </div>
          <TopBar counts={office.counts} error={feed.error && !feed.offline} />
          {feed.offline && <ReconnectBanner attempt={feed.attempt} />}
          {peek && office.agents[peek] && !overlay && <PeekCard activity={office.agents[peek]!} />}
          <NoticeLine />
          <CameraChip camera={camera} follow={follow} />
          {!overlay && camera.mode !== "intro" && camera.mode !== "overview" && <Aim />}
          {!overlay && <AttentionArrow />}
          {camera.mode === "intro" && <IntroHint />}
          {!overlay && !notice && !locked && !help && !settings && camera.mode !== "intro" && camera.mode !== "overview" && <StartHint />}
          <CommandBox inputRef={commandRef} agents={agentNames} onEffect={onCommand} />
          <Dock
            unread={office.counts.unread + (reports.data ?? []).filter((r) => !r.read).length}
            onInbox={() => useOffice.getState().open({ kind: "inbox" })}
            onHelp={() => useOffice.getState().toggleHelp()}
            onSettings={() => useOffice.getState().toggleSettings()}
            muted={muted}
            onMute={() => useOffice.getState().setMuted(!muted)}
            onPhone={() => useOffice.getState().open({ kind: "phone" })}
          />
          {help && !overlay && <HelpCard rooms={pods} onClose={() => useOffice.getState().toggleHelp(false)} />}
          {settings && !overlay && (
            <SettingsCard
              quality={quality}
              autoTier={autoTier}
              muted={muted}
              voiceReplies={voiceReplies}
              onQuality={(q) => useOffice.getState().setQuality(q)}
              onMuted={(m) => useOffice.getState().setMuted(m)}
              onVoiceReplies={(v) => useOffice.getState().setVoiceReplies(v)}
              onClose={() => useOffice.getState().toggleSettings(false)}
            />
          )}
        </>
      )}
      </div>
      {agentOverlay && office && (
        <AgentComputer
          key={agentOverlay.agent}
          name={agentOverlay.agent}
          activity={activity}
          agent={catalog.data?.agents.find((a) => a.name === agentOverlay.agent)}
          run={run}
          events={activity?.runId ? (feed.events[activity.runId]?.events ?? []) : []}
          approvals={pendingApprovals.filter((a) => activity?.approvals.includes(a.approval_id))}
          tab={agentOverlay.tab}
          operator={devices.data?.operator === true}
          messages={office.messages}
          refusals={refusalsOf(feed, agentOverlay.agent)}
          copies={office.copies.filter((c) => c.agent === agentOverlay.agent && !c.leaving)}
          onPause={() => void togglePause(agentOverlay.agent)}
          onMessage={() => useOffice.getState().open({ kind: "chat", agent: agentOverlay.agent })}
          onFlag={() => useOffice.getState().open({ kind: "flag", agent: agentOverlay.agent })}
          onClose={() => useOffice.getState().close()}
        />
      )}
      {overlay?.kind === "chat" && <ChatDialog key={overlay.agent} agent={overlay.agent} onClose={() => useOffice.getState().close()} />}
      {overlay?.kind === "flag" && <FlagDialog key={overlay.agent} agent={overlay.agent} onFlagged={refresh} onClose={() => useOffice.getState().close()} />}
      {overlay?.kind === "phone" && <PhonePanel operator={devices.data?.operator === true} onClose={() => useOffice.getState().close()} />}
      {overlay?.kind==="floor"&&<Floor tab={overlay.tab} initial={overlay.initial} close={()=>{useOffice.getState().close();refresh();void reports.refetch()}}/>}
      {overlay?.kind === "mission" && office && (
        <MissionDialog
          rows={office.mission}
          focus={focusRun}
          onPick={(runId) => {
            const s = useOffice.getState();
            s.focusOn(runId);
            s.close();
          }}
          onClear={() => useOffice.getState().focusOn(null)}
          onClose={() => useOffice.getState().close()}
        />
      )}
      {overlay?.kind === "device" && (
        <DevicePanel rack={overlay.rack} state={racks.find((r) => r.id === overlay.rack)} devices={devices.data} leases={leaseList} onClose={() => useOffice.getState().close()} />
      )}
      {overlay?.kind === "inbox" && office && (
        <Inbox
          documents={office.documents}
          reports={reports.data ?? []}
          onReportsChanged={() => void reports.refetch()}
          read={read}
          open={overlay.doc}
          onOpen={(doc) => {
            const s = useOffice.getState();
            s.open({ kind: "inbox", doc });
            if (doc) s.markRead(doc);
          }}
          onClose={() => useOffice.getState().close()}
        />
      )}
    </main>
  );
}

/** The refused messages of one agent's runs (`message_refused`), for its computer's Messages tab. */
function refusalsOf(feed: FeedData, agent: string): { seq: number; runId: string; from: string; to: string; at: string }[] {
  const out: { seq: number; runId: string; from: string; to: string; at: string }[] = [];
  for (const [runId, st] of Object.entries(feed.events)) {
    for (const e of st.events) {
      if (e.kind !== "message_refused") continue;
      const from = String(e.data?.from ?? e.agent ?? "");
      const to = String(e.data?.to ?? "");
      if (from === agent || to === agent) out.push({ seq: e.seq, runId, from, to, at: e.at });
    }
  }
  return out;
}

export function OfficeScreen() {
  const [webgl] = useState(supportsWebGL2);
  return webgl ? <Office /> : <NoWebGL />;
}

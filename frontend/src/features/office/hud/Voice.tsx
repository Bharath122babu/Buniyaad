// Her voice in the office (docs/V1_01_PLAN.md section 7): T held is a talk. Speech to text runs on the browser's
// own SpeechRecognition when it has one, else the recording goes to the backend's local Whisper when GET
// /v1/voice says it is there, else the office says that it cannot listen. What she said goes to the agent's chat
// (POST /v1/agents/{name}/chat), and the reply is a bubble over its head, spoken too when voice replies are on.
import { useCallback, useEffect, useMemo, useRef } from "react";
import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";

import { ApiError } from "../../../lib/api/client";
import { runtimeApi, type VoiceInfo } from "../../../lib/api/runtime";
import { useOffice } from "../state/store";
import { pickVoice, speechLang, sttMode } from "../state/voice";

interface Recognition {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  onresult: ((e: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null;
  onerror: ((e: { error?: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
}
type RecognitionCtor = new () => Recognition;

const recognitionCtor = (): RecognitionCtor | null => {
  const w = window as unknown as { SpeechRecognition?: RecognitionCtor; webkitSpeechRecognition?: RecognitionCtor };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
};
const hasRecorder = () => typeof window.MediaRecorder === "function" && typeof navigator.mediaDevices?.getUserMedia === "function";

/** Say an agent's reply aloud in her language, when voice replies are on and the browser can speak. */
export function speakReply(text: string, lang: string) {
  if (!useOffice.getState().voiceReplies || typeof window.speechSynthesis === "undefined" || typeof SpeechSynthesisUtterance === "undefined") return;
  const u = new SpeechSynthesisUtterance(text);
  u.lang = speechLang(lang);
  const voice = pickVoice(window.speechSynthesis.getVoices(), lang);
  if (voice) u.voice = voice;
  window.speechSynthesis.cancel();
  window.speechSynthesis.speak(u);
}

/** Send what she said (or typed) to an agent's chat: the reply goes over its head and into the store. */
export async function sendChat(agent: string, text: string, lang: string, t: TFunction): Promise<{ reply: string; noted: boolean } | { error: string }> {
  try {
    const r = await runtimeApi.chatAgent(agent, text);
    useOffice.getState().reply(agent, r.reply);
    speakReply(r.reply, lang);
    return { reply: r.reply, noted: r.noted };
  } catch (e) {
    return { error: e instanceof ApiError && e.status === 429 ? t("office.chat.rateLimited") : e instanceof ApiError ? e.message : t("office.chat.error") };
  }
}

/**
 * T held to talk: `start(agent)` on the key going down, `stop()` on it coming up. `voice` is GET /v1/voice
 * (undefined until read). The store's notice says what happens.
 */
export function useTalk(voice: VoiceInfo | undefined, inRange:(name:string)=>boolean=()=>false) {
  const { t, i18n } = useTranslation();
  const allowed=useRef(inRange);allowed.current=inRange;
  const sequence=useRef(0);
  const session = useRef<{ agent: string; stop: () => void } | null>(null);
  const lang = i18n.language === "hi" ? "hi" : "en";

  const deliver = useCallback(
    async (agent: string, text: string) => {
      const s = useOffice.getState();
      if (!text.trim()) {
        s.setNotice(t("office.talk.error"), "error");
        return;
      }
      s.setNotice(t("office.talk.sending", { agent }));
      const out = await sendChat(agent, text.trim(), lang, t);
      if ("error" in out) s.setNotice(out.error, "error");
      else s.setNotice(t("office.talk.heard", { text: text.trim() }) + "\n" + agent + " · " + out.reply);
    },
    [lang, t],
  );

  const start = useCallback(
    (agent: string | null) => {
      const s = useOffice.getState();
      if (session.current) return;
      const id=++sequence.current;
      if (!agent) {
        s.setNotice(t("office.talk.noAgent"), "error");
        return;
      }
      const Ctor = recognitionCtor();
      const mode = sttMode(Ctor !== null, voice, hasRecorder());
      if (mode === "none") {
        s.setNotice(t("office.talk.none"), "error");
        return;
      }
      const valid=()=>id===sequence.current && allowed.current(agent) && document.visibilityState!=="hidden";
      s.setTalking(true);
      s.setNotice(t("office.talk.listening", { agent }));
      if (mode === "browser" && Ctor) {
        const rec = new Ctor();
        rec.lang = speechLang(lang);
        rec.interimResults = false;
        rec.continuous = true;
        const said: string[] = [];
        let released=false;
        rec.onresult = (e) => {
          said.length = 0;
          for (let i = 0; i < e.results.length; i++) said.push(e.results[i]![0]?.transcript ?? "");
        };
        rec.onerror = (e) => {
          if (id !== sequence.current) return;
          released=false;said.length=0;
          s.setNotice(t("office.talk.error"), "error");
          if (e.error === "not-allowed" || e.error === "audio-capture") useOffice.getState().setNotice(t("office.talk.noMic"), "error");
        };
        rec.onend = () => {
          if(id!==sequence.current)return;
          session.current = null;
          useOffice.getState().setTalking(false);
          if(released && valid())void deliver(agent,said.join(" "));
          else if(released)s.setNotice("Out of range. Message discarded.","error");
        };
        session.current = {agent,stop:()=>{if (!released) { released=true;rec.stop(); }}};
        try{rec.start()}catch{session.current=null;s.setTalking(false);s.setNotice(t("office.talk.noMic"),"error")}
        return;
      }
      // Whisper on the backend: record while T is held, then send the recording.
      const chunks: Blob[] = [];
      let recorder: MediaRecorder | null = null;
      let released = false;
      session.current = {
        agent,
        stop: () => {
          released = true;
          if (recorder && recorder.state !== "inactive") recorder.stop();
        },
      };
      navigator.mediaDevices
        .getUserMedia({ audio: true })
        .then((stream) => {
          if(released||!valid()){stream.getTracks().forEach(tr=>tr.stop());if(id===sequence.current){session.current=null;s.setTalking(false);s.setNotice("Recording canceled.")}return}
          try{recorder = new MediaRecorder(stream)}catch(e){stream.getTracks().forEach(tr=>tr.stop());throw e}
          recorder.ondataavailable = (e) => chunks.push(e.data);
          recorder.onstop = () => {
            stream.getTracks().forEach((tr) => tr.stop());
            if(id!==sequence.current)return;
            session.current = null;
            useOffice.getState().setTalking(false);
            if(!released||!valid()){s.setNotice("Recording discarded.");return}
            const audio = new Blob(chunks, { type: recorder?.mimeType || "audio/webm" });
            runtimeApi
              .transcribe(audio, lang)
              .then((r) => valid()?deliver(agent, r.text):undefined)
              .catch(() => useOffice.getState().setNotice(t("office.talk.error"), "error"));
          };
          recorder.onerror = () => {
            stream.getTracks().forEach(tr=>tr.stop());
            if (id !== sequence.current) return;
            sequence.current++;
            session.current=null;
            s.setTalking(false);
            s.setNotice(t("office.talk.error"), "error");
          };
          try{recorder.start()}catch(e){stream.getTracks().forEach(tr=>tr.stop());throw e}
          if (released) recorder.stop();
        })
        .catch(() => {
          if(id!==sequence.current)return;
          session.current = null;
          useOffice.getState().setTalking(false);
          useOffice.getState().setNotice(t("office.talk.noMic"), "error");
        });
    },
    [deliver, lang, t, voice],
  );

  const stop = useCallback(() => {
    session.current?.stop();
  }, []);
  useEffect(()=>{
    const cancel=()=>{sequence.current++;const recording=session.current;session.current=null;
      if(recording){recording.stop();useOffice.getState().setTalking(false);useOffice.getState().setNotice("Recording canceled.")}};
    const hide=()=>{if(document.hidden)cancel()};
    const timer=setInterval(()=>{if(session.current&&!allowed.current(session.current.agent))cancel()},200);
    window.addEventListener("blur",cancel);document.addEventListener("visibilitychange",hide);
    return ()=>{clearInterval(timer);window.removeEventListener("blur",cancel);document.removeEventListener("visibilitychange",hide);cancel()};
  },[]);
  return useMemo(() => ({ start, stop }), [start, stop]);
}

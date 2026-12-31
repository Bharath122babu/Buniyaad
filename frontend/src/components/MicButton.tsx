import { useEffect, useReducer, useRef } from "react";
import { useTranslation } from "react-i18next";

import { MAX_CLIP_MS, initialMic, micLabelKey, micReducer } from "../lib/machines/mic";

interface Props {
  /** Upload the clip. Resolve when the reply is ready to play; reject on failure. */
  onClip: (clip: Blob) => Promise<void>;
  /** Shown when the microphone is refused, so speech is never the only way in. */
  onUseKeyboard?: () => void;
}

// Tap to start, tap to stop; stops by itself at 60 s (design v3, F4 Talk table).
export function MicButton({ onClip, onUseKeyboard }: Props) {
  const { t } = useTranslation();
  const [state, send] = useReducer(micReducer, initialMic);
  const recorder = useRef<MediaRecorder | null>(null);
  const chunks = useRef<Blob[]>([]);
  const cancelled = useRef(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      cancelled.current = true;
      const rec = recorder.current;
      if (rec?.state === "recording") rec.stop();
      rec?.stream.getTracks().forEach(track => track.stop());
    };
  }, []);

  useEffect(() => {
    if (state.kind !== "recording") return;
    const timer = window.setTimeout(() => send({ type: "AUTO_STOP", now: Date.now() }), MAX_CLIP_MS);
    return () => window.clearTimeout(timer);
  }, [state]);

  // Stop the recorder whenever the machine leaves "recording".
  useEffect(() => {
    if (state.kind !== "recording" && recorder.current?.state === "recording") recorder.current.stop();
  }, [state]);

  async function press() {
    if (state.kind === "idle" || state.kind === "error") {
      send({ type: "PRESS", now: Date.now() });
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        if (!mounted.current) {
          stream.getTracks().forEach(track => track.stop());
          return;
        }
        let rec: MediaRecorder;
        try { rec = new MediaRecorder(stream); }
        catch (e) { stream.getTracks().forEach(track => track.stop()); throw e; }
        chunks.current = [];
        cancelled.current = false;
        rec.ondataavailable = (e) => chunks.current.push(e.data);
        rec.onstop = () => {
          stream.getTracks().forEach((tr) => tr.stop());
          if (cancelled.current || chunks.current.length === 0) return;
          const clip = new Blob(chunks.current, { type: rec.mimeType });
          onClip(clip).then(
            () => {
              // The screen plays the reply through the shared player, so the button is free again
              // as soon as the reply has arrived.
              send({ type: "UPLOADED" });
              send({ type: "REPLY_READY" });
              send({ type: "PLAYBACK_DONE" });
            },
            () => send({ type: "FAILED" }),
          );
        };
        recorder.current = rec;
        try { rec.start(); }
        catch (e) { stream.getTracks().forEach(track => track.stop()); throw e; }
        send({ type: "PERMISSION_GRANTED", now: Date.now() });
      } catch {
        send({ type: "PERMISSION_DENIED" });
      }
      return;
    }
    send({ type: "PRESS", now: Date.now() });
  }

  function cancel() {
    cancelled.current = true;
    send({ type: "CANCEL" });
  }

  const busy = state.kind === "sending" || state.kind === "thinking" || state.kind === "asking";
  const recording = state.kind === "recording";

  return (
    <div className="flex flex-col items-center gap-2">
      <button
        type="button"
        onClick={press}
        disabled={busy}
        aria-label={t(micLabelKey(state))}
        className={`flex h-20 w-20 items-center justify-center rounded-full text-3xl text-white
          focus-visible:outline-4 focus-visible:outline-offset-4 focus-visible:outline-green-600
          ${recording ? "animate-pulse bg-red-700" : "bg-green-700"} disabled:opacity-60`}
      >
        <span aria-hidden="true">{recording ? "■" : "🎤"}</span>
      </button>
      <p role="status" aria-live="polite" className="text-center text-base text-gray-700">
        {t(micLabelKey(state))}
      </p>
      {recording && (
        <button type="button" onClick={cancel} className="min-h-12 px-4 text-base text-gray-700 underline">
          {t("mic.cancel")}
        </button>
      )}
      {state.kind === "error" && state.reason === "denied" && onUseKeyboard && (
        <button type="button" onClick={onUseKeyboard} className="min-h-12 px-4 text-base text-green-800 underline">
          <span aria-hidden="true">⌨ </span>
          {t("mic.keyboard")}
        </button>
      )}
    </div>
  );
}

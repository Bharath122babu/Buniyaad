// The microphone as an explicit state machine (design v3, F5 and F6). Every state has a
// label on screen and every error has a way back. Pure: no browser APIs here, so it is
// unit-tested; the MicButton component wires it to MediaRecorder and the API.

export type MicState =
  | { kind: "idle" }
  | { kind: "asking" }                        // waiting for microphone permission
  | { kind: "recording"; startedAt: number }
  | { kind: "sending" }
  | { kind: "thinking" }
  | { kind: "speaking" }
  | { kind: "error"; reason: MicError };

export type MicError = "denied" | "tooShort" | "failed";

export type MicEvent =
  | { type: "PRESS"; now: number }
  | { type: "PERMISSION_GRANTED"; now: number }
  | { type: "PERMISSION_DENIED" }
  | { type: "CANCEL" }
  | { type: "AUTO_STOP"; now: number }        // hit the 60 s cap
  | { type: "UPLOADED" }
  | { type: "REPLY_READY" }
  | { type: "PLAYBACK_DONE" }
  | { type: "FAILED" };

export const MIN_CLIP_MS = 700;
export const MAX_CLIP_MS = 60_000;

export const initialMic: MicState = { kind: "idle" };

export function micReducer(state: MicState, event: MicEvent): MicState {
  switch (state.kind) {
    case "idle":
    case "error":
      if (event.type === "PRESS") return { kind: "asking" };
      return state;
    case "asking":
      if (event.type === "PERMISSION_GRANTED") return { kind: "recording", startedAt: event.now };
      if (event.type === "PERMISSION_DENIED") return { kind: "error", reason: "denied" };
      if (event.type === "CANCEL") return initialMic;
      return state;
    case "recording":
      if (event.type === "CANCEL") return initialMic;
      if (event.type === "PRESS" || event.type === "AUTO_STOP") {
        return event.now - state.startedAt < MIN_CLIP_MS ? { kind: "error", reason: "tooShort" } : { kind: "sending" };
      }
      if (event.type === "FAILED") return { kind: "error", reason: "failed" };
      return state;
    case "sending":
      if (event.type === "UPLOADED") return { kind: "thinking" };
      if (event.type === "FAILED") return { kind: "error", reason: "failed" };
      return state;
    case "thinking":
      if (event.type === "REPLY_READY") return { kind: "speaking" };
      if (event.type === "FAILED") return { kind: "error", reason: "failed" };
      return state;
    case "speaking":
      if (event.type === "PLAYBACK_DONE" || event.type === "PRESS") return initialMic;
      return state;
  }
}

/** The i18n key for the label under the mic in each state. */
export function micLabelKey(state: MicState): string {
  if (state.kind === "error") return `mic.${state.reason}`;
  return `mic.${state.kind}`;
}

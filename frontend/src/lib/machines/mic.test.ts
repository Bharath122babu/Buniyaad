import { describe, expect, it } from "vitest";

import { MIN_CLIP_MS, initialMic, micLabelKey, micReducer, type MicEvent, type MicState } from "./mic";

const run = (events: MicEvent[], from: MicState = initialMic) => events.reduce(micReducer, from);

describe("mic machine", () => {
  it("walks the happy path back to idle", () => {
    const s = run([
      { type: "PRESS", now: 0 },
      { type: "PERMISSION_GRANTED", now: 0 },
      { type: "PRESS", now: 2000 },
      { type: "UPLOADED" },
      { type: "REPLY_READY" },
      { type: "PLAYBACK_DONE" },
    ]);
    expect(s).toEqual(initialMic);
  });

  it("rejects clips shorter than the minimum", () => {
    const s = run([{ type: "PRESS", now: 0 }, { type: "PERMISSION_GRANTED", now: 0 }, { type: "PRESS", now: MIN_CLIP_MS - 1 }]);
    expect(s).toEqual({ kind: "error", reason: "tooShort" });
  });

  it("auto-stops into sending", () => {
    const s = run([{ type: "PRESS", now: 0 }, { type: "PERMISSION_GRANTED", now: 0 }, { type: "AUTO_STOP", now: 60_000 }]);
    expect(s.kind).toBe("sending");
  });

  it("denied permission is an error with a way back", () => {
    const denied = run([{ type: "PRESS", now: 0 }, { type: "PERMISSION_DENIED" }]);
    expect(denied).toEqual({ kind: "error", reason: "denied" });
    expect(micLabelKey(denied)).toBe("mic.denied");
    expect(micReducer(denied, { type: "PRESS", now: 1 }).kind).toBe("asking");
  });

  it("cancel discards a recording", () => {
    expect(run([{ type: "PRESS", now: 0 }, { type: "PERMISSION_GRANTED", now: 0 }, { type: "CANCEL" }])).toEqual(initialMic);
  });

  it("failures while sending or thinking become errors", () => {
    expect(micReducer({ kind: "sending" }, { type: "FAILED" })).toEqual({ kind: "error", reason: "failed" });
    expect(micReducer({ kind: "thinking" }, { type: "FAILED" })).toEqual({ kind: "error", reason: "failed" });
  });

  it("ignores events that do not apply", () => {
    expect(micReducer(initialMic, { type: "UPLOADED" })).toBe(initialMic);
    const sending: MicState = { kind: "sending" };
    expect(micReducer(sending, { type: "PRESS", now: 5 })).toBe(sending);
  });
});

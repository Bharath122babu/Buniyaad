// The first visit's intro and the key that ends it (OfficeScreen mounts this; the scene's player
// leaves keys alone while the intro plays).
import { useEffect } from "react";

import { useOffice } from "../state/store";
import { isTyping, skipsIntro } from "./interaction";

/**
 * The first visit's intro ends on a key press (skipsIntro: any key but a modifier alone or a chord)
 * and that key does nothing else: this handler, on the window's capture phase, is the only one that
 * skips, and it stops the key there, so the office's keys and the player's never see it. Its
 * repeats while held are stopped too, until it is let go.
 */
export function useIntroSkip() {
  useEffect(() => {
    let held: string | null = null;
    const stop = (e: KeyboardEvent) => {
      e.preventDefault();
      e.stopPropagation();
    };
    const down = (e: KeyboardEvent) => {
      if (held !== null && e.code === held && e.repeat) return stop(e);
      held = null;
      const s = useOffice.getState();
      if (s.camera.mode !== "intro" || !skipsIntro(e, isTyping(document.activeElement))) return;
      s.seeIntro();
      held = e.code;
      stop(e);
    };
    const up = (e: KeyboardEvent) => {
      if (e.code === held) held = null;
    };
    window.addEventListener("keydown", down, true);
    window.addEventListener("keyup", up, true);
    return () => {
      window.removeEventListener("keydown", down, true);
      window.removeEventListener("keyup", up, true);
    };
  }, []);
}

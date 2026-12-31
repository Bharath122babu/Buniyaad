// Words for the derived state, shared by the scene (bubbles, screens) and the DOM overlays.
import { useCallback } from "react";
import { useTranslation } from "react-i18next";

import type { ActivityKind, Bubble } from "./state/reducer";

export function useActivityText() {
  const { t } = useTranslation();
  const bubble = useCallback(
    (b: Bubble | null): string | null => {
      if (!b) return null;
      switch (b.key) {
        case "waiting":
          return b.text || t("office.state.waiting");
        case "tool":
          return t("office.bubble.tool", { tool: b.tool });
        case "waitingFor":
          return t("office.bubble.waitingFor", { agents: b.agents.join(", ") });
        case "working":
          return b.text || null;
        case "handoff":
          return t("office.bubble.handoff", { agent: b.agent });
        case "delivering":
          return t("office.bubble.delivering", { count: b.count });
        case "break":
          return t("office.bubble.break");
        case "paused":
          return t("office.bubble.paused");
        case "retrying":
          return t("office.bubble.retrying");
        case "outage":
          return t("office.bubble.outage");
        case "budget":
          return t("office.bubble.budget");
        case "message":
          return b.summary ? t("office.bubble.messageAbout", { agent: b.agent, summary: b.summary }) : t("office.bubble.message", { agent: b.agent });
        case "called":
          return t("office.bubble.called");
      }
    },
    [t],
  );
  const state = useCallback((k: ActivityKind) => t(`office.state.${k}`), [t]);
  return { bubble, state, t };
}

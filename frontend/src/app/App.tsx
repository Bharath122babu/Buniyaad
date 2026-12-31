import { useEffect, useMemo } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "react-router-dom";

import { api } from "../lib/api";
import { useConfig } from "../lib/api/queries";
import { usePlayer } from "../lib/audio/player";
import { initI18n } from "../lib/i18n";
import { flushQueue, useQueue } from "../lib/offline/queue";
import { useSession } from "../lib/session";
import { router } from "./routes";

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: 1, staleTime: 10_000 } },
});

/** Use server audio only when a real speech client is plugged in; otherwise the browser reads aloud. */
function ConfigSync() {
  const config = useConfig();
  const setServerVoice = usePlayer((s) => s.setServerVoice);
  useEffect(() => {
    if (config.data) setServerVoice(config.data.speech !== "FakeSpeech");
  }, [config.data, setServerVoice]);
  return null;
}

/** Send queued keypad entries as soon as the phone is back online. */
function OnlineFlush() {
  const pending = useQueue((s) => s.items.length);
  useEffect(() => {
    const go = () => {
      if (useQueue.getState().items.length > 0) void flushQueue(api).then(() => queryClient.invalidateQueries({ queryKey: ["business"] }));
    };
    window.addEventListener("online", go);
    if (navigator.onLine && pending > 0) go();
    return () => window.removeEventListener("online", go);
  }, [pending]);
  return null;
}

export function App() {
  const language = useSession((s) => s.language);
  const textSize = useSession((s) => s.textSize);
  initI18n(language);
  useEffect(() => {
    document.documentElement.dataset.textSize = textSize;
  }, [textSize]);
  const r = useMemo(router, []);
  return (
    <QueryClientProvider client={queryClient}>
      <ConfigSync />
      <OnlineFlush />
      <RouterProvider router={r} />
    </QueryClientProvider>
  );
}

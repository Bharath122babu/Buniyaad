import { useEffect, useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";

import { BuildProgress } from "../../components/BuildProgress";
import { Button } from "../../components/Button";
import { ListenButton } from "../../components/ListenButton";
import { MicButton } from "../../components/MicButton";
import { ReadbackCard } from "../../components/ReadbackCard";
import { ErrorBanner, Skeleton } from "../../components/States";
import { TextEntry } from "../../components/TextEntry";
import { api, ApiError } from "../../lib/api";
import { keys, useNextQuestion, useRefreshBusiness, useTurns } from "../../lib/api/queries";
import type { TurnResult } from "../../lib/api/types";
import { usePlayer } from "../../lib/audio/player";
import { useBuildRun } from "../../lib/build/useBuildRun";
import { fieldKey } from "../../lib/fields";
import { useSession } from "../../lib/session";

// /talk — design v3, F4 "Talk": one question at a time, answer by voice or text,
// a readback she approves, then "Make my kit" once nothing is missing.
export function Talk() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const businessId = useSession((s) => s.businessId) as string;
  const lang = useSession((s) => s.language);
  const rate = useSession((s) => s.voiceSpeed);
  const say = usePlayer((s) => s.say);
  const refresh = useRefreshBusiness();
  const next = useNextQuestion(businessId);
  const turns = useTurns(businessId);
  const [pending, setPending] = useState<TurnResult | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [typing, setTyping] = useState(false);
  const bottom = useRef<HTMLDivElement>(null);
  const { run, start } = useBuildRun(() => void refresh(businessId));

  useEffect(() => bottom.current?.scrollIntoView?.({ block: "end" }), [turns.data, pending]);

  const turn = useMutation({
    mutationFn: (f: { text?: string; audio?: Blob; skip?: string }) =>
      api.takeTurn(businessId, { ...f, focus_path: next.data?.path ?? null }),
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: keys.turns(businessId) });
      if (r.command) {
        const go = { hisaab: "/hisaab", badlo: "/change", suno: "/kit/voice_summary", wapas: "/home" }[r.command];
        navigate(go);
        return;
      }
      if (r.ledger_draft) {
        navigate("/hisaab");
        return;
      }
      setNotice(r.understood ? null : t("talk.notUnderstood"));
      setPending(r.proposed_patch ? r : null);
      const spoken = r.proposed_patch?.readback ?? r.reply;
      if (spoken) say(`turn-${r.turn_id}`, spoken.text, lang, rate, spoken.audio_url);
      if (!r.proposed_patch) void qc.invalidateQueries({ queryKey: keys.next(businessId) });
    },
  });

  const decide = useMutation({
    mutationFn: ({ approve, confirm }: { approve: boolean; confirm: boolean }) =>
      api.decide(pending!.proposed_patch!.patch_id, { decision: approve ? "approve" : "reject", confirm_warnings: confirm }),
    onSuccess: (_r, v) => {
      setPending(null);
      setNotice(v.approve ? t("readback.approved") : t("readback.rejected"));
      void refresh(businessId);
    },
  });

  if (next.isPending) return <Skeleton />;
  if (next.isError) return <ErrorBanner message={t("errors.generic")} onRetry={() => next.refetch()} />;
  const q = next.data;
  const totalAsked = q.missing_fields.length;
  const busy = turn.isPending || decide.isPending;

  return (
    <section className="flex flex-col gap-4">
      <div className="flex items-center justify-between gap-2">
        <button className="rounded-xl bg-green-800 px-4 py-3 text-white" onClick={()=>navigate("/launch")}>{lang==="hi"?"नया या मौजूदा व्यवसाय":"Start or manage a business"}</button>
        <h1 className="text-2xl font-bold">{t("talk.title")}</h1>
        <div className="h-3 w-28 overflow-hidden rounded-full bg-gray-200" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(q.progress * 100)}>
          <div className="h-full bg-green-700" style={{ width: `${Math.round(q.progress * 100)}%` }} />
        </div>
      </div>

      <ol className="flex flex-col gap-2" aria-label={t("talk.title")}>
        {(turns.data?.turns ?? []).map((tu) => (
          <li key={tu.turn_id} className={`max-w-[85%] rounded-2xl px-4 py-2 text-lg ${tu.role === "founder" ? "self-end bg-green-700 text-white" : "self-start bg-green-50"}`}>
            {tu.text}
          </li>
        ))}
      </ol>

      {pending?.proposed_patch ? (
        <ReadbackCard
          id={pending.proposed_patch.patch_id}
          text={pending.proposed_patch.readback.text}
          audioUrl={pending.proposed_patch.readback.audio_url}
          warnings={pending.proposed_patch.warnings}
          busy={busy}
          onConfirm={(confirm) => decide.mutate({ approve: true, confirm })}
          onWrong={() => decide.mutate({ approve: false, confirm: false })}
        />
      ) : q.done ? (
        <div className="flex flex-col gap-3 rounded-2xl bg-green-50 p-4">
          <p className="text-lg">{t("talk.ready")}</p>
          {run.status === "idle" ? (
            <Button wide icon="🏭" onClick={() => void start(businessId)}>
              {t("build.start")}
            </Button>
          ) : (
            <>
              <BuildProgress run={run} />
              {(run.status === "done" || run.status === "failed") && (
                <Button wide onClick={() => navigate("/home")}>
                  {t("nav.home")}
                </Button>
              )}
            </>
          )}
        </div>
      ) : (
        <div className="flex flex-col gap-2 rounded-2xl bg-green-50 p-4">
          <div className="flex items-start gap-2">
            <p className="flex-1 text-xl font-medium">{q.text}</p>
            <ListenButton id={`q-${q.path}`} text={q.text} url={q.audio_url} />
          </div>
          {q.example && (
            <p className="text-base text-gray-600">
              {t("talk.example")}: {q.example}
            </p>
          )}
          {totalAsked > 0 && (
            <div>
              <p className="text-sm text-gray-600">{t("talk.missing")}</p>
              <ul className="mt-1 flex flex-wrap gap-2">
                {[...new Set(q.missing_fields.map((f) => fieldKey(f) ?? f))].map((k) => (
                  <li key={k} className="rounded-full bg-gray-100 px-3 py-1 text-sm">
                    {k.startsWith("fields.") ? t(k) : k}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {q.skippable && q.path && (
            <Button variant="ghost" disabled={busy} onClick={() => turn.mutate({ skip: q.path! })}>
              {t("talk.skip")}
            </Button>
          )}
        </div>
      )}

      {notice && <p role="status" className="text-center text-lg text-gray-700">{notice}</p>}
      {turn.isError && <ErrorBanner message={turn.error instanceof ApiError ? turn.error.message : t("errors.generic")} />}

      {!pending && !q.done && (
        <div className="flex flex-col gap-3">
          <MicButton onClip={(clip) => turn.mutateAsync({ audio: clip }).then(() => undefined)} onUseKeyboard={() => setTyping(true)} />
          <TextEntry disabled={busy} autoFocus={typing} onSend={(text) => turn.mutate({ text })} />
        </div>
      )}
      <div ref={bottom} />
    </section>
  );
}

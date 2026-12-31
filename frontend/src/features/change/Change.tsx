import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";

import { BuildProgress, RebuildPlanView } from "../../components/BuildProgress";
import { Button } from "../../components/Button";
import { ListenButton } from "../../components/ListenButton";
import { MicButton } from "../../components/MicButton";
import { ReadbackCard } from "../../components/ReadbackCard";
import { ErrorBanner } from "../../components/States";
import { TextEntry } from "../../components/TextEntry";
import { api, ApiError } from "../../lib/api";
import { useRefreshBusiness } from "../../lib/api/queries";
import type { RebuildPlan, TurnResult } from "../../lib/api/types";
import { useBuildRun } from "../../lib/build/useBuildRun";
import { useSession } from "../../lib/session";

type Step =
  | { kind: "ask" }
  | { kind: "readback"; turn: TurnResult }
  | { kind: "plan"; patchId: string; plan: RebuildPlan }
  | { kind: "building"; patchId: string }
  | { kind: "undone" };

// /change — design v3, F3 flow 4: say what changed, approve the readback, see what will be
// remade and what is kept, rebuild, and undo within ten minutes.
export function Change() {
  const { t } = useTranslation();
  const businessId = useSession((s) => s.businessId) as string;
  const refresh = useRefreshBusiness();
  const [step, setStep] = useState<Step>({ kind: "ask" });
  const [notice, setNotice] = useState<string | null>(null);
  const { run, start, reset } = useBuildRun(() => void refresh(businessId));

  const turn = useMutation({
    mutationFn: (f: { text?: string; audio?: Blob }) => api.takeTurn(businessId, { ...f, intent: "change" }),
    onSuccess: (r) => {
      if (r.proposed_patch) {
        setNotice(null);
        setStep({ kind: "readback", turn: r });
      } else {
        setNotice(r.reply?.text ?? t("talk.notUnderstood"));
      }
    },
  });

  const decide = useMutation({
    mutationFn: async ({ approve, confirm }: { approve: boolean; confirm: boolean }) => {
      if (step.kind !== "readback") throw new Error("no readback");
      const id = step.turn.proposed_patch!.patch_id;
      return { id, out: await api.decide(id, { decision: approve ? "approve" : "reject", confirm_warnings: confirm }) };
    },
    onSuccess: ({ id, out }) => {
      void refresh(businessId);
      if (out.rebuild_plan) setStep({ kind: "plan", patchId: id, plan: out.rebuild_plan });
      else {
        setNotice(t("readback.rejected"));
        setStep({ kind: "ask" });
      }
    },
  });

  const undo = useMutation({
    mutationFn: (patchId: string) => api.revert(patchId),
    onSuccess: async () => {
      reset();
      await start(businessId);
      setStep({ kind: "undone" });
    },
  });

  const error = turn.error ?? decide.error ?? undo.error;

  return (
    <section className="flex flex-col gap-4">
      <h1 className="text-2xl font-bold">{t("change.title")}</h1>

      {step.kind === "ask" && (
        <>
          <div className="flex items-start gap-2 rounded-2xl bg-green-50 p-4">
            <p className="flex-1 text-lg">{t("change.prompt")}</p>
            <ListenButton id="change-prompt" text={t("change.prompt")} />
          </div>
          <MicButton onClip={(clip) => turn.mutateAsync({ audio: clip }).then(() => undefined)} />
          <TextEntry disabled={turn.isPending} onSend={(text) => turn.mutate({ text })} />
        </>
      )}

      {step.kind === "readback" && step.turn.proposed_patch && (
        <ReadbackCard
          id={step.turn.proposed_patch.patch_id}
          text={step.turn.proposed_patch.readback.text}
          audioUrl={step.turn.proposed_patch.readback.audio_url}
          warnings={step.turn.proposed_patch.warnings}
          busy={decide.isPending}
          onConfirm={(confirm) => decide.mutate({ approve: true, confirm })}
          onWrong={() => decide.mutate({ approve: false, confirm: false })}
        />
      )}

      {step.kind === "plan" && (
        <div className="flex flex-col gap-3">
          <h2 className="text-xl font-semibold">{t("change.plan")}</h2>
          <RebuildPlanView plan={step.plan} />
          <Button
            wide
            icon="🏭"
            onClick={() => {
              setStep({ kind: "building", patchId: step.patchId });
              void start(businessId);
            }}
          >
            {t("change.apply")}
          </Button>
          <Button wide variant="ghost" icon="↶" disabled={undo.isPending} onClick={() => undo.mutate(step.patchId)}>
            {t("common.undo")}
          </Button>
        </div>
      )}

      {step.kind === "building" && (
        <div className="flex flex-col gap-3">
          <BuildProgress run={run} />
          {(run.status === "done" || run.status === "failed") && (
            <>
              <p className="text-base text-gray-600">{t("change.undoUntil")}</p>
              <Button wide variant="secondary" icon="↶" disabled={undo.isPending} onClick={() => undo.mutate(step.patchId)}>
                {t("common.undo")}
              </Button>
              <Link to="/home" className="text-center text-lg font-semibold text-green-800 underline">
                {t("nav.home")}
              </Link>
            </>
          )}
        </div>
      )}

      {step.kind === "undone" && (
        <div className="flex flex-col gap-3">
          <p role="status" className="text-lg">{t("change.undone")}</p>
          <BuildProgress run={run} />
          <Button wide variant="secondary" onClick={() => setStep({ kind: "ask" })}>
            {t("change.title")}
          </Button>
        </div>
      )}

      {notice && <p role="status" className="text-center text-lg text-gray-700">{notice}</p>}
      {error && <ErrorBanner message={error instanceof ApiError ? error.message : t("errors.generic")} />}
    </section>
  );
}

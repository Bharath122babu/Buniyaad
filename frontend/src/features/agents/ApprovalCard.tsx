import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";

import { Button } from "../../components/Button";
import { ErrorBanner } from "../../components/States";
import { ApiError } from "../../lib/api/client";
import { sendLink, type Approval, type ApprovalDecision, type ApprovalKind } from "../../lib/api/agents";
import { useDecideApproval } from "./queries";

type FieldKey = "to" | "message" | "change" | "command" | "steps" | "question" | "entry" | "request" | "action" | "tool";

// What each kind's main text is called, and where its parts may sit in a structured detail or
// payload. The first key present is shown under the field's label.
const PRIMARY: Record<ApprovalKind, FieldKey> = {
  send_message: "message",
  apply_patch: "change",
  run_command: "command",
  handoff: "steps",
  question: "question",
  confirm_entry: "entry",
  web_request: "request",
  desktop_action: "action",
  browser_action: "action",
  terminal_command: "command",
  file_change: "change",
  recovery: "question",
};
// The decision the main button sends (the server's DECISIONS): a handoff is marked done, the rest
// approved. A question is answered through its own form instead.
const DECISION: Record<Exclude<ApprovalKind, "question">, ApprovalDecision> = {
  send_message: "approve",
  apply_patch: "approve",
  run_command: "approve",
  handoff: "done",
  confirm_entry: "approve",
  web_request: "approve",
  desktop_action: "approve",
  browser_action: "approve",
  terminal_command: "approve",
  file_change: "approve",
  recovery: "approve",
};
const KEYS: Record<FieldKey, string[]> = {
  to: ["to", "recipient", "channel", "phone"],
  message: ["text", "message", "draft", "body"],
  change: ["readback", "summary", "text"],
  command: ["command", "cmd"],
  steps: ["steps", "instructions", "text"],
  question: ["question", "text", "prompt"],
  entry: ["readback", "summary", "text"],
  request: ["url", "query", "text"],
  action: ["action", "summary", "text"],
  tool: ["tool", "tool_name", "name"],
};
// Parts shown before the main text (a message's recipient first; a v5 tool call's tool name, which
// its payload carries beside the arguments).
const LEAD: Partial<Record<ApprovalKind, FieldKey[]>> = {
  send_message: ["to"],
  desktop_action: ["tool"],
  browser_action: ["tool"],
  terminal_command: ["tool"],
  file_change: ["tool"],
};

const present = (o: Record<string, unknown> | undefined, k: string) => o !== undefined && o[k] !== undefined && o[k] !== null;

function Value({ value }: { value: unknown }) {
  if (typeof value === "string") return <p className="whitespace-pre-wrap break-words">{value}</p>;
  if (typeof value === "number" || typeof value === "boolean") return <p>{String(value)}</p>;
  if (Array.isArray(value) && value.every((v) => typeof v === "string")) {
    return (
      <ol className="list-decimal pl-6">
        {value.map((v, i) => (
          <li key={i} className="whitespace-pre-wrap break-words">
            {v}
          </li>
        ))}
      </ol>
    );
  }
  return <pre className="overflow-x-auto whitespace-pre-wrap break-words rounded-lg bg-white p-2 text-sm">{JSON.stringify(value, null, 2)}</pre>;
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1">
      <dt className="text-base font-semibold text-gray-700">{label}</dt>
      <dd className="rounded-xl border border-gray-200 bg-white p-3 text-lg">{children}</dd>
    </div>
  );
}

/**
 * The exact item an agent wants to do. A text detail (what the backend sends) is shown word for
 * word, with the recipient from the payload when it is a message. A structured detail is laid out
 * by kind, and every key is shown, so nothing is left out.
 */
export function ApprovalDetail({ approval }: { approval: Approval }) {
  const { t } = useTranslation();
  const label = (f: FieldKey) => t(`agents.approvals.fields.${f}`);
  const primary = PRIMARY[approval.kind] ?? "message";
  const lead = LEAD[approval.kind] ?? [];
  const { detail, payload } = approval;

  if (typeof detail === "string") {
    const extras = lead.flatMap((f) => {
      const key = KEYS[f].find((k) => present(payload, k));
      return key === undefined || detail.includes(String(payload![key])) ? [] : [{ f, value: payload![key] }];
    });
    return (
      <dl className="flex flex-col gap-2">
        {extras.map(({ f, value }) => (
          <Row key={f} label={label(f)}>
            <Value value={value} />
          </Row>
        ))}
        <Row label={label(primary)}>
          <Value value={detail} />
        </Row>
      </dl>
    );
  }

  const used = new Set<string>();
  const main = [...lead, primary].flatMap((f) => {
    const key = KEYS[f].find((k) => present(detail, k) && !used.has(k));
    if (key === undefined) return [];
    used.add(key);
    return [{ f, key }];
  });
  const rest = Object.keys(detail ?? {}).filter((k) => !used.has(k) && present(detail, k));
  return (
    <dl className="flex flex-col gap-2">
      {main.map(({ f, key }) => (
        <Row key={key} label={label(f)}>
          <Value value={detail[key]} />
        </Row>
      ))}
      {rest.map((k) => (
        <Row key={k} label={k}>
          <Value value={detail[k]} />
        </Row>
      ))}
    </dl>
  );
}

/**
 * The link that sends an approved message from her own app (WhatsApp or mail). Nothing was sent by
 * the agents; only a wa.me or mailto link is ever shown (see `sendLink`).
 */
export function SendLink({ approval }: { approval: Approval }) {
  const { t } = useTranslation();
  const link = sendLink(approval);
  if (link === null) return null;
  return (
    <div className="flex flex-col gap-1">
      <a
        href={link}
        target="_blank"
        rel="noopener noreferrer"
        className="flex min-h-12 items-center justify-center rounded-2xl bg-green-700 px-5 text-lg font-semibold text-white hover:bg-green-800"
      >
        <span aria-hidden="true">📤&nbsp;</span>
        {link.startsWith("mailto:") ? t("agents.approvals.openMail") : t("agents.approvals.openWhatsApp")}
      </a>
      <p className="text-base text-gray-700">{t("agents.approvals.notSentYet")}</p>
    </div>
  );
}

/**
 * One approval (`rejectLabel` renames the reject button, as the office's "Decline"). While pending it has its decision buttons, and nothing runs until the founder
 * presses one; once decided it shows what came of it (for a message, the link that sends it).
 */
export function ApprovalCard({ approval, showGoalLink = false, rejectLabel }: { approval: Approval; showGoalLink?: boolean; rejectLabel?: string }) {
  const { t } = useTranslation();
  const decide = useDecideApproval();
  const [answer, setAnswer] = useState("");
  const base = { approvalId: approval.approval_id, goalId: approval.goal_id, runId: approval.run_id ?? null };
  const busy = decide.isPending;
  const pending = approval.status === "pending";
  const kind = approval.kind;

  return (
    <article aria-label={approval.title} className="flex flex-col gap-3 rounded-2xl border-2 border-green-700 bg-green-50 p-4">
      <div>
        <p className="text-base font-medium text-green-800">{t(`agents.approvals.kinds.${kind}`, { defaultValue: kind })}</p>
        <h3 className="text-xl font-bold">{approval.title}</h3>
      </div>
      <ApprovalDetail approval={approval} />

      {!pending ? (
        <>
          <p className="text-base font-semibold text-gray-700">{t(`agents.approvals.decided.${approval.status}`, { defaultValue: approval.status })}</p>
          <SendLink approval={approval} />
        </>
      ) : kind === "question" ? (
        <form
          className="flex flex-col gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            const v = answer.trim();
            if (v) decide.mutate({ ...base, decision: "approve", answer: v });
          }}
        >
          <label className="flex flex-col gap-1 text-lg">
            <span className="font-semibold">{t("agents.approvals.answerLabel")}</span>
            <textarea
              value={answer}
              onChange={(e) => setAnswer(e.target.value)}
              rows={3}
              maxLength={2000}
              className="rounded-2xl border-2 border-gray-300 bg-white p-3 text-lg"
            />
          </label>
          <Button type="submit" wide disabled={busy || !answer.trim()}>
            {t("agents.approvals.primary.question")}
          </Button>
          <Button wide variant="secondary" disabled={busy} onClick={() => decide.mutate({ ...base, decision: "reject" })}>
            {rejectLabel ?? t("agents.approvals.reject")}
          </Button>
        </form>
      ) : (
        <div className="grid grid-cols-2 gap-2">
          <Button icon="✔" disabled={busy} onClick={() => decide.mutate({ ...base, decision: DECISION[kind] ?? "approve" })}>
            {t(`agents.approvals.primary.${kind}`, { defaultValue: t("agents.approvals.approve") })}
          </Button>
          <Button variant="secondary" icon="✕" disabled={busy} onClick={() => decide.mutate({ ...base, decision: "reject" })}>
            {rejectLabel ?? t("agents.approvals.reject")}
          </Button>
        </div>
      )}
      {showGoalLink && approval.goal_id && (
        <Link to={`/agents/goals/${encodeURIComponent(approval.goal_id)}`} className="flex min-h-12 items-center justify-center text-lg font-medium text-green-800 underline">
          {t("agents.approvals.openGoal")}
        </Link>
      )}
      {/* A refusal is shown as the server words it (for example: an Aadhaar or bank number in an answer). */}
      {decide.isError && <ErrorBanner message={decide.error instanceof ApiError ? decide.error.message : t("errors.generic")} />}
    </article>
  );
}

import { useState } from "react";
import template from "../../../../docs/service-desk-plan.md?raw";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { useSession } from "../../lib/session";
import { createTransport } from "../../lib/api/client";

type Step = {
  station: string;
  team: string;
  state: string;
  attempt: number;
  warning?: boolean;
  history: string[];
  output?: string;
  tokens?: number;
  seconds?: number;
};
type Plan = {
  id: string;
  document: string;
  stamp: string;
  steps: Step[];
  status: string;
};
type Data = {
  library: { id: string; name: string; stamp: string }[];
  teams: Record<string, string>;
  plans: Plan[];
};
const { json } = createTransport({
  getToken: () => useSession.getState().token,
});
const panel =
  "rounded-2xl bg-white border border-slate-200 p-5 space-y-4 min-w-0";
const btn =
  "rounded-lg px-4 py-2 border border-slate-300 hover:bg-slate-100 disabled:opacity-50";
const primary =
  "rounded-lg px-4 py-2 bg-emerald-800 text-white font-semibold disabled:opacity-50";
export function PlanBoard() {
  const id = useSession((s) => s.businessId);
  return id ? (
    <Workspace key={id} id={id} />
  ) : (
    <Link className="block p-8 underline" to="/launch">
      Choose a business first →
    </Link>
  );
}
function Workspace({ id }: { id: string }) {
  const loc = useLocation(),
    nav = useNavigate(),
    library = loc.pathname === "/library";
  const base = "/v1/businesses/" + encodeURIComponent(id) + "/plan-board";
  const state = useQuery({
    queryKey: ["plans", id],
    queryFn: () => json<Data>("GET", base),
    refetchInterval: (q) =>
      q.state.data?.plans.some((x) => x.status === "running") ? 2500 : 15000,
  });
  const data = state.data;
  const [chosen, choose] = useState(""),
    [text, paste] = useState(""),
    [title, name] = useState("Plan.md"),
    [teams, select] = useState<string[]>([]),
    [busy, lock] = useState(false),
    [msg, say] = useState(""),
    [selected, inspect] = useState(""),
    [pending, stage] = useState<File[]>([]);

  const doc =
    new URLSearchParams(loc.search).get("document") ||
    chosen ||
    data?.library[0]?.id ||
    "";
  const preview = useQuery({
    queryKey: ["plan-document", id, doc],
    enabled: !!doc,
    queryFn: () => json<{ body: string }>("GET", base + "/documents/" + doc),
  });
  const plan = data?.plans.find((p) => p.id === selected) ?? data?.plans[0];
  const running = data?.plans.some((p) => p.status === "running");
  async function act(fn: () => Promise<void>) {
    lock(true);
    say("");
    try {
      await fn();
    } catch (e) {
      say(
        e instanceof Error
          ? e.message
          : "Request failed. Check the connection.",
      );
    } finally {
      await state.refetch();
      lock(false);
    }
  }
  async function upload(filename: string, body: string) {
    if (
      !/\.(txt|md)$/i.test(filename) ||
      filename.length > 180 ||
      !body.trim() ||
      body.length > 12000 ||
      body.includes("\0")
    )
      throw Error(
        "Use a nonempty .md or .txt file up to 12,000 characters and a name up to 180 characters.",
      );
    const out = await json<{ id: string }>("POST", base + "/documents", {
      name: filename,
      body,
    });
    choose(out.id);
    nav("/library", { replace: true });
  }
  function pick(input: HTMLInputElement) {
    const files = Array.from(input.files ?? []);
    input.value = "";
    const ok = files.filter(
      (f) =>
        /\.(txt|md)$/i.test(f.name) &&
        f.size <= 48000 &&
        !(f.webkitRelativePath || f.name)
          .split("/")
          .some((s) => s.startsWith(".") || s === "node_modules"),
    );
    stage(ok.slice(0, 20));
    say(
      "Review the selection before saving. " +
        (files.length - Math.min(ok.length, 20)) +
        " skipped.",
    );
  }
  const link = (path: string, heading: string) => (
    <Link
      className={
        "px-3 py-2 rounded-lg " +
        (loc.pathname === path
          ? "bg-emerald-200 text-slate-950"
          : "hover:bg-slate-700")
      }
      to={path}
    >
      {heading}
    </Link>
  );
  return (
    <main className="min-h-screen bg-slate-50 text-slate-900">
      <nav className="bg-slate-900 text-white flex gap-1 flex-wrap items-center p-4">
        <strong className="px-3">Buniyaad</strong>
        {link("/office", "Office")}
        {link("/projects#inbox", "Inbox")}
        {link("/library", "Library")}
        {link("/planboard", "Plan Board")}
        {link("/studio/" + id + "/summary", "Summary")}
      </nav>
      <div className="max-w-6xl mx-auto p-4 md:p-7 space-y-5">
        <h1 className="text-3xl font-bold">
          {library ? "Document library" : "Plan Board"}
        </h1>
        {state.isError && (
          <p role="alert">
            Could not refresh this business. Check your connection.
          </p>
        )}
        {state.isLoading && <p>Opening workspace…</p>}
        {msg && (
          <p role="status" className="rounded-lg bg-amber-100 p-3">
            {msg}
          </p>
        )}
        {data && (
          <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
            <aside className="space-y-4 min-w-0">
              {library && (
                <section className={panel}>
                  <h2 className="text-lg font-bold">Add documents</h2>
                  <button
                    className={btn}
                    disabled={busy}
                    onClick={() =>
                      void act(async () => {
                        await upload("service-desk-plan.md", template);
                        say(
                          "SaaS launch brief saved. Review it before sharing.",
                        );
                      })
                    }
                  >
                    Save included SaaS plan
                  </button>
                  <p className="text-sm">
                    Markdown or plain text · 12,000 characters each · up to 20
                    files. Only save documents you can share with this business.
                  </p>
                  <label className="block">
                    Choose files
                    <input
                      className="block max-w-full"
                      type="file"
                      multiple
                      accept=".txt,.md"
                      onChange={(e) => pick(e.target)}
                    />
                  </label>
                  <label className="block">
                    Choose folder
                    <input
                      ref={(node) => {
                        node?.setAttribute("webkitdirectory", "");
                      }}
                      className="block max-w-full"
                      type="file"
                      multiple
                      onChange={(e) => pick(e.target)}
                    />
                  </label>
                  {pending.map((f) => (
                    <button
                      key={f.webkitRelativePath || f.name}
                      className="block break-all text-left text-sm"
                      onClick={() => stage(pending.filter((x) => x !== f))}
                    >
                      × Remove {f.webkitRelativePath || f.name}
                    </button>
                  ))}
                  {!!pending.length && (
                    <button
                      className={primary}
                      disabled={busy}
                      onClick={() =>
                        void act(async () => {
                          for (const f of pending) {
                            const body = new TextDecoder("utf-8", {
                              fatal: true,
                            }).decode(await f.arrayBuffer());
                            await upload(f.webkitRelativePath || f.name, body);
                            stage((old) => old.filter((x) => x !== f));
                          }
                          say("Saved in Library.");
                        })
                      }
                    >
                      Save {pending.length} files
                    </button>
                  )}
                  <hr />
                  <label className="block">
                    Document name
                    <input
                      className="w-full border rounded-lg p-2"
                      value={title}
                      onChange={(e) => name(e.target.value)}
                    />
                  </label>
                  <textarea
                    aria-label="Paste document"
                    placeholder="Paste a brief or write a new plan…"
                    className="w-full border rounded-lg p-3"
                    rows={5}
                    maxLength={12000}
                    value={text}
                    onChange={(e) => paste(e.target.value)}
                  />
                  <button
                    disabled={busy || !text.trim()}
                    className={primary}
                    onClick={() =>
                      void act(async () => {
                        await upload(title, text);
                        paste("");
                        say("Saved in Library.");
                      })
                    }
                  >
                    Save document
                  </button>
                </section>
              )}
              <section className={panel}>
                <h2 className="font-bold">
                  {library ? "Saved documents" : "1 · Choose a brief"}
                </h2>
                {!data.library.length ? (
                  <Link className="underline" to="/library">
                    Save a document in Library first
                  </Link>
                ) : (
                  <select
                    className="w-full border rounded-lg p-2"
                    aria-label="Document"
                    value={doc}
                    onChange={(e) => {
                      choose(e.target.value);
                      nav(loc.pathname, { replace: true });
                    }}
                  >
                    {data.library.map((d) => (
                      <option key={d.id} value={d.id}>
                        {d.name} · {new Date(d.stamp).toLocaleString()}
                      </option>
                    ))}
                  </select>
                )}
                {!library && (
                  <>
                    <h2 className="font-bold">2 · Assign departments</h2>
                    {Object.entries(data.teams).map(([k, v]) => (
                      <label key={k} className="block">
                        <input
                          type="checkbox"
                          checked={teams.includes(k)}
                          onChange={(e) =>
                            select(
                              e.target.checked
                                ? [...teams, k]
                                : teams.filter((x) => x !== k),
                            )
                          }
                        />{" "}
                        {v}
                      </label>
                    ))}
                    <button
                      className={btn}
                      onClick={() => select(Object.keys(data.teams))}
                    >
                      Select all
                    </button>
                    <p className="text-sm">
                      The live provider receives this document and relevant
                      handoffs. The Orchestrator shares the plan and final draft
                      with company memory. Department drafts stay in their own
                      streams and go to the Orchestrator. Review sensitive text
                      first.
                    </p>
                    <button
                      disabled={
                        !preview.data || busy || !teams.length || running
                      }
                      className={primary}
                      onClick={() =>
                        void act(async () => {
                          const p = await json<{ id: string }>("POST", base, {
                            document: doc,
                            teams,
                          });
                          inspect(p.id);
                          say("Planning started. You can leave this page.");
                        })
                      }
                    >
                      Start live plan
                    </button>
                  </>
                )}
              </section>
            </aside>
            <div className="space-y-5 min-w-0">
              {doc && (
                <details key={doc} className={panel} open={library || !plan}>
                  <summary className="cursor-pointer font-semibold break-all">
                    Selected brief ·{" "}
                    {data.library.find((d) => d.id === doc)?.name}
                  </summary>
                  <p className="whitespace-pre-wrap break-words">
                    {preview.data?.body ??
                      (preview.isError ? "Cannot open document" : "Opening…")}
                  </p>
                  {library && (
                    <Link
                      className={primary + " inline-block"}
                      to={"/planboard?document=" + doc}
                    >
                      Use on Plan Board →
                    </Link>
                  )}
                </details>
              )}
              {!library && plan && (
                <section className={panel}>
                  <select
                    aria-label="Recent plans"
                    className="max-w-full border rounded-lg p-2"
                    value={plan.id}
                    onChange={(e) => inspect(e.target.value)}
                  >
                    {data.plans.map((p) => (
                      <option key={p.id} value={p.id}>
                        {data.library.find((d) => d.id === p.document)?.name} ·{" "}
                        {new Date(p.stamp).toLocaleString()} · {p.status}
                      </option>
                    ))}
                  </select>
                  <div className="flex justify-between flex-wrap gap-2 items-center">
                    <strong aria-live="polite">
                      {plan.steps.filter((s) => s.state === "done").length} /{" "}
                      {plan.steps.length} handoffs · {plan.status}
                    </strong>
                    {plan.status !== "completed" && (
                      <button
                        className={btn}
                        disabled={
                          busy || (running && plan.status !== "running")
                        }
                        onClick={() =>
                          void act(async () => {
                            await json(
                              "POST",
                              base +
                                "/" +
                                plan.id +
                                "/" +
                                (plan.status === "running" ? "stop" : "resume"),
                            );
                          })
                        }
                      >
                        {plan.status === "running"
                          ? "Stop plan"
                          : "Resume unfinished work"}
                      </button>
                    )}
                  </div>
                  {plan.status === "completed" && (
                    <article className="rounded-xl bg-emerald-50 p-4">
                      <h2 className="font-bold">
                        Founder review · also in Inbox
                      </h2>
                      <p className="whitespace-pre-wrap break-words">
                        {plan.steps.at(-1)?.output}
                      </p>
                    </article>
                  )}
                  <p className="text-sm text-slate-600">
                    One writer per department. A slow desk gets a warning after
                    40 seconds and a replacement worker after 80 seconds. Each
                    desk keeps its role.
                  </p>
                  {plan.steps.map((s, i) => (
                    <details className="border-t pt-3" key={plan.id + i}>
                      <summary className="cursor-pointer">
                        <strong>{s.station}</strong> ·{" "}
                        {data.teams[s.team] || "Company"}{" "}
                        <span className="text-emerald-800">
                          {plan.status !== "running" && s.state === "working"
                            ? "interrupted"
                            : s.state}
                        </span>{" "}
                        {s.attempt > 1 && " · reassigned"}{" "}
                        {s.warning &&
                          s.state === "working" &&
                          " · slow response"}
                      </summary>
                      <p className="mt-3 text-sm">
                        Reads ·{" "}
                        {i === 0
                          ? "Founder brief"
                          : i === plan.steps.length - 1
                            ? "Department drafts from every assigned desk"
                            : [
                                "Orchestrator",
                                ...plan.steps
                                  .slice(1, i)
                                  .filter((x) => x.team === s.team)
                                  .slice(-3)
                                  .map((x) => x.station),
                              ].join(" → ")}
                      </p>
                      <p className="text-sm">
                        Writes · {data.teams[s.team] || "Company"} memory
                      </p>
                      <p className="text-xs text-slate-600 my-2">
                        {s.history.join(" → ")}{" "}
                        {s.tokens != null &&
                          " · " + s.tokens + " tokens · " + s.seconds + "s"}
                      </p>
                      <p className="whitespace-pre-wrap break-words">
                        {s.output}
                      </p>
                    </details>
                  ))}
                </section>
              )}
              {!library && !plan && (
                <section className={panel}>
                  <h2 className="font-bold">How work moves</h2>
                  <p>Orchestrator → selected departments → founder review</p>
                  <p>
                    Each desk reads the brief, the assignment and recent
                    handoffs from its department. Open a desk to inspect its
                    draft. Planning does not send messages, edit project files
                    or deploy software.
                  </p>
                </section>
              )}
            </div>
          </div>
        )}
      </div>
    </main>
  );
}

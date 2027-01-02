import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  runtimeApi as api,
  type RunEvent,
  isRunFinished,
} from "../../lib/api/runtime";
import { useSession } from "../../lib/session";
import { download } from "./hud/Inbox";
import "./floor.css";
import { missingPrices } from "./priceReview";

type Box = {
  id: string;
  name: string;
  goal: string;
  items: { id: number; agent: string; body: string }[];
};
type Board = {
  boxes: Box[];
  runs: {
    id: string;
    text: string;
    status: string;
    answer: string;
    error: string;
  }[];
  workspace: string | null;
  operator: boolean;
  provider: string;
  chatgpt?: boolean;
  daily_limit: number;
};
const samples = [
  [
    "Launch company",
    "/launch UrbanThread | Our cotton collection is here. Visit our store this weekend. | 45000 | 27800",
  ],
  [
    "Marketing post",
    "/post UrbanThread | New cotton collection available this weekend.",
  ],
  ["Finance report", "/money UrbanThread | 45000 | 27800"],
  ["Draft email", "/email UrbanThread | Our new collection is available now."],
  ["Build ZIP", "/build UrbanThread"],
  ["Handoff", "/relay Engineering Lead -> Backend Builder | Check validation"],
  ["Talk to an agent", "/ask Scribe What is ready for review?"],
];
function sendFile(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result).split(",")[1] || "");
    r.onerror = () => reject(Error("Could not read image"));
    r.readAsDataURL(file);
  });
}
function format(e: RunEvent) {
  const d = e.data ?? {};
  const detail =
    e.kind === "terminal_line"
      ? d.text
      : e.kind === "tool_started"
        ? "$ " + d.tool + " " + JSON.stringify(d.args ?? {})
        : e.kind === "tool_finished"
          ? d.tool +
            " · " +
            (d.ok ? "OK" : d.error || "blocked") +
            " · " +
            d.ms +
            " ms" +
            (d.tool === "terminal.run" || d.tool === "tests.run"
              ? "\n" + JSON.stringify(d.result)
              : "")
          : e.kind === "message_sent"
            ? "→ " + d.to + " · " + d.summary
            : e.kind === "task_started"
              ? "Started"
              : e.kind === "task_finished"
                ? d.summary || d.state
                : e.kind === "run_finished"
                  ? d.status
                  : e.kind === "model_called"
                    ? "Model · " + JSON.stringify(d).slice(0, 180)
                    : e.kind === "approval_requested"
                      ? "Waiting for your approval"
                      : e.kind === "report_dropped"
                        ? "Inbox · " + d.title
                        : "";
  return detail
    ? e.at.slice(11, 19) + "  " + (e.agent || "Office") + "  " + String(detail)
    : "";
}
export function Floor({
  tab = "Orders",
  close,
  initial = "",
}: {
  tab?: string;
  close?: () => void;
  initial?: string;
}) {
  const { token, businessId } = useSession();
  const [page, view] = useState(tab),
    [box, choose] = useState("shared"),
    [text, edit] = useState(initial),
    [id, focus] = useState(""),
    [status, note] = useState(""),
    [busy, lock] = useState(false),
    [paced, slow]=useState(false), [assisted,assist]=useState(false), [purpose,aim]=useState(""),
    [photo, attach] = useState<File>(),
    [code, pair] = useState(""),
    [session, watch] = useState("");
  const input = useRef<HTMLInputElement>(null);
  const business = businessId || "";
  async function request<T>(route: string, body?: unknown): Promise<T> {
    const response = await fetch("/v1/factory/" + route, {
      method: body ? "POST" : "GET",
      headers: {
        Authorization: "Bearer " + token,
        "Content-Type": "application/json",
      },
      body: body ? JSON.stringify(body) : undefined,
    });
    const data = await response.json();
    if (!response.ok)
      throw Error(
        typeof data.detail === "string"
          ? data.detail
          : "Request failed. Check your session and input.",
      );
    return data;
  }
  const board = useQuery({
    queryKey: ["factory", business],
    queryFn: () =>
      request<Board>("board?business_id=" + encodeURIComponent(business)),
    refetchInterval: 2500,
    retry: false,
  });
  const runs = board.data?.runs || [];
  const account = useQuery({
    queryKey: ["chatgpt-account"],
    enabled: Boolean(board.data?.chatgpt && window.astra),
    queryFn: () => window.astra!.chatgpt("status"),
    retry: false,
  });
  const [usePlan, setUsePlan] = useState(false);
  const connected = account.data?.allowed && account.data.model;
  async function manage(action: "login" | "disconnect" | "usage") {
    await act(async () => {
      if (action !== "usage") {
        assist(false);
        setUsePlan(false);
      }
      try {
        await window.astra!.chatgpt(action);
      } catch {
        note("Check your ChatGPT sign-in and plan access, then try again.");
      }
      await account.refetch();
    });
  }
  const active = id || runs[0]?.id || "";
  const run = useQuery({
    queryKey: ["floor-run", active],
    queryFn: () => api.run(active),
    enabled: !!active,
    refetchInterval: (q) =>
      isRunFinished(q.state.data?.status) ? false : 1300,
  });
  const events = useQuery({
    queryKey: ["floor-events", active],
    queryFn: () => api.runEvents(active, 0, undefined, 1000),
    enabled: !!active && page === "Terminal",
    refetchInterval: 1800,
  });
  const reports = useQuery({
    queryKey: ["floor-files", business, active, run.data?.status],
    queryFn: api.reports,
    enabled: !!active,
    refetchInterval: isRunFinished(run.data?.status) ? false : 2200,
  });
  const devices = useQuery({
    queryKey: ["floor-devices", business],
    queryFn: api.devices,
    enabled: page === "Terminal",
    refetchInterval: 2500,
  });
  const output = useQuery({
    queryKey: ["floor-output", session, business],
    queryFn: () => api.terminalOutput(session, 0),
    enabled: !!session && page === "Terminal",
    refetchInterval: 1000,
    retry: false,
  });
  const selected = board.data?.boxes.find((b) => b.id === box);
  const files = (reports.data || []).filter((r) => r.run_id === active);
  const caption = files.find(f=>f.title==="caption.md");
  const preview = useQuery({
    queryKey: ["caption-review", business, active, caption?.id],
    enabled: page==="Delivery" && !!caption,
    queryFn: async () => (await api.reportFile(caption!.id)).text(),
    staleTime: Infinity,
  });
  const brief = runs.find(r=>r.id===active)?.text.split("|")[1] ?? "";
  const missing = missingPrices(brief, preview.data ?? "");
  const tasks = (run.data?.tasks || []).filter((t) => t.parent_id);
  const log = useRef<HTMLPreElement>(null);
  const lines = events.data?.map(format).filter(Boolean).join("\n");
  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [lines, output.data?.text, page]);
  async function act(fn: () => Promise<void>) {
    if (busy) return;
    lock(true);
    note("");
    try {
      await fn();
    } catch (e) {
      note(e instanceof Error ? e.message : "Could not complete request");
    } finally {
      lock(false);
    }
  }
  async function submit(value = text) {
    const command = value.trim();
    if (!command) return;
    await act(async () => {
      let rid = "";
      if (/^\/(launch|build|post|money|email)\b/i.test(command)) {
        if (photo && photo.size > 3000000)
          throw Error("Choose a photo under 3 MB.");
        const result = await request<{ run_id: string }>("order", {
          business_id: business,
          text: command,
          paced, assisted:assisted&&/^\/(post|launch|email)\b/i.test(command),public_goal:purpose,
          chatgpt: usePlan && assisted && /^\/(post|launch|email)\b/i.test(command),
          photo: photo ? await sendFile(photo) : undefined,
        });
        rid = result.run_id;
      } else {
        if (photo) throw Error("Use /post or /launch with your photo.");
        const result = await api.command(command, business);
        if (!result.ok) throw Error(result.message);
        rid = String(result.result.run_id || "");
        if (!rid) note(result.message);
      }
      if (rid && paced && close && command.startsWith("/launch ")){close();return}
      if (rid) {
        focus(rid);
        watch("");
        view("Terminal");
      }
      edit("");
      if (usePlan) {
        assist(false);
        setUsePlan(false);
      }
      attach(undefined);
      if (input.current) input.current.value = "";
      await board.refetch();
    });
  }
  const tabs = ["Orders", "Memory", "Terminal", "Delivery"];
  const pick = (v: string) => {
    edit(v);
    view("Orders");
    note("");
  };
  return (
    <div
      className={"factory " + (close ? "overlay" : "standalone")}
      role={close ? "dialog" : "main"}
      aria-label="Company floor"
      onKeyDown={(e) => {
        if (e.key === "Escape" && close) {
          e.stopPropagation();
          close();
        }
      }}
    >
      <div className="frame">
        <header>
          <strong>✳ Buniyaad　/　Company floor</strong>
          <div>
            {close ? (
              <button onClick={close}>Return to office ×</button>
            ) : (
              <a href="/office">3D office</a>
            )}{" "}
            <a href="/projects">Local projects ↗</a>
          </div>
        </header>
        <nav>
          {tabs.map((v) => (
            <button
              key={v}
              aria-pressed={page === v}
              onClick={() => {
                view(v);
                note("");
              }}
            >
              {v}
            </button>
          ))}
          <small>
            {board.data?.provider || "Connecting"} ·{" "}
            {board.data?.workspace
              ? "Server folder · " + board.data.workspace
              : "Built-in skills available"}
          </small>
        </nav>
        {board.isError && (
          <p role="alert">
            Unable to load the company.{" "}
            <button onClick={() => void board.refetch()}>Reconnect</button>
          </p>
        )}
        {status && <p role="status">{status}</p>}
        <div className="columns">
          <section>
            {page === "Orders" && (
              <>
                <small>FOUNDER DESK</small>
                <h1>What should your team deliver?</h1>
                {board.data?.chatgpt && window.astra && (
                  <div className="photo">
                    {account.data?.connected && <p>{account.data.account} · {connected
                      ? "ChatGPT plan available" : "Check plan access and model availability"}</p>}
                    {!connected && <button disabled={busy} onClick={() => void manage("login")}>
                      Sign in with ChatGPT
                    </button>}
                    {!connected && <p>Allow plan usage to draft posts and emails with your ChatGPT account.</p>}
                    {account.data?.connected && <>
                      <button disabled={busy} onClick={() => void manage("usage")}>Manage usage</button>
                      <button disabled={busy} onClick={() => void manage("disconnect")}>Disconnect</button>
                    </>}
                  </div>
                )}
                <p>
                  Choose a task, then edit the example before starting. Launch
                  uses all five departments and produces a ZIP. By default there are no external
                  posts, email or API calls for the built-in launch.
                </p>
                <div className="chips">
                  {samples.map(([label, value]) => (
                    <button key={label} onClick={() => pick(value!)}>
                      {label}
                    </button>
                  ))}
                </div>
                <textarea
                  autoFocus
                  aria-label="Company order"
                  placeholder="Describe a goal or select a task above…"
                  value={text}
                  onChange={(e) => edit(e.target.value)}
                />
                {/^\/(post|launch)\b/i.test(text) && (
                  <div className="photo">
                    <label>
                      Marketing photo · optional, up to 3 MB{" "}
                      <input
                        type="file"
                        ref={input}
                        accept="image/jpeg,image/png,image/webp"
                        onChange={(e) => attach(e.target.files?.[0])}
                      />
                    </label>
                    <p>
                      Selected photos are stored in your Inbox and included in
                      the marketing ZIP. No automatic publishing.
                    </p>
                  </div>
                )}
                {/^\/(launch|post|email)\b/i.test(text) && (connected || board.data?.provider!=="scripted") && <div className="photo">
                 {connected && <label><input type="checkbox" checked={assisted && usePlan}
                   onChange={e=>{setUsePlan(e.target.checked);assist(e.target.checked)}}/> Use my ChatGPT plan for public drafts · {connected}</label>}
                 {board.data?.provider !== "scripted" && <label><input type="checkbox" checked={assisted && !usePlan}
                   onChange={e=>{setUsePlan(false);assist(e.target.checked)}}/> Use {board.data?.provider} for public drafts</label>}
                 {assisted&&<><p>Send the brand, announcement and this public goal to the configured provider. One logical call per draft, plus any provider retries. Photos and financial inputs stay out of draft calls.</p><input style={{width:"100%"}} maxLength={500} value={purpose} placeholder="Public goal, e.g. invite families to opening day" onChange={e=>aim(e.target.value)}/></>}
                 </div>}
                {/^\/launch\b/i.test(text)&&<label style={{display:"block",marginBottom:14}}><input type="checkbox" checked={paced} onChange={e=>slow(e.target.checked)}/> Presentation mode · hold each station for 3.5 seconds so you can watch the office</label>}
                {photo && (
                  <button
                    onClick={() => {
                      attach(undefined);
                      if (input.current) input.current.value = "";
                    }}
                  >
                    Remove {photo.name}
                  </button>
                )}
                {/^\/(launch|money)\b/i.test(text) && (
                  <p>
                    Final two numbers are revenue and expenses in INR. Replace
                    both sample values.
                  </p>
                )}
                <button
                  className="primary"
                  disabled={busy || !text.trim()}
                  onClick={() => void submit()}
                >
                  Start work →
                </button>
                <details>
                  <summary>Commands and permissions</summary>
                  <pre>
                    {
                      "/goal marketing Reach new customers\n/note finance Use net revenue\n/share Launch date is Friday\n/read operations\n/assign Content Writer Draft a caption\n/relay Marketing Lead -> Content Writer | Draft launch copy\n/route Build an inventory dashboard\n/assemble Build a dashboard (configured workspace required)\n/stop RUN_ID\n\n3D office shortcuts\n/talk Scribe    /call Scribe    /go Engineering Lead"
                    }
                  </pre>
                </details>
              </>
            )}
            {page === "Memory" && (
              <>
                <small>BUSINESS MEMORY</small>
                <h1>Department goals</h1>
                <p>
                  Each agent receives its department’s latest goal and recent
                  notes, plus shared context. The founder can inspect every box.
                  Keep credentials and personal data out.
                </p>
                <div className="boxes">
                  {board.data?.boxes.map((b) => (
                    <button
                      aria-pressed={box === b.id}
                      key={b.id}
                      onClick={() => {
                        choose(b.id);
                        edit("");
                      }}
                    >
                      <strong>{b.name}</strong>
                      <p>{b.goal || "Set a goal"}</p>
                      <small>{b.items.length} recent entries</small>
                    </button>
                  ))}
                </div>
                <h2>{selected?.name}</h2>
                <textarea
                  aria-label="Memory entry"
                  value={text}
                  onChange={(e) => edit(e.target.value)}
                  maxLength={1000}
                  placeholder="Add a goal or a note…"
                />
                <button
                  className="primary"
                  disabled={!text.trim() || busy}
                  onClick={() => void submit("/goal " + box + " " + text)}
                >
                  Set goal
                </button>{" "}
                <button
                  disabled={!text.trim() || busy}
                  onClick={() => void submit("/note " + box + " " + text)}
                >
                  Add note
                </button>
                {selected?.items.map((i) => (
                  <p key={i.id}>
                    <strong>{i.agent}</strong>　{i.body}
                  </p>
                ))}
              </>
            )}
            {page === "Terminal" && (
              <>
                <small>LIVE EXECUTION</small>
                <h1>{run.data?.status?.replace("_", " ") || "Ready"}</h1>
                <p>
                  Run events include tool calls and subprocess output. Live
                  shells appear for authorized operators. Desktop CLI output
                  stays in Local projects.
                </p>
                {devices.data?.operator && (
                  <select
                    aria-label="Terminal session"
                    value={session}
                    onChange={(e) => watch(e.target.value)}
                  >
                    <option value="">Run event log</option>
                    {devices.data.terminal.sessions.map((t) => (
                      <option value={t.id} key={t.id}>
                        {t.name} · {t.cwd}
                      </option>
                    ))}
                  </select>
                )}
                <pre ref={log} className="console">
                  {session
                    ? output.data?.text || "Waiting for shell output…"
                    : lines || "Select a run or start a work order."}
                </pre>
                {run.data?.error && <p role="alert">{run.data.error}</p>}
                {active && (
                  <>
                    <a href={"/workbench/runs/" + active}>Inspect run ↗</a>{" "}
                    {!isRunFinished(run.data?.status) && (
                      <button
                        onClick={() =>
                          void act(async () => {
                            await api.cancelRun(active);
                            await run.refetch();
                          })
                        }
                      >
                        Stop run
                      </button>
                    )}{" "}
                    <button onClick={() => view("Delivery")}>
                      View files ({files.length})
                    </button>
                  </>
                )}
                <details>
                  <summary>Show in VS Code terminal</summary>
                  <p>
                    Open the project folder in VS Code. Run Tasks → Run Task →
                    Buniyaad · Monitor office. Choose port {location.port}. Paste
                    the one-time code at the hidden prompt. Read-only access to
                    company tool events and built-in build output for 30
                    minutes.
                  </p>
                  <button
                    onClick={() =>
                      void act(async () =>
                        pair(
                          (
                            await request<{ code: string }>(
                              "ticket?business_id=" +
                                encodeURIComponent(business),
                              {},
                            )
                          ).code,
                        ),
                      )
                    }
                  >
                    Get pairing code
                  </button>
                  {code && <code> {code} · valid 2 minutes</code>}
                </details>
                <h2>Agent budgets</h2>
                {tasks.map((t) => (
                  <p key={t.task_id}>
                    <strong>{t.agent}</strong> · {t.state} ·{" "}
                    {t.spent.tool_calls}/{t.budget.tool_calls} calls ·{" "}
                    {t.spent.tokens}/{t.budget.tokens} tokens
                  </p>
                ))}
              </>
            )}
            {page === "Delivery" && (
              <>
                <small>RUN ATTACHMENTS</small>
                <h1>Ready for review</h1>
                <p>
                  {run.data?.error ||
                    String(
                      run.data?.answer || "Files appear as stations finish.",
                    )}
                </p>
                {caption && preview.data && (
                  <article style={{padding:16, border:"1px solid #94a3b8",borderRadius:12,marginBottom:16}}>
                    <strong>Draft for review · unpublished</strong>
                    <p style={{whiteSpace:"pre-wrap",fontSize:20,lineHeight:1.6}}>{preview.data}</p>
                    {missing.length > 0 && <p role="alert" style={{background:"#fef3c7",color:"#78350f",padding:12}}>
                      Check the price. Your brief includes {missing.join(", ")}. I couldn’t find that amount in the draft.
                    </p>}
                  </article>
                )}
                {files.map((r) => (
                  <div className="file" key={r.id}>
                    <div>
                      <strong>{r.title}</strong>
                      <p>
                        {r.agent} · {r.format.toUpperCase()}
                      </p>
                    </div>
                    <button
                      onClick={() =>
                        void act(async () => {
                          await download(r);
                          await api.markReportRead(r.id);
                        })
                      }
                    >
                      Download
                    </button>
                  </div>
                ))}
                {!files.length && <p>No files for this run yet.</p>}
                <a href="/projects#inbox">All mail and conversations ↗</a>
              </>
            )}
          </section>
          <aside>
            <small>RECENT WORK</small>
            {!runs.length && <p>Start a work order to follow its progress.</p>}
            {runs.map((r) => (
              <button
                aria-pressed={r.id === active}
                key={r.id}
                onClick={() => {
                  focus(r.id);
                  watch("");
                  view(page === "Delivery" ? "Delivery" : "Terminal");
                }}
              >
                <strong>{r.text}</strong>
                <small>{r.status.replace("_", " ")}</small>
              </button>
            ))}
          </aside>
        </div>
      </div>
    </div>
  );
}

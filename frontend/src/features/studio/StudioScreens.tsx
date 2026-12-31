import { PlanAssistant } from "./PlanAssistant";
import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams } from "react-router-dom";
import { Background, Controls, MarkerType, ReactFlow, type Edge, type Node } from "@xyflow/react";
import "@xyflow/react/dist/style.css";

import { api, ApiError } from "../../lib/api";
import { useBusiness, useConfig, useEvents, useGraph, useMetrics } from "../../lib/api/queries";
import type { BuildNode, RebuildPlan } from "../../lib/api/types";
import { useBuildRun, type NodeView } from "../../lib/build/useBuildRun";
import { useSession } from "../../lib/session";

// The Studio is the judges' console (design v3, F10). English only, desktop only.

// Node states in the app's green and gray palette; red only for blocked or failed.
// Each state names its fill, text and border so the label stays readable (WCAG AA).
type NodeState = NodeView | "dirty" | "none";
const LOOK: Record<NodeState, { bg: string; fg: string; border: string }> = {
  running: { bg: "#dcfce7", fg: "#14532d", border: "2px dashed #15803d" },
  ran: { bg: "#15803d", fg: "#ffffff", border: "1px solid #166534" },
  cutoff: { bg: "#166534", fg: "#ffffff", border: "1px solid #14532d" },
  memo: { bg: "#4b5563", fg: "#ffffff", border: "1px solid #374151" },
  clean: { bg: "#f3f4f6", fg: "#374151", border: "1px solid #d1d5db" },
  waiting: { bg: "#e5e7eb", fg: "#111827", border: "2px dotted #4b5563" },
  blocked: { bg: "#b91c1c", fg: "#ffffff", border: "1px solid #991b1b" },
  failed: { bg: "#b91c1c", fg: "#ffffff", border: "1px solid #991b1b" },
  dirty: { bg: "#ffffff", fg: "#14532d", border: "2px dashed #15803d" },
  none: { bg: "#ffffff", fg: "#374151", border: "1px solid #d1d5db" },
};

const LEGEND: [string, string][] = [
  ["ran", "ran: output changed"],
  ["cutoff", "cutoff: ran, same output, stops downstream"],
  ["clean", "clean: inputs unchanged, skipped"],
  ["memo", "memo: same inputs seen before, reused"],
  ["running", "running now"],
  ["dirty", "dirty: will rebuild (dry run)"],
  ["blocked", "blocked or failed"],
];

const btn = "rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm font-medium text-gray-800 hover:bg-gray-50 disabled:opacity-50";
const primary = "rounded-lg bg-green-700 px-3 py-2 text-sm font-semibold text-white hover:bg-green-800 disabled:opacity-50";

function errText(e: unknown): string {
  return e instanceof ApiError ? `${e.code}: ${e.message}` : e instanceof Error ? e.message : String(e);
}

async function ensureSession() {
  const s = useSession.getState();
  if (s.token) return;
  const out = await api.createSession({ language: "hi" });
  s.signIn(out.founder_id, out.token, s.businessId ?? "");
}

/** /studio — pick a demo persona or open the business on this device. */
export function StudioIndex() {
  const navigate = useNavigate();
  const businessId = useSession((s) => s.businessId);
  const [typed, setTyped] = useState("");
  const seed = useMutation({
    mutationFn: async (persona: "sunita" | "meena" | "farida") => {
      await ensureSession();
      return api.seed(persona);
    },
    onSuccess: (r) => navigate(`/studio/${r.business_id}`),
  });
  return (
    <section className="flex max-w-2xl flex-col gap-6">
      <h1 className="text-2xl font-bold">Studio</h1>
      <div className="flex flex-col gap-2">
        <h2 className="font-semibold">Load a demo persona</h2>
        <p className="text-sm text-gray-600">Creates a fully built demo business owned by this browser's session. Facts and schemes are labelled demo data.</p>
        <div className="flex gap-2">
          {(["sunita", "meena", "farida"] as const).map((p) => (
            <button key={p} className={primary} disabled={seed.isPending} onClick={() => seed.mutate(p)}>
              {p[0]!.toUpperCase() + p.slice(1)}
            </button>
          ))}
        </div>
        {seed.isError && <p role="alert" className="text-red-700">{errText(seed.error)}</p>}
      </div>
      {businessId && (
        <Link className={btn + " self-start"} to={`/studio/${businessId}`}>
          Open this device's business ({businessId})
        </Link>
      )}
      <form
        className="flex gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          if (typed.trim()) navigate(`/studio/${typed.trim()}`);
        }}
      >
        <input value={typed} onChange={(e) => setTyped(e.target.value)} placeholder="b_…" className="rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm" aria-label="Business id" />
        {/* Off until an id is typed: with none there is nowhere to go. */}
        <button className={btn + " disabled:cursor-not-allowed"} type="submit" disabled={!typed.trim()}>
          Open
        </button>
      </form>
    </section>
  );
}

/** /studio/:businessId — the derivation graph, live builds, dry runs and the counters. */
export function StudioGraph() {
  const { businessId = "" } = useParams();
  const qc = useQueryClient();
  const graph = useGraph();
  const config = useConfig();
  // The one-call baseline needs a real model: the server answers 409 with the offline AI, so it is
  // offered only once /v1/config says the AI is not offline.
  const canBaseline = config.data?.offline_ai === false;
  const [version, setVersion] = useState<number | undefined>(undefined);
  const head = useBusiness(businessId);
  const shown = useBusiness(businessId, version);
  const latestId = (version === undefined ? head.data?.latest_build : shown.data?.latest_build)?.build_id ?? null;
  const nodes = useQuery({ queryKey: ["studio-nodes", latestId], queryFn: () => api.buildNodes(latestId as string), enabled: latestId !== null });
  const [plan, setPlan] = useState<RebuildPlan | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [technical, setTechnical] = useState(false);
  const refresh = () => qc.invalidateQueries({ queryKey: ["business", businessId] }).then(() => qc.invalidateQueries({ queryKey: ["studio-nodes"] }));
  const { run, start } = useBuildRun(() => {
    setPlan(null);
    setMessage(null);
    void refresh();
  });

  const byId = useMemo(() => new Map((nodes.data?.nodes ?? []).map((n) => [n.node, n])), [nodes.data]);
  const dirty = useMemo(() => new Set(plan?.dirty.map((d) => d.node) ?? []), [plan]);
  const live = run.status === "running" || run.status === "starting";

  const flow = useMemo(() => {
    if (!graph.data) return { nodes: [] as Node[], edges: [] as Edge[] };
    const ns: Node[] = [];
    graph.data.levels.forEach((level, x) =>
      level.forEach((id, y) => {
        const info = graph.data.nodes.find((n) => n.id === id);
        const state: NodeState = live ? (run.nodes[id] ?? "none") : run.nodes[id] ?? (dirty.has(id) ? "dirty" : (byId.get(id)?.outcome ?? "none"));
        ns.push({
          id,
          position: { x: x * 230, y: y * 100 },
          data: { label: `${id} · ${info?.name ?? ""}\n${state === "none" ? "" : state}` },
          style: {
            background: LOOK[state].bg,
            color: LOOK[state].fg,
            border: LOOK[state].border,
            outline: selected === id ? "3px solid #16a34a" : undefined,
            outlineOffset: 2,
            borderRadius: 12,
            width: 190,
            whiteSpace: "pre-line",
            fontSize: 12,
            transition: "background 300ms",
          },
        });
      }),
    );
    const es: Edge[] = graph.data.nodes.flatMap((n) =>
      n.deps.map((d) => ({ id: `${d}-${n.id}`, source: d, target: n.id, markerEnd: { type: MarkerType.ArrowClosed }, animated: live && run.nodes[n.id] === "running" })),
    );
    return { nodes: ns, edges: es };
  }, [graph.data, byId, dirty, run.nodes, live, selected]);

  const act = useMutation({
    mutationFn: async (kind: "dry" | "baseline" | "replay" | "csv") => {
      if (kind === "dry") {
        const b = head.data!;
        const p = await api.rebuildPlan(businessId, b.latest_build?.version, b.version);
        setPlan(p);
        return `Dry run: ${p.dirty.length} of ${graph.data?.nodes.length ?? 13} nodes would rebuild (${p.changed_paths.join(", ") || "nothing changed"}).`;
      }
      if (kind === "baseline") {
        const r = await api.baseline(businessId);
        return `Baseline: ${JSON.stringify(r)}`;
      }
      if (kind === "replay") {
        const r = await api.replayLedger(businessId, 7, "below_plan");
        await refresh();
        return `Replayed 7 demo days below plan. Checks: ${r.tests.map((x) => `${x.label} ${x.status}`).join("; ")}.`;
      }
      const blob = await api.metricsCsv(businessId);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "metrics.csv";
      a.click();
      return "Metrics exported.";
    },
    onSuccess: setMessage,
    onError: (e) => setMessage(errText(e)),
  });

  if (graph.isPending || head.isPending) return <p>Loading…</p>;
  if (head.isError) return <p role="alert">Could not load business {businessId}: {errText(head.error)}</p>;

  const b = head.data;
  if (!technical) return <PlanAssistant key={businessId} business={b} busy={live} failed={run.status==="failed"}
    technical={()=>setTechnical(true)}
    rebuild={async()=>{await start(businessId,"incremental"); await refresh();}} />;
  const snapshot = version === undefined ? b : shown.data;
  const build = snapshot?.latest_build;
  const stats = version === undefined ? run.stats ?? build?.stats : build?.stats;
  const current = build && build.version === snapshot?.version && !live && !build.stats.superseded;
  const cash = current ? build.derived.runway?.cash_after_start : undefined;
  const cost = current ? build.derived.startup_budget?.total : undefined;
  const inr = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", minimumFractionDigits: 0, maximumFractionDigits: 2 });
  const sel: BuildNode | undefined = selected ? byId.get(selected) : undefined;
  const selInfo = graph.data?.nodes.find((n) => n.id === selected);

  return (
    <section className="grid grid-cols-[1fr_340px] gap-4">
      <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-2">
          {cash != null && cost != null && (
            <section aria-label="Startup cash" className="mb-2 flex w-full flex-wrap justify-between gap-3 rounded-xl bg-slate-900 px-5 py-4 text-white">
              <div>Available savings<strong className="block text-2xl">{inr.format((cash + cost) / 100)}</strong></div>
              <div>Startup costs<strong className="block text-2xl">{inr.format(cost / 100)}</strong></div>
              <div>{cash < 0 ? "Funding gap" : "Cash left after setup"}
                <strong className={cash < 0 ? "block text-2xl text-amber-300" : "block text-2xl text-teal-300"}>{inr.format(Math.abs(cash) / 100)}</strong>
              </div>
            </section>
          )}
          <button className={btn} onClick={()=>{setVersion(undefined);setTechnical(false);}}>Back to my plan</button>
          <button className={btn} disabled={act.isPending} onClick={() => act.mutate("dry")}>Dry run</button>
          <button className={primary} disabled={live} onClick={() => void start(businessId, "incremental")}>Rebuild</button>
          <button className={btn} disabled={live} onClick={() => void start(businessId, "full")}>Full rerun</button>
          {canBaseline && (
            <button className={btn} disabled={act.isPending} onClick={() => act.mutate("baseline")}>
              One-call baseline
            </button>
          )}
          <button className={btn} disabled={act.isPending} onClick={() => act.mutate("replay")}>Replay demo ledger</button>
          <button className={btn} disabled={act.isPending} onClick={() => act.mutate("csv")}>Export metrics</button>
        </div>
        <div className="h-[560px] rounded-xl border border-gray-200 bg-white">
          <ReactFlow nodes={flow.nodes} edges={flow.edges} fitView onNodeClick={(_, n) => setSelected(n.id)} nodesDraggable={false} proOptions={{ hideAttribution: true }}>
            <Background />
            <Controls showInteractive={false} />
          </ReactFlow>
        </div>
        <ul className="flex flex-wrap gap-3 text-xs">
          {LEGEND.map(([k, text]) => (
            <li key={k} className="flex items-center gap-1">
              <span className="inline-block h-3 w-3 rounded" style={{ background: LOOK[k as NodeState].bg, border: LOOK[k as NodeState].border }} />
              {text}
            </li>
          ))}
        </ul>
        {message && <p role="status" className="rounded-lg bg-green-50 p-3 text-sm">{message}</p>}
        <label className="flex items-center gap-3 text-sm">
          Version {version ?? b.version} of {b.version}
          <input type="range" min={1} max={b.version} value={version ?? b.version} onChange={(e) => setVersion(Number(e.target.value) === b.version ? undefined : Number(e.target.value))} className="flex-1" />
        </label>
      </div>

      <aside className="flex flex-col gap-4">
        <div className="rounded-xl bg-green-50 p-3 text-sm">
          <h2 className="mb-2 font-semibold">Counters</h2>
          {stats ? (
            <dl className="grid grid-cols-2 gap-1">
              <dt>Rebuilt</dt><dd>{stats.rebuilt} of {stats.nodes}</dd>
              <dt>Reused</dt><dd>{stats.reused}</dd>
              <dt>Tokens</dt><dd>{stats.tokens_in + stats.tokens_out}</dd>
              <dt>Full rerun est.</dt><dd>{stats.tokens_full_rerun_estimate ?? "—"}</dd>
              <dt>Facts reused</dt><dd>{stats.facts_reused ?? "—"}</dd>
              <dt>Time</dt><dd>{stats.ms} ms</dd>
            </dl>
          ) : (
            <p>No build yet.</p>
          )}
          {run.status !== "idle" && <p className="mt-2">Live build: {run.status}</p>}
        </div>

        <div className="rounded-xl bg-green-50 p-3 text-sm">
          <h2 className="mb-2 font-semibold">Inspector</h2>
          {!selected ? (
            <p>Click a node.</p>
          ) : (
            <div className="flex flex-col gap-1">
              <p className="font-semibold">{selected} · {selInfo?.name}</p>
              <p>Kind: {selInfo?.kind}</p>
              <p>Reads: <code className="break-all">{selInfo?.reads.join(", ")}</code></p>
              <p>Depends on: {selInfo?.deps.join(", ") || "inputs only"}</p>
              {plan?.dirty.find((d) => d.node === selected) && <p>Dirty because: <code>{plan.dirty.find((d) => d.node === selected)!.because.join(", ")}</code></p>}
              {sel && (
                <>
                  <p>Last outcome: {sel.outcome}</p>
                  <p>Inputs hash: <code>{sel.inputs_hash.slice(0, 16)}…</code></p>
                  <p>Output hash: <code>{sel.output_hash?.slice(0, 16) ?? "—"}…</code></p>
                  <p>Tokens: {sel.tokens_in} in / {sel.tokens_out} out · {sel.ms} ms</p>
                  {sel.detail && <pre className="max-h-48 overflow-auto rounded border border-gray-200 bg-white p-2 text-xs">{JSON.stringify(sel.detail, null, 1)}</pre>}
                </>
              )}
            </div>
          )}
        </div>
      </aside>
    </section>
  );
}

/** /studio/:businessId/history — the hash-chained event log and every patch. */
export function StudioHistory() {
  const { businessId = "" } = useParams();
  const q = useEvents(businessId);
  const qc = useQueryClient();
  const revert = useMutation({
    mutationFn: (patchId: string) => api.revert(patchId),
    onSettled: () => qc.invalidateQueries({ queryKey: ["business", businessId] }),
  });
  if (q.isPending) return <p>Loading…</p>;
  if (q.isError) return <p role="alert">{errText(q.error)}</p>;
  return (
    <section className="grid grid-cols-2 gap-6">
      <div>
        <h2 className="mb-2 text-lg font-semibold">
          Events · chain {q.data.chain_ok ? "verified ✔" : "BROKEN ✕"}
        </h2>
        <ol className="flex flex-col gap-1 text-sm">
          {q.data.events.map((e) => (
            <li key={e.seq} className="rounded bg-green-50 p-2">
              <span className="font-mono">#{e.seq}</span> {e.type} <span className="text-gray-600">{e.at}</span>
            </li>
          ))}
        </ol>
      </div>
      <div>
        <h2 className="mb-2 text-lg font-semibold">Patches</h2>
        <ul className="flex flex-col gap-2 text-sm">
          {q.data.patches.map((p) => (
            <li key={p.patch_id} className="rounded bg-green-50 p-2">
              <p>
                <span className="font-mono">{p.patch_id}</span> · {p.source} · <strong>{p.status}</strong>
                {p.applied_version !== null ? ` → v${p.applied_version}` : ""}
              </p>
              {p.rationale && <p className="text-gray-600">{p.rationale}</p>}
              <pre className="max-h-32 overflow-auto text-xs">{JSON.stringify(p.ops, null, 1)}</pre>
              {p.status === "approved" && (
                <button className={btn} disabled={revert.isPending} onClick={() => revert.mutate(p.patch_id)}>
                  Revert
                </button>
              )}
            </li>
          ))}
        </ul>
        {revert.isError && <p role="alert" className="text-red-700">{errText(revert.error)}</p>}
      </div>
    </section>
  );
}

/** /studio/eval — the per-build metrics for one business, and how to run the harness. */
export function StudioEval() {
  const businessId = useSession((s) => s.businessId);
  const [id, setId] = useState(businessId ?? "");
  const q = useMetrics(id || null);
  return (
    <section className="flex flex-col gap-4">
      <h1 className="text-xl font-bold">Evaluation</h1>
      <p className="text-sm text-gray-600">
        The full harness runs 15 founders through 3 change scenarios: <code>python -m ff.eval.harness --out eval.md</code>. With the offline
        client, token counts are estimates (characters ÷ 4).
      </p>
      <label className="flex items-center gap-2 text-sm">
        Business
        <input value={id} onChange={(e) => setId(e.target.value)} className="rounded border border-gray-300 bg-white px-2 py-1" />
      </label>
      {q.data && (
        <table className="text-sm">
          <thead>
            <tr className="text-left text-gray-600">
              {["Version", "Mode", "Rebuilt", "Reused", "Tokens", "Full rerun est.", "Saved", "Facts reused", "Failed", "Blocked", "ms"].map((h) => (
                <th key={h} className="pr-4">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {q.data.builds.map((r) => (
              <tr key={r.build_id} className="border-t border-gray-200">
                <td className="pr-4">{r.version}</td>
                <td className="pr-4">{r.mode}</td>
                <td className="pr-4">{r.rebuilt}</td>
                <td className="pr-4">{r.reused}</td>
                <td className="pr-4">{r.tokens}</td>
                <td className="pr-4">{r.tokens_full_rerun_estimate}</td>
                <td className="pr-4">{r.tokens_saved_pct}%</td>
                <td className="pr-4">{r.facts_reused}</td>
                <td className="pr-4">{r.failed}</td>
                <td className="pr-4">{r.blocked}</td>
                <td className="pr-4">{r.ms}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {q.isError && <p role="alert">{errText(q.error)}</p>}
    </section>
  );
}

// The live crawl of /office (jsdom has no WebGL 2, so it shows its message), and real runs followed
// through the office against the real backend:
//   - a /research run: the office feed and reducer see the Market Researcher wait for her, the agent's
//     computer approves through the real decision endpoint, the run ends, and its document comes to the
//     inbox once its deliverer's walk to the tray is over;
//   - a /code run, which delegates (the Conductor -> Engineering Lead -> Backend Builder and Security
//     Reviewer, then the Verifier and the Personal Assistant; the Conductor's packets leave from the
//     Orchestrator's desk): its task packets out and back, the engineering hall's plan board, the route
//     panel, the Verifier's stamp and the mission board all come from its real events and records, and
//     any lease GET /v1/leases shows while it runs becomes a rack's beam;
//   - v1.01: /go from the command box against the real POST /v1/commands, and a chat reply from a real
//     agent (POST /v1/agents/{name}/chat) in the message window and over its head.
// Run with `npm run test:live`.
import { useEffect, useMemo } from "react";
import { describe, expect, it } from "vitest";
import { act, fireEvent, render, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

import { agentsApi, type Approval } from "../lib/api/agents";
import { runtimeApi, type Catalog, type Devices, type Lease, type Run, type RunEvent } from "../lib/api/runtime";
import { initI18n } from "../lib/i18n";
import { useSession } from "../lib/session";
import { agentKeys } from "../features/agents/queries";
import { registerAgentStrings } from "../features/agents/strings";
import { AgentComputer } from "../features/office/hud/AgentComputer";
import { CommandBox } from "../features/office/hud/Hud";
import { Inbox } from "../features/office/hud/Inbox";
import { ChatDialog } from "../features/office/hud/Office101";
import { delivererOf, deskAgent, rolesOf } from "../features/office/state/roles";
import { useOfficeState } from "../features/office/state/useOfficeState";
import { beamsOf } from "../features/office/scene/DeviceRoom";
import { rackOf, rackStates } from "../features/office/state/devices";
import { verdictOf } from "../features/office/state/flow";
import { buildOfficeLayout } from "../features/office/state/layout";
import { packetPath } from "../features/office/state/paths";
import { useOfficeFeed } from "../features/office/state/feed";
import type { OfficeState } from "../features/office/state/reducer";
import { useOffice } from "../features/office/state/store";
import { registerOfficeStrings } from "../features/office/strings";
import { registerWorkbenchStrings } from "../features/workbench/strings";
import { CRAWL_SHARDS, call, crawlSuite, problems, rec, seeded, settle, text, until, useLiveHarness } from "./harness";

useLiveHarness();
crawlSuite(CRAWL_SHARDS.office);

/** The office without its canvas: the live feed, the reducer, and the windows E would open. */
function OfficeHarness({ catalog, agent, onState }: { catalog: Catalog; agent: string; onState: (s: OfficeState) => void }) {
  const { data: feed } = useOfficeFeed({ enabled: true, api: runtimeApi, fastMs: 250, hiddenMs: 250, retryMs: 500 });
  const approvals = useQuery({ queryKey: agentKeys.approvalsBy("pending"), queryFn: () => agentsApi.approvals("pending"), refetchInterval: 250 });
  const pending = useMemo(() => approvals.data ?? [], [approvals.data]);
  const office = useOfficeState(feed, catalog, pending);
  const overlay = useOffice((s) => s.overlay);
  const read = useOffice((s) => s.read);
  // Handed to the test after the render, not during it.
  useEffect(() => {
    if (office) onState(office);
  }, [office, onState]);
  if (!office) return null;
  const a = office.agents[agent];
  return (
    <>
      <AgentComputer
        name={agent}
        activity={a}
        agent={catalog.agents.find((x) => x.name === agent)}
        run={a?.runId ? feed.details[a.runId] : undefined}
        events={a?.runId ? (feed.events[a.runId]?.events ?? []) : []}
        approvals={pending.filter((p) => a?.approvals.includes(p.approval_id))}
        tab="approvals"
        operator
        onClose={() => undefined}
      />
      <Inbox
        documents={office.documents}
        read={read}
        open={overlay?.kind === "inbox" ? overlay.doc : undefined}
        onOpen={(doc) => {
          useOffice.getState().open({ kind: "inbox", doc });
          if (doc) useOffice.getState().markRead(doc);
        }}
        onClose={() => undefined}
      />
    </>
  );
}

describe("a real run, through the office", () => {
  it("waiting → approved from the agent's computer → finished → its document in the inbox", async () => {
    const c = await seeded();
    useSession.setState({ token: c.token, founderId: c.founderId, businessId: c.businessId, language: "en" });
    initI18n("en");
    registerAgentStrings();
    registerWorkbenchStrings();
    registerOfficeStrings();
    useOffice.setState({ read: {} });
    useOffice.getState().resetScene();
    const catalog = await call<Catalog>("GET", "/v1/catalog", c.token);
    rec.gen += 1;
    const gen = rec.gen;
    let state: OfficeState | null = null;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <OfficeHarness catalog={catalog} agent="Market Researcher" onState={(s) => (state = s)} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await until(() => state !== null, "the office state");
    // A run started after the office opened: everything about it is live.
    const { run_id: runId } = await call<{ run_id: string }>("POST", "/v1/runs", c.token, { text: "/research tiffin prices in Gwalior", business_id: c.businessId });
    const office = () => state as unknown as OfficeState;

    // The Market Researcher asks before the search leaves the machine: the reducer has it waiting.
    await until(() => office().agents["Market Researcher"]?.kind === "waiting" && office().agents["Market Researcher"]!.runId === runId, "the Market Researcher to wait for her", 20_000);
    // The approval inbox and live agent feed poll separately; both must converge.
    await until(() => office().counts.waiting >= 1, "the approval count to catch up", 20_000);
    // Every approval this run asks for is decided from the computer's Approvals tab (its button
    // calls POST /v1/agents/approvals/{id}/decision), until the run ends and its document exists.
    const decided = new Set<string>();
    const fresh = () => office().agents["Market Researcher"]!.approvals.filter((id) => !decided.has(id));
    const runDoc = () => office().documents.find((d) => d.id === `run:${runId}`);
    for (let round = 0; round < 6 && !runDoc(); round++) {
      await until(() => fresh().length > 0 || runDoc() !== undefined, "the next approval, or the end of the run", 30_000);
      if (runDoc()) break;
      const id = fresh()[0]!;
      const dialog = document.querySelector('[role="dialog"]') as HTMLElement;
      const allow = within(dialog).getAllByRole("button", { name: /Allow$/ });
      expect(allow).toHaveLength(1);
      const before = rec.calls.length;
      await act(async () => void fireEvent.click(allow[0]!));
      await settle();
      const posts = rec.calls.slice(before).filter((x) => x.method === "POST" && x.path === `/v1/agents/approvals/${id}/decision`);
      expect(posts.map((x) => x.status)).toEqual([200]);
      decided.add(id);
    }
    expect(decided.size).toBeGreaterThanOrEqual(1);
    // The run has ended; its deliverer (the Personal Assistant when it wrote her answer, else the run's
    // lead) brings the document, which is on its way until the walk ends.
    await until(() => runDoc() !== undefined, "the run's document", 30_000);
    const doc = runDoc()!;
    const finished = await call<Run>("GET", `/v1/runs/${runId}`, c.token);
    const bringer = delivererOf(finished, rolesOf(catalog))!;
    expect(doc.agent).toBe(bringer);
    expect(["Personal Assistant", "Market Researcher"]).toContain(bringer);
    expect(doc.delivered).toBe(false);
    // The scene reports each walk's end; here the test does, with the reducer's own trips: any
    // handoff still to walk, then the delivery.
    for (let i = 0; i < 4 && office().agents[bringer]!.kind === "handoff"; i++) {
      const hand = office().agents[bringer]!.trip!;
      act(() => useOffice.getState().completeTrip(hand));
      await settle();
    }
    expect(office().agents[bringer]!.kind).toBe("delivering");
    await until(() => text().includes("On the way"), "the document on its way");
    const trip = office().agents[bringer]!.trip!;
    expect(trip.kind).toBe("deliver");
    act(() => useOffice.getState().completeTrip(trip));
    await until(() => office().documents.find((d) => d.id === doc.id)?.delivered === true, "the document in the tray");
    expect(office().counts.unread).toBeGreaterThanOrEqual(1);
    // In the inbox it opens, says which agent and links to the run.
    const inbox = document.querySelectorAll('[role="dialog"]')[1] as HTMLElement;
    const item = within(inbox).getAllByRole("button").find((b) => b.textContent?.includes("tiffin prices"))!;
    await act(async () => void fireEvent.click(item));
    await settle();
    const article = within(inbox).getByRole("article");
    expect(article.textContent).toContain(`From ${bringer}`);
    expect(within(article).getByRole("link", { name: "Open the run in the Workbench" }).getAttribute("href")).toBe(`/workbench/runs/${runId}`);
    expect(useOffice.getState().read[doc.id]).toBe(true);
    // The feed read each run's events from the last seq it had, and stopped once the run had finished.
    const reads = rec.calls.filter((x) => x.gen === gen && x.path.startsWith(`/v1/runs/${runId}/events`)).map((x) => Number(new URL(x.path, "http://x").searchParams.get("after")));
    expect(reads[0]).toBe(0);
    expect(reads.every((a, i) => i === 0 || a >= reads[i - 1]!)).toBe(true);
    const n = reads.length;
    await new Promise((r) => setTimeout(r, 800));
    expect(rec.calls.filter((x) => x.gen === gen && x.path.startsWith(`/v1/runs/${runId}/events`)).length).toBe(n);
    expect(problems(gen)).toEqual([]);
    view.unmount();
    client.clear();
  });
});

/** The office's derived state alone (no windows): the live feed and pending approvals into the reducer. */
function StateHarness({ catalog, onState }: { catalog: Catalog; onState: (s: OfficeState) => void }) {
  const { data: feed } = useOfficeFeed({ enabled: true, api: runtimeApi, fastMs: 200, hiddenMs: 200, retryMs: 400 });
  const approvals = useQuery({ queryKey: agentKeys.approvalsBy("pending"), queryFn: () => agentsApi.approvals("pending"), refetchInterval: 200 });
  const pending = useMemo(() => approvals.data ?? [], [approvals.data]);
  const office = useOfficeState(feed, catalog, pending);
  useEffect(() => {
    if (office) onState(office);
  }, [office, onState]);
  return null;
}

describe("a real run that delegates, through the office", () => {
  it("its packets out and back, the code room's board, the route panel, the stamp, the mission board and any lease come from its real events", async () => {
    const c = await seeded();
    useSession.setState({ token: c.token, founderId: c.founderId, businessId: c.businessId, language: "en" });
    initI18n("en");
    registerOfficeStrings();
    useOffice.setState({ read: {} });
    useOffice.getState().resetScene();
    const catalog = await call<Catalog>("GET", "/v1/catalog", c.token);
    const layout = buildOfficeLayout(catalog);
    rec.gen += 1;
    const gen = rec.gen;
    let state: OfficeState | null = null;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = render(
      <QueryClientProvider client={client}>
        <StateHarness catalog={catalog} onState={(s) => (state = s)} />
      </QueryClientProvider>,
    );
    await until(() => state !== null, "the office state");
    const office = () => state as unknown as OfficeState;
    const { run_id: runId } = await call<{ run_id: string }>("POST", "/v1/runs", c.token, { text: "/code fix the bug in calc.py", business_id: c.businessId });

    // Approve whatever it asks for (the terminal command), and look at the leases while it runs.
    const leasesSeen: Lease[] = [];
    const decided = new Set<string>();
    let finished: Run | null = null;
    for (let i = 0; i < 600 && !finished; i++) {
      const pending = await call<Approval[]>("GET", "/v1/agents/approvals?status=pending", c.token);
      for (const a of pending.filter((x) => x.run_id === runId && !decided.has(x.approval_id))) {
        decided.add(a.approval_id);
        await call("POST", `/v1/agents/approvals/${a.approval_id}/decision`, c.token, { decision: "approve" });
      }
      for (const l of await call<Lease[]>("GET", "/v1/leases", c.token)) if (!leasesSeen.some((x) => x.resource === l.resource && x.holder_task === l.holder_task)) leasesSeen.push(l);
      const r = await call<Run>("GET", `/v1/runs/${runId}`, c.token);
      if (["completed", "failed", "canceled"].includes(r.status)) finished = r;
      else await new Promise((res) => setTimeout(res, 60));
    }
    expect(finished, "the /code run to finish").not.toBeNull();
    const run = finished!;
    const events: RunEvent[] = [];
    for (let after = 0; ; ) {
      const page = await call<RunEvent[]>("GET", `/v1/runs/${runId}/events?after=${after}&limit=500`, c.token);
      events.push(...page);
      if (page.length < 500) break;
      after = page[page.length - 1]!.seq;
    }
    await until(() => office().stamp?.runId === runId && office().stamp?.verdict !== null && office().mission.some((m) => m.runId === runId && !m.active), "the office to see the run finish", 20_000);
    const s = office();

    // ---- packets: one out per delegation (from the parent to the child), one back per delegated task that finished
    const delegated = events.filter((e) => e.kind === "delegated");
    expect(delegated.length).toBeGreaterThanOrEqual(4);
    const roles = rolesOf(catalog);
    for (const e of delegated) {
      const p = s.packets.find((x) => x.id === `pkt:${runId}:${e.seq}`);
      // The Conductor's packets leave from the Orchestrator's desk.
      expect(p, `packet for delegated #${e.seq}`).toMatchObject({ dir: "out", from: deskAgent(e.agent!, roles), to: e.data?.agent });
      // It can be drawn: there is a track between the two desks.
      expect(packetPath(layout, p!.from, p!.to), `${p!.from} -> ${p!.to}`).not.toBeNull();
    }
    const children = new Set(delegated.map((e) => String(e.data?.child)));
    const backs = events.filter((e) => e.kind === "task_finished" && e.task_id && children.has(e.task_id));
    for (const e of backs) {
      const t = run.tasks.find((x) => x.task_id === e.task_id)!;
      const parent = run.tasks.find((x) => x.task_id === t.parent_id)!;
      expect(s.packets.find((x) => x.id === `pkt:${runId}:${e.seq}`), `packet back from ${t.agent}`).toMatchObject({ dir: "back", from: t.agent, to: deskAgent(parent.agent, roles), ok: t.state === "completed" });
    }
    expect(s.packets.map((p) => `${p.from}>${p.to}`)).toEqual(expect.arrayContaining(["Orchestrator>Engineering Lead", "Engineering Lead>Backend Builder", "Backend Builder>Engineering Lead"]));

    // ---- the engineering hall's board draws this run's task tree, in its final states
    const board = s.boards.engineering!;
    expect(board.runId).toBe(runId);
    expect(board.tree.nodes.map((n) => n.agent)).toEqual(expect.arrayContaining(run.tasks.map((t) => t.agent)));
    expect(board.tree.nodes.map((n) => [n.taskId, n.state]).sort()).toEqual(run.tasks.map((t) => [t.task_id, t.state]).sort());
    for (const n of board.tree.nodes) if (n.parent >= 0) expect(run.tasks.find((t) => t.task_id === n.taskId)!.parent_id).toBe(board.tree.nodes[n.parent]!.taskId);

    // ---- the route panel, the Verifier's stamp and the mission board
    expect(s.route).toMatchObject({ runId, agent: "Engineering Lead", pod: "engineering", tier: run.route.filter((x) => x.level === "L4").at(-1)?.detail?.tier ?? null });
    expect(s.route!.rows.map((r) => r.decision)).toEqual(["L0", "L1", "L2", "L3", "L4"].map((l) => run.route.filter((x) => x.level === l).at(-1)?.decision ?? null));
    const verifier = run.tasks.filter((t) => t.agent === "Verifier").at(-1)!;
    expect(s.stamp).toMatchObject({ taskId: verifier.task_id, verdict: verdictOf(verifier), animate: true });
    expect(s.mission.find((m) => m.runId === runId)).toMatchObject({ status: run.status, lead: "Engineering Lead", active: false, waiting: 0 });
    // v1.01: every agent of the run set a goal board (goal_set), and the L4 row names its cascade step.
    for (const t of run.tasks.filter((x) => x.agent !== "Conductor")) expect(events.some((e) => e.kind === "goal_set" && e.task_id === t.task_id), `${t.agent} goal_set`).toBe(true);
    // (A Verifier rejection retries one tier up: a second L4 row, cascade step 1.)
    const l4 = run.route.filter((x) => x.level === "L4");
    expect(l4.map((x) => x.detail?.cascade_step)).toEqual(l4.map((_, i) => i));
    for (const x of l4) expect(x.detail).toMatchObject({ team: "engineering", agent: "Engineering Lead" });

    // ---- leases: every resource the run leased has a rack, and a lease seen in GET /v1/leases is a beam to its holder's desk
    for (const e of events.filter((x) => x.kind === "lease_acquired")) for (const r of (e.data?.resources as string[]) ?? []) expect(rackOf(r), r).not.toBeNull();
    const devices = await call<Devices>("GET", "/v1/devices", c.token);
    const mine = leasesSeen.filter((l) => rackOf(l.resource) !== null && layout.deskByAgent[l.agent]);
    if (mine.length > 0) {
      const racks = rackStates(devices, mine, [], []);
      const beams = beamsOf(racks, (a) => layout.deskByAgent[a] !== undefined);
      for (const l of mine) expect(beams.some((b) => b.kind === "held" && b.agent === l.agent && b.rack === rackOf(l.resource))).toBe(true);
    }
    expect(problems(gen)).toEqual([]);
    view.unmount();
    client.clear();
  }, 90_000);
});

describe("v1.01 against the real backend: /go and a chat reply", () => {
  it("/go from the command box reaches the real POST /v1/commands and moves her to an available agent; a chat reply comes back", async () => {
    const c = await seeded();
    useSession.setState({ token: c.token, founderId: c.founderId, businessId: c.businessId, language: "en" });
    initI18n("en");
    registerOfficeStrings();
    useOffice.getState().resetScene();
    const catalog = await call<Catalog>("GET", "/v1/catalog", c.token);
    rec.gen += 1;
    const gen = rec.gen;
    const effects: unknown[] = [];
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <CommandBox inputRef={{ current: null }} agents={catalog.agents.map((a) => a.name)} onEffect={(e) => effects.push(e)} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const box = view.getByRole("textbox", { name: "Commands and tasks" });
    await act(async () => void fireEvent.change(box, { target: { value: "/go Backend Builder" } }));
    await act(async () => void fireEvent.click(view.getByRole("button", { name: "Send" })));
    await until(() => effects.length === 1, "the answer to /go");
    expect(effects[0]).toEqual({ kind: "go", agent: "Backend Builder" });
    expect(view.getByRole("status").textContent).toContain("Backend Builder");
    expect(rec.calls.filter((x) => x.gen === gen && x.method === "POST" && x.path === "/v1/commands").map((x) => x.status)).toEqual([200]);
    // An unknown agent: the server's reason, and she does not move.
    await act(async () => void fireEvent.change(box, { target: { value: "/go Nobody" } }));
    await act(async () => void fireEvent.click(view.getByRole("button", { name: "Send" })));
    await until(() => effects.length === 2, "the answer to /go Nobody");
    expect(effects[1]).toEqual({ kind: "none" });
    expect(view.getByRole("alert").textContent).toContain("Nobody");
    view.unmount();

    // The chat: a real reply from the agent, in the window and over its head (the store's reply).
    const chat = render(
      <QueryClientProvider client={client}>
        <ChatDialog agent="Backend Builder" onClose={() => undefined} />
      </QueryClientProvider>,
    );
    await act(async () => void fireEvent.change(chat.getByRole("textbox", { name: "Your message" }), { target: { value: "how is it going?" } }));
    await act(async () => void fireEvent.click(chat.getByRole("button", { name: "Send" })));
    await until(() => chat.queryByRole("region", { name: "Backend Builder says" }) !== null, "the agent's reply");
    const reply = chat.getByRole("region", { name: "Backend Builder says" }).textContent ?? "";
    expect(reply.length).toBeGreaterThan("Backend Builder says".length);
    expect(useOffice.getState().replies["Backend Builder"]?.text).toBeTruthy();
    // The name is encoded in the URL.
    expect(rec.calls.filter((x) => x.gen === gen && x.path === "/v1/agents/Backend%20Builder/chat").map((x) => x.status)).toEqual([200]);
    expect(problems(gen)).toEqual([]);
    chat.unmount();
    client.clear();
  }, 60_000);
});

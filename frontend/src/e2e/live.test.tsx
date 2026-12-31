// Live UI test against the real backend (scripts/e2e.sh starts it; see harness.tsx for what is
// checked and how). This file: the onboarding, the redirects, the crawl of the onboarding, agent,
// offline, schemes and Studio side screens, the agent flows from the screens, the known bugs, and
// last of all "delete my data". The other screens are crawled in crawl-*.test.tsx, in parallel.
import { describe, expect, it } from "vitest";
import { act, fireEvent } from "@testing-library/react";

import { routes } from "../app/routes";
import { useSession } from "../lib/session";
import {
  ANSWERS, CRAWL_SHARDS, KNOWN_BUGS, SCENARIOS, call, controls, crawlSuite, goal, mark, mount, prepare, press, problems, rec,
  seeded, serverFetch, settle, sleep, snapshot, text, typeInto, until, useLiveHarness, type Goal, type Mounted,
} from "./harness";

useLiveHarness();

crawlSuite(CRAWL_SHARDS.main);

describe("the crawl covers the app", () => {
  it("every route in routes.tsx has a crawl scenario (\"/\" and \"*\" are the redirects test), and every scenario runs", () => {
    type R = { path?: string; index?: boolean; children?: R[] };
    const paths: string[] = [];
    const walk = (rs: R[], base: string) => {
      for (const r of rs) {
        const full = r.index || r.path === undefined ? base : r.path.startsWith("/") || r.path === "*" ? r.path : `${base}/${r.path}`;
        if (r.path !== undefined || r.index) paths.push(full);
        if (r.children) walk(r.children, full);
      }
    };
    walk(routes as R[], "");
    const names = SCENARIOS.map((x) => x.name.split(" (")[0]!);
    const uncovered = paths
      .filter((p) => p !== "/" && p !== "*")
      .filter((p) => !names.some((n) => new RegExp(`^${p.replace(/:[A-Za-z]+/g, "[^/]+")}$`).test(n)));
    expect(uncovered).toEqual([]);
    const sharded = Object.values(CRAWL_SHARDS).flat().sort();
    expect(sharded).toEqual(SCENARIOS.map((x) => x.name).sort());
  });
});

describe("onboarding, the way a founder does it", () => {
  it("Welcome → Consent → the whole intake by text (one question skipped) → Make my kit → Home", async () => {
    const m = await mount({ token: null, founderId: null, businessId: null, path: "/" });
    expect(m.router.state.location.pathname).toBe("/welcome"); // no session: the guard sends her to Welcome
    expect(await press(/^English$/, m)).toEqual([]);
    expect(useSession.getState().language).toBe("en");
    expect(await press(/^Continue$/, m)).toEqual([]);
    expect(m.router.state.location.pathname).toBe("/consent");
    expect(await press(/^Read more$/, m)).toEqual([]);
    expect(await press(/^✔ ?Yes, that's fine$/, m)).toEqual([]);
    expect(m.router.state.location.pathname).toBe("/talk");
    const { token, businessId } = useSession.getState();
    expect(token).toBeTruthy();
    expect(businessId).toMatch(/^b_/);
    for (let i = 0; i < 30 && !text().includes("Make my kit"); i++) {
      const q = await call<{ path: string | null; done: boolean }>("GET", `/v1/businesses/${businessId}/next-question`, token);
      if (q.done) break;
      if (q.path === "/founder/hours_per_day") {
        // She doesn't know: skip, and the readback offers a labelled guess.
        expect(await press(/^Don't know, skip$/, m)).toEqual([]);
      } else {
        const answer = ANSWERS[q.path ?? ""];
        expect(answer, `an answer for ${q.path}`).toBeTruthy();
        typeInto("Type here…", answer!);
        expect(await press(/^Send$/, m)).toEqual([]);
      }
      // A readback with warnings asks twice: "Yes" then "It's right anyway".
      expect(await press(/^✔ ?Yes, that's right$/, m)).toEqual([]);
      if (text().includes("It's right anyway")) expect(await press(/^✔ ?It's right anyway$/, m)).toEqual([]);
      expect(text()).toContain("Done, I've changed it.");
    }
    expect(await press(/^🏭 ?Make my kit$/, m)).toEqual([]);
    await until(() => text().includes("Everything is ready!"), "the build");
    // The intake's own Home button (the sidebar has a Home link too).
    expect(await press(/^Home$/, m, "button")).toEqual([]);
    expect(m.router.state.location.pathname).toBe("/home");
    for (const kind of ["price_board", "catalog", "plan_30_day", "loan_report", "voice_summary"]) {
      expect(document.querySelector(`a[href="/kit/${kind}"]`), kind).not.toBeNull();
    }
    expect(problems(rec.gen)).toEqual([]);
    await m.unmount();
  });

  it("redirects: / and unknown paths go to the office with a session, and to Welcome without one", async () => {
    const c = await seeded();
    for (const [path, want] of [["/", "/office"], ["/nowhere", "/office"]] as const) {
      const m = await mount({ ...c, path });
      expect(m.router.state.location.pathname).toBe(want);
      expect(problems(rec.gen)).toEqual([]);
      await m.unmount();
    }
    const m = await mount({ token: null, founderId: null, businessId: null, path: "/hisaab" });
    expect(m.router.state.location.pathname).toBe("/welcome");
    await m.unmount();
  });
});

describe("the agents, from the screens", () => {
  const STATUS = /^(Waiting to start|Planning|Working|Waiting for you|Stopping…|Done|Failed|Cancelled)$/;
  const chip = () =>
    Array.from(document.querySelectorAll("h1 ~ span, h1 + span, div > span"))
      .map((e) => (e.textContent ?? "").trim())
      .find((t) => STATUS.test(t)) ?? "";

  const EXAMPLES: [string, (m: Mounted) => Promise<void>][] = [
    ["Should I rent a stall at the weekly market?", async () => undefined],
    ["Aaj 25 thali biki, 300 ka gas bhara", async (m) => void expect(await press(/^✔ ?Save entry$/, m)).toEqual([])],
    ["Which schemes can I apply for?", async (m) => void expect(await press(/^✔ ?I've done it$/, m)).toEqual([])],
    [
      "Draft a reorder message to my supplier",
      async (m) => {
        typeInto("Your answer", "Ramesh 9876543210 ko kal 10 kg aata bhejne ko bolo");
        expect(await press(/^Send answer$/, m)).toEqual([]);
        await until(() => text().includes("Approve message"), "the drafted message");
        expect(await press(/^✔ ?Approve message$/, m)).toEqual([]);
      },
    ],
    ["How did this week go?", async () => undefined],
  ];

  it.each(EXAMPLES)("example %s runs to done, deciding inline on the Goal screen", async (example, decide) => {
    const c = await seeded();
    const m = await mount({ ...c, path: "/agents" });
    expect(await press(new RegExp(`^${example.replace(/[?]/g, "\\?")}$`), m)).toEqual([]);
    expect(m.router.state.location.pathname).toMatch(/^\/agents\/goals\/g_/);
    await until(() => ["Done", "Waiting for you", "Failed"].includes(chip()), "the goal to settle");
    if (chip() === "Waiting for you") {
      // The status and the approvals list are two queries; wait for the card before deciding.
      await until(() => document.querySelector("article") !== null, "the approval card");
      await decide(m);
      await until(() => ["Done", "Failed"].includes(chip()), "the goal to finish");
    }
    expect(chip()).toBe("Done");
    expect(text()).toContain("Answer");
    expect(text()).toContain("Finished");
    expect(problems(rec.gen)).toEqual([]);
    await m.unmount();
  });

  it("a free-text code task runs in the workspace and passes its tests", async () => {
    const c = await seeded();
    const m = await mount({ ...c, path: "/agents" });
    typeInto("What should be done?", 'fix the bug: replace "return a - b" with "return a + b" in money.py');
    expect(await press(/^✦ ?Ask$/, m, "button")).toEqual([]);
    // The v4 Coder works on money.py; the Workbench crawl's v5 code run fixes calc.py in the same
    // shared workspace, so the two suites never edit the same file.
    // Running the tests after an edit is a T2 step: it waits for her approval of that exact command.
    await until(() => ["Waiting for you", "Done", "Failed"].includes(chip()), "the code task to need a yes", 30_000);
    expect(chip()).toBe("Waiting for you");
    const runButton = () => Array.from(document.querySelectorAll("button")).some((b) => /Run command/.test(b.textContent ?? ""));
    await until(runButton, "the Run command approval to show on the goal page");
    expect(await press(/^✔ ?Run command$/, m, "button")).toEqual([]);
    await until(() => ["Done", "Failed"].includes(chip()), "the code task", 30_000);
    expect(text()).toContain("Changed money.py. Tests passed. Review verdict: approve.");
    expect(problems(rec.gen)).toEqual([]);
    await m.unmount();
  });

  it("Approvals screen: approve, reject, mark done and answer a question; each goal moves on", async () => {
    const c = await seeded();
    const entry = await goal(c, "aaj 25 thali biki");
    const reply = await goal(c, "customer ko reply karo ki kal tiffin 1 baje aayega");
    const handoff = await goal(c, "udyam registration karwa do");
    const question = await goal(c, "namaste");
    const m = await mount({ ...c, path: "/agents/approvals" });
    const cards = () => Array.from(document.querySelectorAll("article"));
    expect(cards()).toHaveLength(4);
    const inCard = async (title: RegExp, button: RegExp) => {
      const card = cards().find((a) => title.test(a.getAttribute("aria-label") ?? "") || title.test(a.textContent ?? ""));
      expect(card, `a card matching ${title}`).toBeTruthy();
      const btn = Array.from(card!.querySelectorAll("button")).find((b) => button.test((b.textContent ?? "").trim()));
      expect(btn, `${button} in ${title}`).toBeTruthy();
      const gen = rec.gen;
      const from = mark();
      await act(async () => void fireEvent.click(btn!));
      await settle();
      return problems(gen, from);
    };
    expect(await inCard(/25 थाली/, /Save entry/)).toEqual([]);
    expect(await inCard(/1 baje/, /Reject/)).toEqual([]);
    expect(await inCard(/आवेदन|उद्यम/, /I've done it/)).toEqual([]);
    const qCard = cards().find((a) => a.querySelector("textarea"));
    expect(qCard).toBeTruthy();
    fireEvent.change(qCard!.querySelector("textarea")!, { target: { value: "mujhe sarkari yojana dekhni hai" } });
    expect(await inCard(/./, /Send answer/)).toEqual([]);
    await until(() => cards().length === 0, "every card to be decided");
    expect(text()).toContain("Nothing is waiting");
    for (const g of [entry, reply, handoff, question]) {
      let got: Goal = g;
      for (let i = 0; i < 100 && got.status !== "done"; i++) {
        await sleep(30);
        got = await call<Goal>("GET", `/v1/agents/goals/${g.goal_id}`, c.token);
      }
      expect(got.status, g.goal_id).toBe("done");
    }
    await m.unmount();
  });

  it("Goal screen: reject inline, and cancel a goal that is waiting", async () => {
    const c = await seeded();
    const g1 = await goal(c, "aaj 12 thali biki");
    let m = await mount({ ...c, path: `/agents/goals/${g1.goal_id}` });
    expect(await press(/^✕ ?Reject$/, m)).toEqual([]);
    await until(() => chip() === "Done", "the rejected entry to finish");
    expect(text()).toContain("रद्द");
    await m.unmount();
    const g2 = await goal(c, "aaj 9 thali biki");
    m = await mount({ ...c, path: `/agents/goals/${g2.goal_id}` });
    expect(chip()).toBe("Waiting for you");
    // BUG-4 (fixed): cancelling is not an error, so no alert.
    expect(await press(/^✕ ?Cancel this goal$/, m)).toEqual([]);
    await until(() => chip() === "Cancelled", "the goal to be cancelled");
    expect(text()).toContain("This goal was cancelled.");
    expect(problems(rec.gen)).toEqual([]);
    expect(controls().some((x) => /Cancel this goal/.test(x.key))).toBe(false);
    expect((await call<Goal>("GET", `/v1/agents/goals/${g2.goal_id}`, c.token)).status).toBe("cancelled");
    await m.unmount();
  });

  it("System screen shows the server's real status, agents and tools", async () => {
    const c = await seeded();
    const status = await call<{ provider: { kind: string; tool_mode: string }; features: { web_search: boolean; workspace: boolean }; budget: { daily_limit: number } }>(
      "GET", "/v1/agents/status", c.token);
    const profiles = await call<{ name: string; enabled: boolean }[]>("GET", "/v1/agents/profiles", c.token);
    const tools = await call<{ name: string; enabled: boolean; group: string; tier: string }[]>("GET", "/v1/agents/tools", c.token);
    const m = await mount({ ...c, path: "/agents/system" });
    const t = text();
    expect(t).toContain(status.provider.kind);
    expect(t).toContain(status.provider.tool_mode);
    expect(status.features.workspace).toBe(true); // scripts/e2e.sh sets FF_AGENT_WORKSPACE
    expect(t).toContain("POST /mcp");
    expect(t).toContain("python -m ff.agentsys.mcp");
    expect(t).toContain(new Intl.NumberFormat("en-IN").format(status.budget.daily_limit));
    for (const p of profiles.filter((x) => x.enabled)) expect(t, `agent ${p.name}`).toContain(p.name);
    const agentsCard = Array.from(document.querySelectorAll("h2")).find((h) => h.textContent === "Agents")!.parentElement!.textContent ?? "";
    for (const p of profiles.filter((x) => !x.enabled)) expect(agentsCard, `disabled agent ${p.name} is not listed`).not.toContain(p.name);
    // Each tool by its own enabled flag (web.fetch has no feature flag and stays on with web search off).
    const shown = tools.filter((x) => x.enabled);
    expect(shown.length).toBeGreaterThan(5);
    for (const tool of shown) expect(t, `tool ${tool.name}`).toContain(tool.name);
    const toolsCard = Array.from(document.querySelectorAll("h2")).find((h) => h.textContent === "Tools")!.parentElement!.textContent ?? "";
    for (const tool of tools.filter((x) => !x.enabled)) expect(toolsCard, `disabled tool ${tool.name} is not listed`).not.toContain(tool.name);
    expect(problems(rec.gen)).toEqual([]);
    await m.unmount();
  });
});


describe("details the crawl cannot reach", () => {
  /** Open the loan report, load its frame as a browser would, and tap the first number in it. */
  async function tapNumberInReport(): Promise<{ wired: boolean; problems: string[]; sheet: boolean; asked: boolean }> {
    const c = await seeded();
    const m = await mount({ ...c, path: "/kit/loan_report" });
    const frame = document.querySelector("iframe");
    expect(frame, "the report is shown in a frame").not.toBeNull();
    // jsdom does not load srcdoc frames; load it as a browser would, then fire the frame's load event.
    const doc = frame!.contentDocument!;
    doc.open();
    doc.write(frame!.getAttribute("srcdoc") ?? "");
    doc.close();
    frame!.dispatchEvent(new Event("load"));
    expect(doc.querySelectorAll("[data-ph]").length, "numbers she can tap").toBeGreaterThan(3);
    const num = doc.querySelector<HTMLElement>("[data-ph]")!;
    const gen = rec.gen;
    await act(async () => void num.click());
    await settle();
    const out = {
      wired: num.getAttribute("role") === "button",
      problems: problems(gen),
      sheet: text().includes("Where does this number come from?"),
      asked: rec.calls.some((x) => x.gen === gen && x.path.includes("/provenance?placeholder=") && x.status === 200),
    };
    await m.unmount();
    return out;
  }

  it("a number inside a generated document opens where it came from (document answer arrives last)", async () => {
    rec.delays = [[/^GET \/v1\/businesses\/[^/]+\/assets\/loan_report\?format=html/, 300]];
    try {
      expect(await tapNumberInReport()).toEqual({ wired: true, problems: [], sheet: true, asked: true });
    } finally {
      rec.delays = [];
    }
  });

  // AssetViewer.tsx wired the numbers only when the document's markup arrived. If the markup arrived
  // before the asset or the asset list, there was no frame yet and nothing was wired. It now wires
  // again when the frame mounts and on its load event.
  it("BUG-7 (fixed) numbers in a report can be tapped whatever order the answers arrive in", async () => {
    rec.delays = [[/^GET \/v1\/businesses\/[^/]+\/assets(\?|$)/, 300], [/^GET \/v1\/businesses\/[^/]+\/assets\/loan_report\?format=json/, 300]];
    try {
      expect(await tapNumberInReport()).toEqual({ wired: true, problems: [], sheet: true, asked: true });
    } finally {
      rec.delays = [];
    }
  });

  // The contract: "System (...) Hide what status.features says is off." The screen lists only agents
  // and tools the server reports enabled, so with web search off the Researcher and web.search are gone.
  it("BUG-6 (fixed) System screen hides what web search being off turns off", async () => {
    const c = await seeded();
    const m = await mount({ ...c, path: "/agents/system" });
    const t = text();
    await m.unmount();
    expect(t).not.toContain("web.search");
    expect(t).not.toContain("Researcher");
  });
});

describe("fixed product bugs (pass 2): each control now does something, or is off or gone", () => {
  const scenario = (name: string) => SCENARIOS.find((x) => x.name === name)!;
  const fresh = async (name: string, noFill = false) => {
    const s = scenario(name);
    const state: { ctx: Awaited<ReturnType<typeof s.setup>> | null; dirty: boolean } = { ctx: null, dirty: true };
    const p = await prepare(noFill ? { ...s, fill: undefined } : s, state, []);
    return { ...p, ctx: state.ctx! };
  };

  it("BUG-1 counter minus is off at zero, and takes one away above zero", async () => {
    const p = await fresh("/hisaab");
    expect(p.missing).toBeNull();
    const minus = document.querySelector<HTMLButtonElement>('button[aria-label="Meal plate −1"]');
    expect(minus, "the minus button").not.toBeNull();
    expect(minus!.disabled).toBe(true);
    expect(controls().some((c) => c.key === "button:Meal plate −1")).toBe(false);
    expect(await press(/^Meal plate \+1$/, p.m)).toEqual([]);
    expect(minus!.disabled).toBe(false);
    expect(await press(/^Meal plate −1$/, p.m)).toEqual([]);
    expect(minus!.disabled).toBe(true);
    await p.m.unmount();
  });

  it("BUG-2 the settings button on /settings is a link to the page she is on", async () => {
    const p = await fresh("/settings");
    const link = controls().find((c) => c.key === "link:Settings");
    expect(link, "the settings link").toBeTruthy();
    expect(link!.selected).toBe(true);
    await p.m.unmount();
  });

  it("BUG-3 Studio Open is off with no id, and opens the business once one is typed", async () => {
    const p = await fresh("/studio", true);
    expect(controls().some((c) => c.key === "button:Open")).toBe(false);
    typeInto("Business id", p.ctx.businessId ?? "");
    await settle();
    expect(await press(/^Open$/, p.m, "button")).toEqual([]);
    expect(p.m.router.state.location.pathname).toBe(`/studio/${p.ctx.businessId}`);
    await p.m.unmount();
  });

  it("BUG-4 cancelling a goal shows no error alert", async () => {
    const p = await fresh("/agents/goals/:goalId");
    expect(await press(/^✕ ?Cancel this goal$/, p.m)).toEqual([]);
    await until(() => text().includes("This goal was cancelled.") || text().includes("Stopping…"), "the goal to stop");
    expect(problems(rec.gen)).toEqual([]);
    await p.m.unmount();
  });

  it("BUG-5 one-call baseline is offered only when the AI is not offline", async () => {
    const cfg = await call<{ offline_ai: boolean }>("GET", "/v1/config", null);
    const p = await fresh("/studio/:businessId");
    expect(controls().some((c) => c.key === "button:One-call baseline")).toBe(!cfg.offline_ai);
    await p.m.unmount();
  });
});

describe("known product bugs (each fails while the bug stands)", () => {
  // `it.fails` passes on any failure, so first make sure each bug's control is really there.
  it("each known bug's control is on its screen", async () => {
    for (const b of KNOWN_BUGS) {
      const found = SCENARIOS.find((x) => x.name === b.scenario);
      expect(found, b.id).toBeTruthy();
      const p = await prepare(b.noFill ? { ...found!, fill: undefined } : found!, { ctx: null, dirty: true }, b.path);
      const keys = controls().map((c) => c.key);
      await p.m.unmount();
      expect(p.missing, b.id).toBeNull();
      expect(keys.filter((k) => b.key.test(k)), b.id).toHaveLength(1);
    }
  });

  for (const b of KNOWN_BUGS) {
    it.fails(`${b.id}: ${b.scenario} ${b.key.source}`, async () => {
      const found = SCENARIOS.find((x) => x.name === b.scenario)!;
      const s = b.noFill ? { ...found, fill: undefined } : found;
      const p = await prepare(s, { ctx: null, dirty: true }, b.path);
      expect(p.missing).toBeNull();
      const target = controls().find((c) => b.key.test(c.key));
      expect(target, "the control").toBeTruthy();
      const gen = rec.gen;
      const from = mark();
      const html = snapshot();
      const callsBefore = rec.calls.filter((c) => c.gen === gen).length;
      await act(async () => void fireEvent.click(target!.el));
      await settle();
      const probs = problems(gen, from);
      const effect = rec.calls.filter((c) => c.gen === gen).length > callsBefore || snapshot() !== html;
      await p.m.unmount();
      expect(probs).toEqual([]);
      expect(effect, "an effect").toBe(true);
    });
  }
});

describe("last: delete my data", () => {
  it("Settings → Delete all my information → Yes deletes the founder, signs out and the token stops working", async () => {
    const c = await seeded();
    const m = await mount({ ...c, path: "/settings" });
    expect(await press(/^🗑 ?Delete all my information$/, m)).toEqual([]);
    expect(await press(/^Yes, delete everything$/, m)).toEqual([]);
    expect(rec.calls.some((x) => x.gen === rec.gen && x.method === "DELETE" && x.path === "/v1/founders/me" && x.status === 204)).toBe(true);
    expect(m.router.state.location.pathname).toBe("/welcome");
    expect(useSession.getState().token).toBeNull();
    const res = await serverFetch(`/v1/businesses/${c.businessId}`, { headers: { Authorization: `Bearer ${c.token}` } });
    expect(res.status).toBe(401);
    await m.unmount();
  });
});

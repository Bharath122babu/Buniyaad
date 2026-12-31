// The live crawl of the v5 Workbench (see harness.tsx), and a few flows the crawl cannot judge: an
// example run started from the screen, the Screen's controls against the server's own state, and
// the Agents screen against the server's catalogue. Run with `npm run test:live` against a server.
import { describe, expect, it } from "vitest";

import { CRAWL_SHARDS, call, crawlSuite, mount, press, resetDesktop, seeded, text, until, useLiveHarness } from "./harness";

useLiveHarness();
crawlSuite(CRAWL_SHARDS.workbench);

interface Catalog {
  pods: { id: string; name: string; lead: string; agents: string[] }[];
  agents: { name: string }[];
  tools: { name: string }[];
}

describe("the Workbench, from its screens", () => {
  it("an example run starts from the Runs screen, opens its page and shows its tasks and events", async () => {
    const c = await seeded();
    const m = await mount({ ...c, path: "/workbench" });
    expect(await press(/^\/research tiffin prices in Gwalior$/, m)).toEqual([]);
    await until(() => m.router.state.location.pathname.startsWith("/workbench/runs/"), "the run's page");
    const runId = decodeURIComponent(m.router.state.location.pathname.split("/").pop()!);
    const runDone = async () => {
      for (let i = 0; i < 400; i++) {
        const r = await call<{ status: string; tasks: unknown[] }>("GET", `/v1/runs/${runId}`, c.token);
        if (r.status !== "working") return r;
        await new Promise((res) => setTimeout(res, 25));
      }
      throw new Error("run did not settle");
    };
    const r = await runDone();
    await until(() => document.querySelectorAll('ol[aria-label="Events"] li').length > 0, "events in the timeline");
    await until(() => document.querySelectorAll('ul[aria-label="Tasks"] li').length === r.tasks.length, "every task in the tree");
    if (["completed", "failed", "canceled"].includes(r.status)) await until(() => text().includes("Finished"), "the timeline to stop");
    await m.unmount();
  });

  it("Screen: Pause and Resume change the server's own state", async () => {
    const c = await seeded();
    const devices = async () => call<{ desktop: { available: boolean; paused: boolean } }>("GET", "/v1/devices", c.token);
    await resetDesktop(c.token);
    const m = await mount({ ...c, path: "/workbench/screen" });
    if (!(await devices()).desktop.available) {
      // No desktop on this server: the screen shows the reason and offers nothing to press.
      expect(document.querySelectorAll("main button").length).toBe(0);
      await m.unmount();
      return;
    }
    expect(await press(/^Pause$/, m)).toEqual([]);
    expect((await devices()).desktop.paused).toBe(true);
    await until(() => text().includes("Resume"), "the Resume button");
    expect(await press(/^Resume$/, m)).toEqual([]);
    expect((await devices()).desktop.paused).toBe(false);
    await m.unmount();
  });

  it("Agents shows every pod and tool of the server's catalogue", async () => {
    const c = await seeded();
    const cat = await call<Catalog>("GET", "/v1/catalog", c.token);
    const m = await mount({ ...c, path: "/workbench/agents" });
    for (const p of cat.pods) expect(document.querySelector(`section[aria-label="${p.name}"]`), `pod ${p.name}`).not.toBeNull();
    for (const t of cat.tools) expect(text()).toContain(t.name);
    for (const a of cat.agents) expect(text()).toContain(a.name);
    await m.unmount();
  });
});

// @vitest-environment node
// End-to-end contract test: the real client against a running backend.
// Runs only when FF_API_URL is set, for example:
//   FF_API_URL=http://localhost:8000 npx vitest run src/lib/api/contract.test.ts
import { describe, expect, it } from "vitest";

import { createClient } from "./client";
import type { BuildEvent } from "./types";

const base = (globalThis as { process?: { env: Record<string, string | undefined> } }).process?.env.FF_API_URL;

describe.skipIf(!base)("API contract against a live backend", () => {
  let token: string | null = null;
  const api = createClient({ baseUrl: base, getToken: () => token });

  it("walks the whole founder journey", { timeout: 60_000 }, async () => {
    const config = await api.config();
    expect(config.offline_ai).toBeTypeOf("boolean");

    const s = await api.createSession({ language: "hi" });
    token = s.token;
    const seeded = await api.seed("sunita");
    const id = seeded.business_id;

    // Built kit, all five assets
    const biz = await api.getBusiness(id);
    expect(biz.missing_fields).toEqual([]);
    const { assets } = await api.assets(id);
    expect(assets.map((a) => a.kind).sort()).toEqual(["catalog", "loan_report", "plan_30_day", "price_board", "voice_summary"]);
    const plan = await api.asset(id, "plan_30_day");
    expect(plan.status).toBe("ready");
    const html = await api.assetText(id, "plan_30_day", "html");
    expect(html).toContain("data-ph");
    const svg = await api.assetText(id, "price_board", "svg");
    expect(svg).toContain("<svg");
    const ph = /data-ph="([^"]+)"/.exec(html)![1]!;
    const prov = await api.provenance(id, { placeholder: ph });
    expect(prov.path).toBeTruthy();

    // A change: readback, approve, plan, build with live events, undo
    const turn = await api.takeTurn(id, { text: "meri bachat ab 10 hazaar hai", intent: "change" });
    expect(turn.proposed_patch).toBeTruthy();
    const decided = await api.decide(turn.proposed_patch!.patch_id, { decision: "approve", confirm_warnings: true });
    expect(decided.rebuild_plan!.dirty.length).toBeGreaterThan(0);
    const started = await api.startBuild(id);
    const events: BuildEvent[] = [];
    await api.streamBuild(started.build_id, (e) => events.push(e));
    expect(events.at(-1)!.type).toBe("build_done");
    expect(events.some((e) => e.type === "node_started")).toBe(true);
    const build = await api.getBuild(started.build_id);
    expect(build.stats.reused).toBeGreaterThan(0);
    const diff = await api.assetDiff(id, "loan_report");
    expect(diff.summary).toBeTypeOf("string");
    const reverted = await api.revert(turn.proposed_patch!.patch_id);
    expect(reverted.new_version).toBeGreaterThan(decided.new_version!);

    // Ledger by keypad and text, then checks
    const draft = await api.ledgerDraft(id, { fields: { units: { thali: 20 } } });
    const confirmed = await api.ledgerConfirm(draft.entry_id);
    expect(confirmed.entry.status).toBe("confirmed");
    const spoken = await api.ledgerDraft(id, { text: "aaj 25 thali biki", date: "2026-01-02" });
    await api.ledgerDiscard(spoken.entry_id);
    const replay = await api.replayLedger(id, 7, "below_plan");
    expect(replay.tests.find((x) => x.assumption_id === "units_thali")!.status).toBe("red");
    const tests = await api.tests(id);
    expect(tests.proposals.length).toBeGreaterThan(0);

    // What-if, schemes, export, metrics, events
    const fork = await api.createFork(id, "raise_price");
    const cmp = await api.compare(id, fork.fork_id);
    expect(cmp.what_if.monthly_profit!).toBeGreaterThan(cmp.current.monthly_profit!);
    const adopted = await api.adopt(fork.fork_id);
    expect(adopted.status).toBe("proposed");
    await api.deleteFork(fork.fork_id);
    const schemes = await api.schemes(id);
    expect(schemes.matches.length).toBeGreaterThan(0);
    const zip = await api.exportZip(id);
    expect(zip.size).toBeGreaterThan(100);
    const metrics = await api.metrics(id);
    expect(metrics.builds.length).toBeGreaterThan(1);
    const ev = await api.events(id);
    expect(ev.chain_ok).toBe(true);
    const shape = await api.graph();
    expect(shape.nodes).toHaveLength(13);
    const tts = await api.tts("नमस्ते", "hi");
    expect(tts.audio_url).toMatch(/^\/v1\/audio\//);
  });
});

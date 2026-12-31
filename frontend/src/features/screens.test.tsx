import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";

import { builtBusiness } from "../test/fixtures";
import { renderAt } from "../test/render";
import { useQueue } from "../lib/offline/queue";

const api = vi.hoisted(() => ({}) as Record<string, ReturnType<typeof vi.fn>>);

vi.mock("../lib/api", async () => {
  const real = await vi.importActual<typeof import("../lib/api/client")>("../lib/api/client");
  return { api, ApiError: real.ApiError, NetworkError: real.NetworkError };
});

function stub(name: string, value: unknown) {
  api[name] = vi.fn().mockResolvedValue(value);
}

beforeEach(() => {
  for (const k of Object.keys(api)) delete api[k];
  stub("config", { offline_ai: true, speech: "FakeSpeech", env: "test", facts_version: "x", schemes_version: "y", demo_facts: true });
  stub("getBusiness", builtBusiness);
  stub("assets", { assets: [{ kind: "catalog", node: "A2", status: "ready", version: 1, lang: "en", title: null, formats: ["text"], checks_failed: [] }], build_id: "bd_1" });
  stub("ledger", { entries: [], today: "2026-12-29" });
  stub("tests", { tests: [], proposals: [], scale: { unlocked: false, needs_green_days: 14, green_days: 0, profit_positive: true, runway_ok: true } });
  useQueue.setState({ items: [] });
});

describe("Home", () => {
  it("shows the numbers and the kit tiles", async () => {
    renderAt("/home");
    expect(await screen.findByText("₹27,060")).toBeTruthy();
    expect(screen.getByText("₹18,000")).toBeTruthy();
    expect(screen.getByText("WhatsApp catalogue")).toBeTruthy();
    expect(screen.getByText("The business pays for itself")).toBeTruthy();
  });
});

describe("Talk", () => {
  it("asks the next question and approves a readback", async () => {
    stub("nextQuestion", { path: "/money/savings", text: "How much have you saved?", audio_url: "/v1/audio/x", missing_fields: ["/money/savings"], progress: 0.5, done: false, version: 2 });
    stub("turns", { turns: [] });
    stub("takeTurn", {
      turn_id: "t1", transcript: "40 hazaar", intent: "answer", understood: true, reply: null, missing_fields: [], progress: 0.6,
      proposed_patch: { patch_id: "p1", ops: [], warnings: [], readback: { text: "Savings ₹40,000. Is that right?", audio_url: "/v1/audio/y" } },
    });
    stub("decide", { patch: { status: "approved" }, new_version: 3 });
    renderAt("/talk");
    expect(await screen.findByText("How much have you saved?")).toBeTruthy();
    expect(screen.getByText("Savings")).toBeTruthy(); // missing field shown by name, not path
    fireEvent.change(screen.getByLabelText("Type here…"), { target: { value: "40 hazaar" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText("Savings ₹40,000. Is that right?")).toBeTruthy();
    expect(api.takeTurn).toHaveBeenCalledWith("b_1", { text: "40 hazaar", focus_path: "/money/savings" });
    fireEvent.click(screen.getByRole("button", { name: /Yes, that's right/ }));
    await waitFor(() => expect(api.decide).toHaveBeenCalledWith("p1", { decision: "approve", confirm_warnings: false }));
  });

  it("needs a second yes when the readback carries a warning", async () => {
    stub("nextQuestion", { path: "/products/0/price", text: "What is the price?", audio_url: "", missing_fields: [], progress: 0.9, done: false, version: 2 });
    stub("turns", { turns: [] });
    stub("takeTurn", {
      turn_id: "t2", transcript: "10", intent: "answer", understood: true, reply: null, missing_fields: [], progress: 0.9,
      proposed_patch: { patch_id: "p2", ops: [], warnings: [{ path: "/products/0/price", code: "price_not_above_cost", severity: "warning", message: "The price is below the cost." }], readback: { text: "Price ₹10?", audio_url: "" } },
    });
    stub("decide", { patch: { status: "approved" }, new_version: 3 });
    renderAt("/talk");
    fireEvent.change(await screen.findByLabelText("Type here…"), { target: { value: "10" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText("The price is below the cost.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Yes, that's right/ }));
    expect(api.decide).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: /It's right anyway/ }));
    await waitFor(() => expect(api.decide).toHaveBeenCalledWith("p2", { decision: "approve", confirm_warnings: true }));
  });
});

describe("Hisaab", () => {
  it("drafts a keypad entry and saves it on yes", async () => {
    stub("ledgerDraft", { entry_id: "l1", date: "2026-12-29", units: { thali: 2 }, sales_paise: 12000, expenses_paise: null, via: "keypad", status: "draft", confidence: {}, raw_text: null, readback: { text: "Today: 2 thali, ₹120. Is that right?", audio_url: "" } });
    stub("ledgerConfirm", {});
    renderAt("/hisaab");
    fireEvent.click(await screen.findByRole("button", { name: "Thali +1" }));
    fireEvent.click(screen.getByRole("button", { name: "Thali +1" }));
    fireEvent.click(screen.getByRole("button", { name: /Save the entry/ }));
    expect(await screen.findByText("Today: 2 thali, ₹120. Is that right?")).toBeTruthy();
    expect(api.ledgerDraft).toHaveBeenCalledWith("b_1", { fields: { units: { thali: 2 } } });
    fireEvent.click(screen.getByRole("button", { name: /Yes, that's right/ }));
    await waitFor(() => expect(api.ledgerConfirm).toHaveBeenCalledWith("l1", undefined));
    expect(await screen.findByText("The entry is saved.")).toBeTruthy();
  });

  it("saves a draft with her edits in one step", async () => {
    stub("ledgerDraft", { entry_id: "l1", date: "2026-12-29", units: { thali: 2 }, sales_paise: 12000, expenses_paise: null, via: "voice", status: "draft", confidence: {}, raw_text: "2 thali", readback: { text: "Today: 2 thali. Is that right?", audio_url: "" } });
    stub("ledgerConfirm", {});
    renderAt("/hisaab");
    fireEvent.change(await screen.findByLabelText("Type here…"), { target: { value: "2 thali" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    fireEvent.click(await screen.findByRole("button", { name: /Edit/ }));
    fireEvent.click(screen.getByRole("button", { name: "Thali +1" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.ledgerConfirm).toHaveBeenCalledWith("l1", { units: { thali: 3 }, sales_paise: 12000 }));
    expect(await screen.findByText("The entry is saved.")).toBeTruthy();
  });

  it("queues a keypad entry when there is no internet", async () => {
    const { NetworkError } = await import("../lib/api/client");
    api.ledgerDraft = vi.fn().mockRejectedValue(new NetworkError("offline"));
    renderAt("/hisaab");
    fireEvent.click(await screen.findByRole("button", { name: "Thali +1" }));
    fireEvent.click(screen.getByRole("button", { name: /Save the entry/ }));
    expect(await screen.findByText("We'll send it when you're online.")).toBeTruthy();
    expect(useQueue.getState().items).toHaveLength(1);
    expect(useQueue.getState().items[0]!.fields).toEqual({ units: { thali: 1 } });
  });
});

describe("Checks", () => {
  it("offers to use the real number or keep hers", async () => {
    stub("tests", {
      tests: [{ assumption_id: "units_thali", label: "Thali a day", metric: "avg_daily_units", product_id: "thali", planned: 30, observed: 18, status: "red", days_of_data: 7, min_days: 5, window_days: 7, snoozed_until: null, proposal_id: "p9", series: [{ date: "2026-12-28", value: 18 }] }],
      proposals: [{ patch_id: "p9", assumption_id: "units_thali", ops: [], warnings: [] }],
      scale: { unlocked: false, needs_green_days: 14, green_days: 0, profit_positive: true, runway_ok: true },
    });
    stub("decide", { patch: { status: "rejected" }, new_version: null });
    renderAt("/checks");
    expect(await screen.findByText("Thali a day")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /No, keep my number/ }));
    await waitFor(() => expect(api.decide).toHaveBeenCalledWith("p9", { decision: "reject", confirm_warnings: true, reason: "keep_my_number" }));
  });
});

describe("What if", () => {
  it("compares a copy and leaves the plan alone until she adopts it", async () => {
    stub("forks", { forks: [] });
    stub("createFork", { fork_id: "f9", parent_id: "b_1", template: "raise_price", label: { en: "Raise prices by Rs 5", hi: "" } });
    const side = { version: 3, startup_total: 1_800_000, breakeven_units: 2, runway_months: null, self_sustaining: true };
    stub("compare", { current: { ...side, monthly_profit: 2_706_000 }, what_if: { ...side, monthly_profit: 3_096_000 }, deltas: {}, label: { en: "Raise prices by Rs 5", hi: "" } });
    stub("adopt", { patch_id: "pa", warnings: [], status: "proposed" });
    stub("decide", { patch: { status: "approved" }, new_version: 4 });
    stub("startBuild", { build_id: "bd_2" });
    stub("deleteFork", undefined);
    renderAt("/whatif");
    fireEvent.click(await screen.findByRole("button", { name: "Raise prices by ₹5" }));
    expect(await screen.findByText("₹30,960")).toBeTruthy();
    expect(api.decide).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: /Use this plan/ }));
    await waitFor(() => expect(api.decide).toHaveBeenCalledWith("pa", { decision: "approve", confirm_warnings: false }));
    expect(await screen.findByText("The new plan is in use.")).toBeTruthy();
  });
});

describe("Schemes", () => {
  it("says the data is unchecked", async () => {
    stub("schemes", { matches: [{ id: "udyam", name: { en: "Udyam Registration", hi: "" }, level: "likely", benefit: { en: "Free registration.", hi: "" }, documents: { en: ["Aadhaar"], hi: [] }, why: [], source_name: "MSME", source_url: null, verified: false }], hidden: [], data_version: "d", verified: false });
    renderAt("/schemes");
    expect(await screen.findByText("Udyam Registration")).toBeTruthy();
    expect(screen.getByRole("note").textContent).toMatch(/not been checked/);
  });
});

describe("Kit viewer", () => {
  it("shows the catalogue text and its checks", async () => {
    stub("asset", { kind: "catalog", lang: "en", status: "ready", whatsapp_text: "Thali — ₹60", checks: [{ rule: "safety.no_promises", severity: "repair", passed: false, message: "Remove the promise." }] });
    renderAt("/kit/catalog");
    expect(await screen.findByText("Thali — ₹60")).toBeTruthy();
    expect(screen.getByText("Remove the promise.")).toBeTruthy();
    expect(screen.getByRole("button", { name: /ONDC file/ })).toBeTruthy();
    // Without a share sheet or clipboard there is no Share button that would do nothing.
    expect(screen.queryByRole("button", { name: /Share/ })).toBeNull();
  });

  it("says so when a download fails", async () => {
    stub("asset", { kind: "catalog", lang: "en", status: "ready", whatsapp_text: "Thali — ₹60", checks: [] });
    api.assetBlob = vi.fn().mockRejectedValue(new Error("404"));
    renderAt("/kit/catalog");
    fireEvent.click(await screen.findByRole("button", { name: /Download/ }));
    expect(await screen.findByText("Something went wrong.")).toBeTruthy();
    expect(api.assetBlob).toHaveBeenCalledWith("b_1", "catalog", "text", undefined);
  });
});

describe("Change", () => {
  it("reads back, shows what will be remade, and undoes", async () => {
    stub("takeTurn", {
      turn_id: "t3", transcript: "", intent: "change", understood: true, reply: null, missing_fields: [], progress: 1,
      proposed_patch: { patch_id: "pc", ops: [], warnings: [], readback: { text: "Savings now ₹25,000. Is that right?", audio_url: "" } },
    });
    stub("decide", { patch: { status: "approved" }, new_version: 4, rebuild_plan: { changed_paths: ["/money/savings"], dirty: [{ node: "D3", because: [] }], downstream_up_to: [], reused: [], rebuild_up_to: 4, from_version: 3, to_version: 4, names: {}, assets_up_to: ["A4"], assets_reused: ["A1", "A2"] } });
    stub("revert", { new_version: 5 });
    stub("startBuild", { build_id: "bd_3" });
    api.streamBuild = vi.fn().mockImplementation(async (_id: string, on: (e: unknown) => void) => on({ seq: 1, type: "build_done", payload: { rebuilt: 1, reused: 12 } }));
    stub("getBuild", { status: "done", stats: { rebuilt: 1, reused: 12 } });
    renderAt("/change");
    fireEvent.change(await screen.findByLabelText("Type here…"), { target: { value: "savings 25 thousand" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    fireEvent.click(await screen.findByRole("button", { name: /Yes, that's right/ }));
    expect(await screen.findByText("Report for a loan")).toBeTruthy();
    expect(screen.getByText("Today's price board")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Undo/ }));
    await waitFor(() => expect(api.revert).toHaveBeenCalledWith("pc"));
    expect(await screen.findByText("The change was undone.")).toBeTruthy();
  });
});

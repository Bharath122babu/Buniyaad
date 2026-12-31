// Controls the live tester found doing nothing (pass 2: T1, T2, T3, T5) and the report numbers that
// could not be tapped when answers arrived in another order (T7). The api module is mocked, as in
// screens.test.tsx, so each answer's timing can be set by hand.
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";

import { Counter } from "../components/Keypad";
import { initI18n } from "../lib/i18n";
import { builtBusiness } from "../test/fixtures";
import { renderAt } from "../test/render";

const api = vi.hoisted(() => ({}) as Record<string, ReturnType<typeof vi.fn>>);

vi.mock("../lib/api", async () => {
  const real = await vi.importActual<typeof import("../lib/api/client")>("../lib/api/client");
  return { api, ApiError: real.ApiError, NetworkError: real.NetworkError };
});

const stub = (name: string, value: unknown) => {
  api[name] = vi.fn().mockResolvedValue(value);
};
const config = (offline_ai: boolean) => ({ offline_ai, speech: "FakeSpeech", env: "test", facts_version: "x", schemes_version: "y", demo_facts: true });

/** A promise resolved by hand, to fix the order in which answers arrive. */
function deferred<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((r) => (resolve = r));
  return { promise, resolve };
}

beforeAll(() => {
  // React Flow (Studio graph) measures its box; jsdom has no layout.
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
});

beforeEach(() => {
  for (const k of Object.keys(api)) delete api[k];
  stub("config", config(true));
  stub("getBusiness", builtBusiness);
});

describe("T1 counter", () => {
  it("disables − at 0, and − takes one away above 0", () => {
    initI18n("en");
    const onChange = vi.fn();
    const { rerender } = render(<Counter label="Thali" value={0} onChange={onChange} />);
    const minus = screen.getByRole("button", { name: "Thali −1" }) as HTMLButtonElement;
    expect(minus.disabled).toBe(true);
    fireEvent.click(minus);
    expect(onChange).not.toHaveBeenCalled();
    rerender(<Counter label="Thali" value={2} onChange={onChange} />);
    expect(minus.disabled).toBe(false);
    fireEvent.click(minus);
    expect(onChange).toHaveBeenCalledWith(1);
  });
});

describe("T2 settings button", () => {
  it("is a link marked as the current page on /settings, and opens Settings from elsewhere", async () => {
    stub("assets", { assets: [], build_id: "bd_1" });
    const router = renderAt("/home");
    const link = await screen.findByRole("link", { name: "Settings" });
    expect(link.getAttribute("aria-current")).toBeNull();
    fireEvent.click(link);
    await waitFor(() => expect(router.state.location.pathname).toBe("/settings"));
    expect(screen.getByRole("link", { name: "Settings" }).getAttribute("aria-current")).toBe("page");
  });
});

describe("T3 Studio Open", () => {
  it("is off until a business id is typed", async () => {
    const router = renderAt("/studio");
    const open = (await screen.findByRole("button", { name: "Open" })) as HTMLButtonElement;
    expect(open.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Business id"), { target: { value: "   " } });
    expect(open.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Business id"), { target: { value: " b_42 " } });
    expect(open.disabled).toBe(false);
    stub("graph", { levels: [], nodes: [] });
    fireEvent.click(open);
    await waitFor(() => expect(router.state.location.pathname).toBe("/studio/b_42"));
  });
});

describe("T5 one-call baseline", () => {
  beforeEach(() => {
    stub("graph", { levels: [["D1"]], nodes: [{ id: "D1", name: "unit_economics", kind: "derive", is_asset: false, reads: [], deps: [] }] });
    stub("buildNodes", { build_id: "bd_1", nodes: [] });
  });

  it("is not offered with the offline AI, where the server always answers 409", async () => {
    renderAt("/studio/b_1");
    fireEvent.click(await screen.findByRole("button", {name:"Technical details"}));
    expect(await screen.findByRole("button", { name: "Dry run" })).toBeTruthy();
    await waitFor(() => expect(api.config).toHaveBeenCalled());
    await act(async () => new Promise((r) => setTimeout(r, 20)));
    expect(screen.queryByRole("button", { name: "One-call baseline" })).toBeNull();
  });

  it("is offered with a real model, and calls the baseline", async () => {
    stub("config", config(false));
    stub("baseline", { tokens: 100 });
    renderAt("/studio/b_1");
    fireEvent.click(await screen.findByRole("button", {name:"Technical details"}));
    fireEvent.click(await screen.findByRole("button", { name: "One-call baseline" }));
    await waitFor(() => expect(api.baseline).toHaveBeenCalledWith("b_1"));
  });
});

describe("T7 numbers in a report", () => {
  it("can be tapped when the document arrives before the asset and the asset list", async () => {
    const assets = deferred<unknown>();
    const asset = deferred<unknown>();
    api.assets = vi.fn().mockReturnValue(assets.promise);
    api.asset = vi.fn().mockReturnValue(asset.promise);
    stub("assetText", '<!doctype html><p>Profit <span data-ph="P1">₹27,060</span> a month</p>');
    stub("provenance", { path: "/derived/monthly_pnl/profit", kind: "computed", value: 2706000, node_name: "monthly_pnl", inputs: [] });

    renderAt("/kit/loan_report");
    // The document is in first; the screen still waits for the asset.
    await waitFor(() => expect(api.assetText).toHaveBeenCalledWith("b_1", "loan_report", "html", undefined));
    await act(async () => new Promise((r) => setTimeout(r, 20)));
    expect(document.querySelector("iframe")).toBeNull();
    await act(async () => {
      assets.resolve({ assets: [{ kind: "loan_report", node: "A4", status: "ready", version: 3, lang: "en", title: null, formats: ["html", "json"], checks_failed: [] }], build_id: "bd_1" });
      asset.resolve({ kind: "loan_report", lang: "en", status: "ready", title: "Loan report", text: "Profit ₹27,060", checks: [] });
    });

    const frame = (await waitFor(() => {
      const f = document.querySelector("iframe");
      expect(f).not.toBeNull();
      return f;
    }))!;
    // jsdom does not load srcdoc frames: load it as a browser would, then fire the frame's load event.
    const doc = frame.contentDocument!;
    doc.open();
    doc.write(frame.getAttribute("srcdoc") ?? "");
    doc.close();
    act(() => void frame.dispatchEvent(new Event("load")));

    const num = doc.querySelector<HTMLElement>("[data-ph]")!;
    expect(num.getAttribute("role")).toBe("button");
    act(() => num.click());
    expect(await screen.findByText("Where does this number come from?")).toBeTruthy();
    await waitFor(() => expect(api.provenance).toHaveBeenCalledWith("b_1", { placeholder: "P1" }));
  });
});

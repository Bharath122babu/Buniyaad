import { describe, expect, it, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider, createMemoryRouter } from "react-router-dom";

import { initI18n } from "../lib/i18n";
import { strings } from "../lib/i18n/strings";
import { useSession } from "../lib/session";
import { routes } from "./routes";

function renderAt(path: string) {
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return router;
}

describe("routes", () => {
  beforeEach(() => {
    initI18n("hi");
    useSession.setState({ token: null, businessId: null, founderId: null, language: "hi" });
  });

  it("sends a visitor without a session to the welcome screen", async () => {
    const router = renderAt("/hisaab");
    expect(await screen.findByText(strings.hi.welcome.title)).toBeTruthy();
    expect(router.state.location.pathname).toBe("/welcome");
  });

  it("shows founder screens with the sidebar, the office first, once signed in", async () => {
    useSession.setState({ token: "t", businessId: "b_1", founderId: "f_1" });
    renderAt("/hisaab");
    expect(await screen.findByRole("heading", { name: strings.hi.hisaab.title })).toBeTruthy();
    expect(screen.getByRole("navigation", { name: "main" })).toBeTruthy();
    const nav = screen.getByRole("navigation", { name: "main" });
    const labels = [strings.hi.nav.office, strings.hi.nav.home, strings.hi.nav.talk, strings.hi.nav.hisaab, strings.hi.nav.checks, strings.hi.nav.agents, strings.hi.nav.settings];
    expect(Array.from(nav.querySelectorAll("a")).map((a) => a.getAttribute("aria-label"))).toEqual(labels);
    expect(nav.querySelector("a")!.getAttribute("href")).toBe("/office");
    // A desktop layout: no phone-width column and no bottom tab bar.
    expect(document.querySelector('[class*="max-w-[430px]"]')).toBeNull();
    expect(nav.className).not.toContain("fixed");
  });
});

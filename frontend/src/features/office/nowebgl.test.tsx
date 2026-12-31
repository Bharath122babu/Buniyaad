// /office in a browser without WebGL 2 (jsdom has none): a plain message, never a 2D office, with
// the Workbench one click away; and "/" leads to the office for a session.
import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";

import { installFetch } from "../../test/fetchMock";
import { renderAt } from "../../test/render";

afterEach(() => vi.unstubAllGlobals());

describe("/office without WebGL 2", () => {
  it.each(["en", "hi"] as const)("explains that WebGL 2 is needed and links to the Workbench (%s), asking the server nothing", async (lang) => {
    const net = installFetch([]);
    const router = renderAt("/office", lang);
    const title = lang === "en" ? "The 3D office needs WebGL 2" : "3D दफ़्तर के लिए WebGL 2 चाहिए";
    expect(await screen.findByRole("heading", { name: title })).toBeTruthy();
    expect(document.querySelector("canvas")).toBeNull();
    const wb = screen.getByRole("link", { name: lang === "en" ? "Open the Workbench" : "वर्कबेंच खोलिए" });
    expect(wb.getAttribute("href")).toBe("/workbench");
    expect(net.calls).toEqual([]);
    fireEvent.click(screen.getByRole("link", { name: lang === "en" ? "Go to Home" : "घर पर जाइए" }));
    await waitFor(() => expect(router.state.location.pathname).toBe("/home"));
  });

  it("is where / and unknown paths go with a session", async () => {
    installFetch([]);
    for (const path of ["/", "/no-such-page"]) {
      const router = renderAt(path);
      await waitFor(() => expect(router.state.location.pathname).toBe("/office"));
    }
  });
});

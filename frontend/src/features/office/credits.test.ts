// The Hermes3D notice ships with the app: the office's entry starts with it as a licence comment
// (kept by the minifier), and the credits and licence served from public/office-assets/ are the
// same files as the ones kept with the code.
import { describe, expect, it } from "vitest";

import credits from "./CREDITS.md?raw";
import licence from "./LICENSES/HERMES3D-LICENSE?raw";
import entry from "./index.ts?raw";
import shippedCredits from "../../../public/office-assets/CREDITS.md?raw";
import shippedLicence from "../../../public/office-assets/HERMES3D-LICENSE.txt?raw";

describe("the Hermes3D notice", () => {
  it("opens the office's entry as a /*! @license */ comment holding the whole MIT notice", () => {
    expect(entry.startsWith("/*! @license\n")).toBe(true);
    const banner = entry.slice(0, entry.indexOf("*/"));
    const lines = banner.split("\n").map((l) => l.replace(/^ \* ?/, ""));
    for (const line of licence.trim().split("\n")) expect(lines).toContain(line);
  });

  it("is served from /office-assets/ as the same credits and licence as the code's", () => {
    expect(shippedCredits).toBe(credits);
    expect(shippedLicence).toBe(licence);
  });

  it("says honestly that the models' and the HDR's original sources are unverified", () => {
    const assets = credits.slice(credits.indexOf("## Assets"));
    expect(assets).toMatch(/\.glb`[\s\S]*original source and licence are \*\*unverified\*\*/);
    expect(assets).toMatch(/\.hdr`[\s\S]*original source, and so\s+its licence, are \*\*unverified\*\*/);
  });
});

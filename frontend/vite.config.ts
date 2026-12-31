/// <reference types="vitest/config" />
import { defineConfig, type Plugin } from "vite";
import { configDefaults } from "vitest/config";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

/** Vite's own chunk size warning limit (kB), kept for every chunk but the office. */
const CHUNK_WARN_KB = 500;
/**
 * The office's own allowance (kB, minified): three.js, react-three-fiber, drei and the
 * post-processing passes. It loads only on /office, never with the founder app's first screen.
 */
const OFFICE_CHUNK_KB = 1600;
const OFFICE_ENTRY = /\/src\/features\/office\/index\.ts$/;

/**
 * Chunk size warnings with one exemption. Vite's limit is a single number for every chunk, so it is
 * switched off here and this plugin warns in its place: at Vite's default for every chunk, except
 * the office's lazy chunk, which is held to OFFICE_CHUNK_KB instead.
 */
function chunkBudgets(): Plugin {
  return {
    name: "ff-chunk-budgets",
    apply: "build",
    config: () => ({ build: { chunkSizeWarningLimit: Number.POSITIVE_INFINITY } }),
    generateBundle(_options, bundle) {
      for (const out of Object.values(bundle)) {
        if (out.type !== "chunk") continue;
        const kb = new TextEncoder().encode(out.code).length / 1000;
        const office = out.facadeModuleId !== null && OFFICE_ENTRY.test(out.facadeModuleId.replaceAll("\\", "/"));
        const limit = office ? OFFICE_CHUNK_KB : CHUNK_WARN_KB;
        if (kb > limit) this.warn(`${out.fileName} is ${kb.toFixed(0)} kB, over its ${limit} kB ${office ? "office allowance" : "chunk limit"}`);
      }
    },
  };
}

export default defineConfig({
  plugins: [react(), tailwindcss(), chunkBudgets()],
  build: {
    // Vite drops legal comments when it minifies; keep them (`/*! … */`, `@license`, `@preserve`), so
    // the notices of three.js and of the Hermes3D code in the office (src/features/office/index.ts)
    // ship with the code.
    rolldownOptions: { output: { comments: { legal: true } } },
  },
  server: {
    // The backend runs on :8000 in development; the app calls /v1/* on its own origin.
    proxy: { "/v1": "http://localhost:8000", "/healthz": "http://localhost:8000" },
  },
  test: {
    environment: "jsdom",
    // The 3D scene simulates thousands of frames; cap worker contention on small CI hosts.
    maxWorkers: 2,
    testTimeout: 30_000,
    setupFiles: ["src/test/setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
    // The live suite needs a running backend: `npm run test:live` (scripts/e2e.sh) runs it.
    exclude: [...configDefaults.exclude, "src/e2e/**"],
    // The scene-graph tests' renderer ships CommonJS that would load a second copy of three.js;
    // inlined, it shares the app's own (ES module) three and react-three-fiber.
    server: { deps: { inline: ["@react-three/test-renderer"] } },
  },
});

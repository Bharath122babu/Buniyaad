// Live UI suite (src/e2e): jsdom against a real backend that scripts/e2e.sh starts.
// Run it with `npm run test:live` (FF_API_URL must point at the server); `npm test` leaves it out.
import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

const apiUrl = process.env.FF_API_URL ?? "";

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    // Relative URLs (the app's own "/v1/...") resolve against the server, as they would in the browser.
    environmentOptions: { jsdom: { url: apiUrl ? `${apiUrl}/` : "http://localhost/" } },
    setupFiles: ["src/test/setup.ts"],
    // The live suite, plus the client contract test that also needs a server.
    include: ["src/e2e/**/*.test.{ts,tsx}", "src/lib/api/contract.test.ts"],
    provide: { apiUrl },
    testTimeout: 60_000,
    hookTimeout: 30_000,
    // The crawl is split over files; each runs in its own worker with its own jsdom, against the one server.
    fileParallelism: true,
    maxWorkers: 2,
  },
});

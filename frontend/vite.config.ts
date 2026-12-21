import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { configDefaults } from "vitest/config";

// The E2E harness may need to avoid ports already taken by a local dev stack
// (`playwright.integration.config.ts` passes these through). Defaults are the
// documented 5173 → 8765 pair, so a normal `npm run dev` is unchanged.
declare const process: { env: Record<string, string | undefined> };
const apiTarget = process.env.TEST3_E2E_API_TARGET || "http://127.0.0.1:8765";
const webPort = Number(process.env.TEST3_E2E_WEB_PORT || 5173);

export default defineConfig({
  cacheDir: process.env.TEST3_E2E_CACHE_DIR || "node_modules/.vite",
  plugins: [react()],
  server: {
    port: webPort,
    proxy: { "/api": apiTarget },
    fs: { deny: [".env", ".env.*", "*.{crt,pem}", "**/.git/**", "**/projects/**"] },
    watch: { ignored: ["**/projects/**"] },
  },
  test: { environment: "jsdom", exclude: [...configDefaults.exclude, "projects/**", "e2e/**"] },
});

import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const webPort = Number(process.env.TEST3_E2E_WEB_PORT || "5174");
const apiTarget = process.env.TEST3_E2E_API_TARGET || "http://127.0.0.1:8766";

// Discussion E2E only: same app as vite.config.ts, proxied to the dedicated
// scripted backend. Defaults stay 5174/8766; both ports can be moved together
// when a local dev stack already owns the documented pair.
export default defineConfig({
  plugins: [react()],
  cacheDir: process.env.TEST3_E2E_CACHE_DIR || `node_modules/.vite-e2e-discussion-${webPort}`,
  server: { port: webPort, strictPort: true, proxy: { "/api": apiTarget } },
});
#!/usr/bin/env node
/**
 * Mandatory cross-suite E2E entry. Runs every browser suite sequentially so
 * shared ports never overlap and a failure in any suite fails the whole run.
 *
 * Ports can be moved per suite with the documented env variables:
 *   default/mock: TEST3_E2E_WEB_PORT (default 5173)
 *   rework:       TEST3_E2E_WEB_PORT / TEST3_E2E_API_PORT (5182 / 8782)
 *   restart:      TEST3_E2E_WEB_PORT / TEST3_E2E_API_PORT (5183 / 8783)
 *   automation:   TEST3_E2E_WEB_PORT / TEST3_E2E_API_PORT (5184 / 8771)
 *   integration:  TEST3_E2E_WEB_PORT / TEST3_E2E_API_PORT (5173 / 8765)
 *   discussion:   TEST3_E2E_WEB_PORT / TEST3_E2E_API_PORT (5174 / 8766)
 */
import { spawnSync } from "node:child_process";

const suites = [
  ["default/mock", "test:e2e"],
  ["rework", "test:e2e:rework"],
  ["restart", "test:e2e:restart"],
  ["automation", "test:e2e:automation"],
  ["integration", "test:e2e:integration"],
  ["discussion", "test:e2e:discussion"],
];

const results = [];
for (const [name, script] of suites) {
  console.log(`\n=== E2E suite: ${name} (npm run ${script}) ===`);
  const result = spawnSync("npm", ["run", script], {
    stdio: "inherit",
    env: process.env,
    shell: process.platform === "win32",
  });
  results.push({ name, script, status: result.status ?? 1 });
  if ((result.status ?? 1) !== 0) break;
}

console.log("\n=== E2E suite summary ===");
for (const item of results) {
  console.log(`${item.status === 0 ? "PASS" : "FAIL"} ${item.name} (${item.script})`);
}
process.exit(results.some((item) => item.status !== 0) ? 1 : 0);

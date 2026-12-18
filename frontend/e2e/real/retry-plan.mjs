import fs from "node:fs";
import path from "node:path";
import { chromium } from "playwright";

const WEB = process.env.WEB_ORIGIN || "http://127.0.0.1:5276";
const API = process.env.API_ORIGIN || "http://127.0.0.1:8876/api";
const LEADER = process.env.LEADER_BOT_ID || "";
const RUN = process.env.RUN_ID;
const OUT = process.env.OUT_DIR || "e2e/real/shots/retry";
const MAX_WAIT_MS = Number(process.env.MAX_WAIT_MS || 2400000);
fs.mkdirSync(OUT, { recursive: true });

function log(...args) {
  console.log(new Date().toISOString(), ...args);
}

async function api(pathname, options = {}) {
  const response = await fetch(`${API}${pathname}`, {
    ...options,
    headers: { "X-Bot-Id": LEADER, ...(options.headers || {}) },
  });
  const text = await response.text();
  let body;
  try {
    body = JSON.parse(text);
  } catch {
    body = text;
  }
  if (!response.ok) throw new Error(`${response.status} ${pathname}: ${text}`);
  return body;
}

(async () => {
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
  page.setDefaultTimeout(120000);
  const evidence = { run_id: RUN, screenshots: [], consoleErrors: [] };
  page.on("console", (m) => {
    if (m.type() === "error") evidence.consoleErrors.push(m.text());
  });
  const shot = async (name) => {
    await page.screenshot({ path: path.join(OUT, name), fullPage: true });
    evidence.screenshots.push(name);
  };
  try {
    await page.goto(`${WEB}/workstation/${RUN}`, { waitUntil: "domcontentloaded" });
    const retry = page.getByRole("button", { name: "确认重试" });
    await retry.waitFor({ state: "visible", timeout: 120000 });
    await page.waitForTimeout(1000);
    await shot("09-plan-retry-gate.png");
    evidence.gate_text = (await page.locator(".gate-card, [data-testid='stage-overview']").first().innerText().catch(() => "")).slice(0, 3000);
    const responsePromise = page.waitForResponse(
      (r) => r.request().method() === "POST" && r.url().includes("/api/gates/") && r.url().endsWith("/resolve"),
      { timeout: 120000 },
    );
    await retry.click();
    const response = await responsePromise;
    evidence.retry_http_status = response.status();
    log("retry click http", response.status());
    await page.waitForTimeout(3000);
    await shot("10-plan-retry-running.png");
    const started = Date.now();
    let run = null;
    let last = "";
    while (Date.now() - started < MAX_WAIT_MS) {
      run = await api(`/runs/${RUN}`);
      const gates = run.gates || [];
      const pendingPlan = gates.find((g) => g.kind === "PLAN基线确认" && g.status === "pending");
      const pendingFail = [...gates].reverse().find((g) => g.kind === "文档检查失败" && g.status === "pending");
      const lastActivity = `${run.workflow?.stage || ""}:${gates.length}:${run.workflow?.status || ""}`;
      if (lastActivity !== last) {
        last = lastActivity;
        log("run", run.workflow?.stage, run.workflow?.status, "gates", gates.map((g) => `${g.kind}/${g.status}`).join(","));
      }
      if (pendingPlan) break;
      if (pendingFail && Date.now() - started > 5000) {
        evidence.error_gate = pendingFail;
        await shot("11-plan-retry-failure.png");
        throw new Error(`plan retry failed: ${JSON.stringify(pendingFail.payload)}`);
      }
      await page.waitForTimeout(5000);
    }
    run = await api(`/runs/${RUN}`);
    const artifacts = await api(`/runs/${RUN}/artifacts`);
    const gates = run.gates || [];
    const pendingPlan = gates.find((g) => g.kind === "PLAN基线确认" && g.status === "pending");
    if (!pendingPlan) throw new Error("PLAN gate not reached");
    evidence.run_status = run.status;
    evidence.workflow = run.workflow;
    evidence.gates = gates.map((g) => ({ kind: g.kind, status: g.status }));
    evidence.plan_gate = pendingPlan;
    evidence.plan = {
      packages: artifacts.plan?.work_packages || [],
      tasks_count: (artifacts.plan?.tasks || []).length,
      tasks_by_package: (artifacts.plan?.tasks || []).reduce((acc, task) => {
        acc[task.parent] = (acc[task.parent] || 0) + 1;
        return acc;
      }, {}),
    };
    evidence.plan_errors = artifacts.plan_errors;
    evidence.artifacts_plan_tasks = artifacts.plan?.tasks?.length || 0;
    await page.waitForTimeout(2000);
    await shot("12-plan-gate-pending.png");
    fs.writeFileSync(path.join(OUT, "plan-entry-evidence.json"), JSON.stringify(evidence, null, 2));
    log("plan gate pending", evidence.plan.tasks_count, "tasks", JSON.stringify(evidence.plan.tasks_by_package));
    await browser.close();
    process.exit(0);
  } catch (error) {
    evidence.error = String(error?.stack || error);
    fs.writeFileSync(path.join(OUT, "plan-entry-evidence.json"), JSON.stringify(evidence, null, 2));
    try {
      await shot("99-plan-retry-failure.png");
    } catch {}
    log("FAILED", error);
    await browser.close();
    process.exit(2);
  }
})();

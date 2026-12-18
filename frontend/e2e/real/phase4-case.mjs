import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { chromium } from "playwright";

const WEB = process.env.WEB_ORIGIN || "http://127.0.0.1:5174";
const API = process.env.API_ORIGIN || "http://127.0.0.1:8766/api";
const DB = process.env.ISOLATED_DB || "";
const LEADER = process.env.LEADER_BOT_ID || "";
const PROJECT = process.env.PROJECT_ID;
const CASE = process.env.CASE_NAME || "case-a";
const SHOTS = process.env.SHOTS_DIR || "e2e/real/shots";
const IDEA = process.env.IDEA;
const SUPPLEMENT = process.env.SUPPLEMENT || "";
const USER_DECISIONS = (process.env.USER_DECISION || "")
  .split("|||")
  .map((item) => item.trim())
  .filter(Boolean);
const FINITE = process.env.FINITE === "1";
const BUDGET_TOKENS = Number(process.env.BUDGET_TOKENS || 0);
const OUT = path.join(SHOTS, CASE);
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

async function latestSession() {
  const data = await api(`/projects/${PROJECT}/discussion-sessions`);
  const items = data.items || data;
  return items[items.length - 1] || null;
}

async function waitSession(predicate, timeoutMs, label) {
  const started = Date.now();
  let last = null;
  while (Date.now() - started < timeoutMs) {
    last = await latestSession();
    if (last && predicate(last)) return last;
    if (last && last.status === "paused") {
      throw new Error(`discussion paused: ${JSON.stringify(last.checkpoint || {})}`);
    }
    await new Promise((resolve) => setTimeout(resolve, 5000));
  }
  throw new Error(`timeout waiting for ${label}: ${JSON.stringify(last)}`);
}

function setUnlimitedBudget(sessionId) {
  execFileSync("sqlite3", [
    DB,
    `update discussion_sessions set payload=json_set(payload,'$.budget.max_tokens',null,'$.budget.max_wallclock_seconds',null) where session_id='${sessionId}';`,
  ]);
}

function setBudget(sessionId, maxTokens) {
  execFileSync("sqlite3", [
    DB,
    `update discussion_sessions set payload=json_set(payload,'$.budget.max_tokens',${Number(maxTokens)},'$.budget.max_wallclock_seconds',null) where session_id='${sessionId}';`,
  ]);
}

(async () => {
  if (!PROJECT || !IDEA || !DB || !LEADER) {
    throw new Error("PROJECT_ID, IDEA, ISOLATED_DB and LEADER_BOT_ID are required");
  }
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
  const consoleErrors = [];
  const pageErrors = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  page.on("pageerror", (error) => pageErrors.push(error.message));
  const evidence = { case: CASE, project: PROJECT, idea: IDEA, screenshots: [], sessions: [] };

  try {
    log("open project", PROJECT);
    await page.goto(`${WEB}/projects/${PROJECT}`, { waitUntil: "domcontentloaded" });
    await page.getByTestId("disc-view").waitFor({ state: "visible", timeout: 60000 });
    await page.getByLabel("一句话想法").fill(IDEA);
    await page.screenshot({ path: path.join(OUT, "00-composer.png"), fullPage: true });
    evidence.screenshots.push("00-composer.png");
    log("submit idea");
    await page.getByRole("button", { name: "生成需求范围" }).click();
    await page.getByTestId("disc-adopt-scope").waitFor({ state: "visible", timeout: 300000 });
    await page.getByTestId("disc-adopt-scope").waitFor({ state: "attached", timeout: 300000 });
    await page.waitForFunction(
      () => {
        const el = document.querySelector('[data-testid="disc-adopt-scope"]');
        return el && !el.disabled;
      },
      null,
      { timeout: 300000 },
    );
    let session = await latestSession();
    log("scope ready", session.session_id, session.requirement_scope?.version);
    await page.screenshot({ path: path.join(OUT, "01-scope-v1.png"), fullPage: true });
    evidence.screenshots.push("01-scope-v1.png");
    evidence.sessions.push({
      stage: "scope-v1",
      session_id: session.session_id,
      version: session.requirement_scope?.version,
      scope: session.requirement_scope,
    });

    if (SUPPLEMENT) {
      log("revise scope");
      await page.getByLabel("用自然语言修改范围").fill(SUPPLEMENT);
      await page.getByRole("button", { name: "生成修订版" }).click();
      await page.waitForFunction(
        (previous) => {
          const panel = document.querySelector('[data-testid="disc-scope-panel"]');
          return panel && panel.textContent && panel.textContent.includes(`v${previous + 1}`);
        },
        session.requirement_scope.version,
        { timeout: 300000 },
      );
      session = await latestSession();
      log("scope revised", session.requirement_scope?.version);
      await page.screenshot({ path: path.join(OUT, "02-scope-v2-diff.png"), fullPage: true });
      evidence.screenshots.push("02-scope-v2-diff.png");
      evidence.sessions.push({
        stage: "scope-v2",
        session_id: session.session_id,
        version: session.requirement_scope?.version,
        scope: session.requirement_scope,
      });
    }

    if (BUDGET_TOKENS > 0) {
      setBudget(session.session_id, BUDGET_TOKENS);
      log("budget set to", BUDGET_TOKENS);
    } else if (!FINITE) {
      setUnlimitedBudget(session.session_id);
      log("budget set to unlimited");
    } else {
      log("keeping default finite budget");
    }

    log("adopt scope");
    await page.getByTestId("disc-adopt-scope").click();
    await page.getByTestId("disc-chat").waitFor({ state: "visible", timeout: 60000 });
    await page.screenshot({ path: path.join(OUT, "03-dispatch.png"), fullPage: true });
    evidence.screenshots.push("03-dispatch.png");

    log("wait for reviews / synthesis");
    const pendingDecisions = [...USER_DECISIONS];
    for (let decisionAttempt = 0; decisionAttempt < 3; decisionAttempt += 1) {
      const started = Date.now();
      let sawCrossReview = false;
      while (Date.now() - started < 2400000) {
        session = await latestSession();
        if (session.status === "cross_review" && !sawCrossReview) {
          sawCrossReview = true;
          await page.screenshot({ path: path.join(OUT, "04-review-progress.png"), fullPage: true });
          evidence.screenshots.push("04-review-progress.png");
          log("status", session.status);
        }
        if (
          ["converged_pending_human", "awaiting_scope_decision", "budget_exhausted"].includes(
            session.status,
          )
        ) {
          break;
        }
        if (session.status === "paused") {
          throw new Error(`discussion paused: ${JSON.stringify(session.checkpoint || {})}`);
        }
        await page.waitForTimeout(5000);
      }
      log("status", session.status);
      if (!evidence.screenshots.includes("04-review-progress.png")) {
        await page.screenshot({ path: path.join(OUT, "04-review-progress.png"), fullPage: true });
        evidence.screenshots.push("04-review-progress.png");
      }
      if (session.status !== "awaiting_scope_decision") break;
      if (pendingDecisions.length === 0) {
        evidence.sessions.push({ stage: "needs-user", session_id: session.session_id });
        await page.screenshot({ path: path.join(OUT, "05-needs-user.png"), fullPage: true });
        evidence.screenshots.push("05-needs-user.png");
        throw new Error("discussion is waiting for a user scope decision");
      }
      const pendingDecision = pendingDecisions.shift();
      log("answer scope decision", pendingDecision.slice(0, 60));
      await page.getByLabel("补充信息", { exact: true }).fill(pendingDecision);
      await page.getByRole("button", { name: "发送补充" }).click();
      await page.waitForFunction(
        () => {
          const el = document.querySelector('[data-testid="disc-adopt-scope"]');
          return el && !el.disabled;
        },
        null,
        { timeout: 300000 },
      );
      session = await latestSession();
      evidence.sessions.push({
        stage: "scope-decision",
        session_id: session.session_id,
        decision_text: pendingDecision,
        version: session.requirement_scope?.version,
      });
      if (BUDGET_TOKENS > 0) setBudget(session.session_id, BUDGET_TOKENS);
      else if (!FINITE) setUnlimitedBudget(session.session_id);
      await page.getByTestId("disc-adopt-scope").click();
      await page.waitForTimeout(1500);
    }

    if (session.status === "awaiting_scope_decision") {
      evidence.sessions.push({ stage: "needs-user", session_id: session.session_id });
      await page.screenshot({ path: path.join(OUT, "05-needs-user.png"), fullPage: true });
      evidence.screenshots.push("05-needs-user.png");
      throw new Error("discussion is still waiting for a user scope decision");
    }

    if (session.decision_package === null && session.status !== "budget_exhausted") {
      session = await waitSession(
        (current) => current.decision_package !== null || current.status === "budget_exhausted",
        2400000,
        "synthesis / decision package",
      );
    }
    log("decision package", Boolean(session.decision_package), session.status);
    evidence.sessions.push({
      stage: "decision",
      session_id: session.session_id,
      status: session.status,
      tokens_used: session.tokens_used,
      tokens_by_phase: session.tokens_by_phase,
      final_report: session.final_requirement_report,
      checkpoint: session.checkpoint,
      decision_sha256: session.decision_package?.sha256,
    });

    if (session.status === "budget_exhausted") {
      await page.screenshot({ path: path.join(OUT, "06-budget-stop.png"), fullPage: true });
      evidence.screenshots.push("06-budget-stop.png");
      fs.writeFileSync(path.join(OUT, "evidence.json"), JSON.stringify({ ...evidence, consoleErrors, pageErrors }, null, 2));
      log("stopped at budget_exhausted");
      await browser.close();
      process.exit(4);
    }

    const dialog = page.getByTestId("disc-approval-dialog");
    await dialog.waitFor({ state: "visible", timeout: 120000 });
    await page.waitForTimeout(1500);
    await page.screenshot({ path: path.join(OUT, "05-approval.png"), fullPage: true });
    evidence.screenshots.push("05-approval.png");
    const dialogText = await dialog.innerText();
    evidence.approval_dialog = dialogText.slice(0, 4000);

    const approve = dialog.getByRole("button", { name: "通过，进入设计规格" });
    const approveDisabled = await approve.isDisabled();
    evidence.approve_disabled = approveDisabled;
    if (approveDisabled) {
      await page.screenshot({ path: path.join(OUT, "06-budget-handoff.png"), fullPage: true });
      evidence.screenshots.push("06-budget-handoff.png");
      fs.writeFileSync(path.join(OUT, "evidence.json"), JSON.stringify({ ...evidence, consoleErrors, pageErrors }, null, 2));
      log("approval is blocked by the server-side gates");
      await browser.close();
      process.exit(5);
    }
    log("approve");
    const approvedResponse = page.waitForResponse(
      (response) =>
        response.request().method() === "POST" &&
        response.url().endsWith(`/api/discussion-sessions/${session.session_id}/resolve`),
    );
    await approve.click();
    const approved = await approvedResponse;
    evidence.approval_http_status = approved.status();
    log("approval http", approved.status());
    await dialog.waitFor({ state: "hidden", timeout: 120000 });
    await page.waitForTimeout(3000);
    await page.screenshot({ path: path.join(OUT, "06-design-entry.png"), fullPage: true });
    evidence.screenshots.push("06-design-entry.png");

    session = await latestSession();
    evidence.sessions.push({
      stage: "approved",
      session_id: session.session_id,
      status: session.status,
      tokens_used: session.tokens_used,
      tokens_by_phase: session.tokens_by_phase,
    });
    evidence.final_status = session.status;
    evidence.consoleErrors = consoleErrors;
    evidence.pageErrors = pageErrors;
    fs.writeFileSync(path.join(OUT, "evidence.json"), JSON.stringify(evidence, null, 2));
    log("done", session.status);
    await browser.close();
  } catch (error) {
    try {
      await page.screenshot({ path: path.join(OUT, "99-failure.png"), fullPage: true });
      evidence.screenshots.push("99-failure.png");
    } catch {}
    evidence.error = String(error?.stack || error);
    evidence.consoleErrors = consoleErrors;
    evidence.pageErrors = pageErrors;
    fs.writeFileSync(path.join(OUT, "evidence.json"), JSON.stringify(evidence, null, 2));
    log("FAILED", error);
    await browser.close();
    process.exit(2);
  }
})();

import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { chromium } from "playwright";

const WEB = process.env.WEB_ORIGIN || "http://127.0.0.1:5276";
const API = process.env.API_ORIGIN || "http://127.0.0.1:8876/api";
const DB = process.env.ISOLATED_DB || "";
const LEADER = process.env.LEADER_BOT_ID || "";
const PROJECT = process.env.PROJECT_ID;
const CASE = process.env.CASE_NAME || "case";
const SHOTS = process.env.SHOTS_DIR || "e2e/real/shots";
const IDEA = process.env.IDEA;
const SUPPLEMENT = process.env.SUPPLEMENT || "";
const USER_DECISIONS = (process.env.USER_DECISION || "")
  .split("|||")
  .map((item) => item.trim())
  .filter(Boolean);
const FINITE = process.env.FINITE === "1";
const BUDGET_TOKENS = Number(process.env.BUDGET_TOKENS || 0);
const CONFIRM_DESIGN = process.env.CONFIRM_DESIGN === "1";
const MAX_DESIGN_MS = Number(process.env.MAX_DESIGN_MS || 1800000);
const MAX_PLAN_MS = Number(process.env.MAX_PLAN_MS || 1800000);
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

function nowMs() {
  return Date.now();
}

(async () => {
  if (!PROJECT || !IDEA || !LEADER) {
    throw new Error("PROJECT_ID, IDEA, LEADER_BOT_ID are required");
  }
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
  page.setDefaultTimeout(60000);
  const consoleErrors = [];
  const pageErrors = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  page.on("pageerror", (error) => pageErrors.push(error.message));
  const evidence = {
    case: CASE,
    project: PROJECT,
    leader_bot: LEADER,
    idea: IDEA,
    finite_default: FINITE,
    budget_override: BUDGET_TOKENS || (FINITE ? "default" : "unlimited"),
    screenshots: [],
    sessions: [],
  };
  const shot = async (name) => {
    await page.screenshot({ path: path.join(OUT, name), fullPage: true });
    evidence.screenshots.push(name);
  };
  const saveEvidence = () => {
    evidence.consoleErrors = consoleErrors;
    evidence.pageErrors = pageErrors;
    fs.writeFileSync(
      path.join(OUT, "evidence.json"),
      JSON.stringify(evidence, null, 2),
    );
  };

  try {
    log("open project", PROJECT);
    await page.goto(`${WEB}/projects/${PROJECT}`, { waitUntil: "domcontentloaded" });
    await page.getByTestId("disc-view").waitFor({ state: "visible", timeout: 60000 });
    await page.getByLabel("一句话想法").fill(IDEA);
    await shot("00-composer.png");
    log("submit idea");
    await page.getByRole("button", { name: "生成需求范围" }).click();
    await page.getByTestId("disc-adopt-scope").waitFor({ state: "attached", timeout: 600000 });
    await page.waitForFunction(
      () => {
        const el = document.querySelector('[data-testid="disc-adopt-scope"]');
        return el && !el.disabled;
      },
      null,
      { timeout: 600000 },
    );
    let session = await latestSession();
    log("scope ready", session.session_id, session.requirement_scope?.version);
    await shot("01-scope-v1.png");
    evidence.sessions.push({
      stage: "scope-v1",
      session_id: session.session_id,
      version: session.requirement_scope?.version,
      scope: session.requirement_scope,
    });

    if (SUPPLEMENT) {
      log("revise scope");
      const previousVersion = session.requirement_scope.version;
      await page.getByLabel("用自然语言修改范围").fill(SUPPLEMENT);
      await page.getByRole("button", { name: "生成修订版" }).click();
      await page.waitForFunction(
        (previous) => {
          const panel = document.querySelector('[data-testid="disc-scope-panel"]');
          return panel && panel.textContent && panel.textContent.includes(`v${previous + 1}`);
        },
        previousVersion,
        { timeout: 600000 },
      );
      session = await latestSession();
      log("scope revised", session.requirement_scope?.version);
      await shot("02-scope-v2-diff.png");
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
      log("keeping default finite budget", session.budget);
    }

    log("adopt scope");
    await page.getByTestId("disc-adopt-scope").click();
    await page.getByTestId("disc-chat").waitFor({ state: "visible", timeout: 60000 });
    await shot("03-dispatch.png");

    const pendingDecisions = [...USER_DECISIONS];
    for (let decisionAttempt = 0; decisionAttempt < 4; decisionAttempt += 1) {
      const started = nowMs();
      let sawCrossReview = false;
      while (nowMs() - started < 3000000) {
        session = await latestSession();
        if (session.status === "cross_review" && !sawCrossReview) {
          sawCrossReview = true;
          await shot("04-review-progress.png");
          log("status", session.status);
        }
        if (
          [
            "converged_pending_human",
            "awaiting_scope_decision",
            "budget_exhausted",
            "terminated",
            "rejected",
          ].includes(session.status)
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
        await shot("04-review-progress.png");
      }
      if (session.status !== "awaiting_scope_decision") break;
      evidence.sessions.push({
        stage: "needs-user",
        session_id: session.session_id,
        user_decisions: session.requirement_report?.user_decisions || [],
      });
      if (pendingDecisions.length === 0) {
        await shot("05-needs-user.png");
        saveEvidence();
        throw new Error(
          `discussion is waiting for a user scope decision: ${JSON.stringify(
            session.requirement_report?.user_decisions || [],
          )}`,
        );
      }
      const pendingDecision = pendingDecisions.shift();
      log("answer scope decision", pendingDecision.slice(0, 80));
      await page.getByLabel("补充信息", { exact: true }).fill(pendingDecision);
      await page.getByRole("button", { name: "发送补充" }).click();
      await page.waitForFunction(
        () => {
          const el = document.querySelector('[data-testid="disc-adopt-scope"]');
          return el && !el.disabled;
        },
        null,
        { timeout: 600000 },
      );
      session = await latestSession();
      evidence.sessions.push({
        stage: "scope-decision",
        session_id: session.session_id,
        decision_text: pendingDecision,
        version: session.requirement_scope?.version,
        scope: session.requirement_scope,
      });
      await shot(`05-scope-decision-v${session.requirement_scope?.version}.png`);
      if (BUDGET_TOKENS > 0) setBudget(session.session_id, BUDGET_TOKENS);
      else if (!FINITE) setUnlimitedBudget(session.session_id);
      await page.getByTestId("disc-adopt-scope").click();
      await page.waitForTimeout(1500);
    }

    if (session.status === "awaiting_scope_decision") {
      await shot("05-needs-user.png");
      saveEvidence();
      throw new Error("discussion is still waiting for a user scope decision");
    }

    if (session.decision_package === null && session.status !== "budget_exhausted") {
      const started = nowMs();
      while (nowMs() - started < 900000) {
        session = await latestSession();
        if (session.decision_package !== null || session.status === "budget_exhausted") break;
        await page.waitForTimeout(5000);
      }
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
      await shot("06-budget-stop.png");
      evidence.final_status = session.status;
      saveEvidence();
      log("stopped at budget_exhausted");
      await browser.close();
      process.exit(4);
    }

    const dialog = page.getByTestId("disc-approval-dialog");
    await dialog.waitFor({ state: "visible", timeout: 180000 });
    await page.waitForTimeout(1000);
    await shot("05-approval.png");
    evidence.approval_dialog = (await dialog.innerText()).slice(0, 6000);
    const approve = dialog.getByRole("button", { name: "通过，进入设计规格" });
    const approveDisabled = await approve.isDisabled();
    evidence.approve_disabled = approveDisabled;
    if (approveDisabled) {
      await shot("06-approval-blocked.png");
      evidence.final_status = "approval_blocked_" + session.status;
      evidence.final_report = session.final_requirement_report;
      saveEvidence();
      log("approval is blocked by server-side gates");
      await browser.close();
      process.exit(5);
    }
    log("approve");
    const approvedResponsePromise = page.waitForResponse(
      (response) =>
        response.request().method() === "POST" &&
        response.url().endsWith(`/api/discussion-sessions/${session.session_id}/resolve`),
      { timeout: 120000 },
    );
    await approve.click();
    const approved = await approvedResponsePromise;
    evidence.approval_http_status = approved.status();
    log("approval http", approved.status());
    await dialog.waitFor({ state: "hidden", timeout: 120000 });
    await page.waitForTimeout(2000);
    await shot("06-design-entry.png");

    session = await latestSession();
    evidence.sessions.push({
      stage: "approved",
      session_id: session.session_id,
      status: session.status,
      tokens_used: session.tokens_used,
      tokens_by_phase: session.tokens_by_phase,
      decision_sha256: session.decision_package?.sha256,
    });

    let runId = session.workflow?.run_id || null;
    for (let index = 0; index < 60 && !runId; index += 1) {
      await page.waitForTimeout(1000);
      session = await latestSession();
      runId = session.workflow?.run_id || null;
    }
    if (!runId) throw new Error("design run id was not exposed after approval");
    evidence.run_id = runId;

    const designStarted = nowMs();
    let run = null;
    let lastStatus = "";
    while (nowMs() - designStarted < MAX_DESIGN_MS) {
      run = await api(`/runs/${runId}`);
      const progress = run.workflow?.design_progress || {};
      const status = progress.status || run.workflow?.stage || "unknown";
      if (status !== lastStatus) {
        lastStatus = status;
        log("design status", status, progress.step || "", progress.message || "");
        if (status === "running") await shot("07-design-running.png");
        if (status === "failed" || status === "blocked") await shot("07-design-failure.png");
      }
      if (status === "awaiting_confirmation") break;
      if (status === "failed" || status === "blocked") {
        const artifacts = await api(`/runs/${runId}/artifacts`).catch(() => null);
        evidence.design = {
          status,
          progress,
          workflow: run.workflow,
          artifacts: artifacts
            ? {
                design_errors: artifacts.design_errors,
                design_diagnostics: artifacts.design_diagnostics,
                design_progress: artifacts.design_progress,
                design_reviews: artifacts.design_reviews,
              }
            : null,
        };
        await shot("07-design-failure.png");
        saveEvidence();
        log("design failed/blocked", JSON.stringify(progress));
        await browser.close();
        process.exit(6);
      }
      await page.waitForTimeout(5000);
    }
    if (!run || run.workflow?.design_progress?.status !== "awaiting_confirmation") {
      throw new Error("design did not reach awaiting_confirmation before timeout");
    }
    session = await latestSession();
    const artifacts = await api(`/runs/${runId}/artifacts`);
    evidence.design = {
      run_id: runId,
      status: "awaiting_confirmation",
      workflow: run.workflow,
      progress: run.workflow?.design_progress,
      reviews: run.workflow?.design_progress?.reviews || artifacts.design_reviews,
      modules: artifacts.design?.modules || [],
      interfaces: artifacts.design?.interfaces || [],
      spec_features: artifacts.spec?.features || [],
      spec_out_of_scope: artifacts.spec?.out_of_scope || [],
      rework_used: run.workflow?.design_progress?.rework_used,
      max_rewrites: run.workflow?.design_progress?.max_rewrites,
      approval_required_design_sha256: artifacts.gates?.at?.(-1)?.payload?.design_sha256,
    };
    await page.getByTestId("disc-design-workspace").waitFor({ state: "visible", timeout: 120000 });
    await page.getByTestId("disc-design-review").waitFor({ state: "visible", timeout: 120000 });
    await shot("07-design-pending-confirmation.png");

    if (CONFIRM_DESIGN) {
      log("confirm design");
      const confirmButton = page.getByRole("button", { name: "批准设计基线" });
      await confirmButton.waitFor({ state: "visible", timeout: 120000 });
      const confirmStarted = nowMs();
      const planResponsePromise = page.waitForResponse(
        (response) =>
          response.request().method() === "POST" &&
          response.url().includes("/api/gates/") &&
          response.url().endsWith("/resolve"),
        { timeout: MAX_PLAN_MS },
      );
      await confirmButton.click();
      await page.getByTestId("disc-design-wait").waitFor({ state: "visible", timeout: 120000 });
      let confirmedRun = null;
      let planResponse = null;
      try {
        planResponse = await planResponsePromise;
        evidence.plan_entry_http_status = planResponse.status();
      } catch {
        evidence.plan_entry_http_status = null;
      }
      while (nowMs() - confirmStarted < MAX_PLAN_MS) {
        confirmedRun = await api(`/runs/${runId}`);
        const workflow = confirmedRun.workflow || {};
        if (
          workflow.design_approved &&
          (workflow.plan_approved || workflow.stage === "plan_pending" || workflow.stage === "blocked")
        ) {
          break;
        }
        await page.waitForTimeout(2000);
      }
      confirmedRun = await api(`/runs/${runId}`);
      session = await latestSession();
      await page.waitForTimeout(2000);
      await shot("08-design-confirmed-plan-entry.png");
      evidence.design_confirmation = {
        run_id: runId,
        workflow: confirmedRun.workflow,
        baseline_hashes: confirmedRun.workflow?.baseline_hashes || {},
        session_status: session.status,
        approved_decision_sha256: session.decision_package?.sha256,
        artifacts_after: {
          design_errors: (await api(`/runs/${runId}/artifacts`)).design_errors,
        },
      };
    }

    evidence.final_status = session.status;
    saveEvidence();
    log("done", session.status);
    await browser.close();
  } catch (error) {
    try {
      await shot("99-failure.png");
    } catch {}
    evidence.error = String(error?.stack || error);
    saveEvidence();
    log("FAILED", error);
    await browser.close();
    process.exit(2);
  }
})();

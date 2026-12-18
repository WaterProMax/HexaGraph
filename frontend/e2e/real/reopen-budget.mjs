import fs from "node:fs";
import path from "node:path";
import { chromium } from "playwright";

const WEB = process.env.WEB_ORIGIN || "http://localhost:5279";
const API = process.env.API_ORIGIN || "http://127.0.0.1:8879/api";
const PROJECT = process.env.PROJECT_ID;
const LEADER = process.env.LEADER_BOT_ID;
const OLD_SESSION = process.env.OLD_SESSION_ID;
const OUT = process.env.OUT_DIR;
fs.mkdirSync(OUT, { recursive: true });
const evidence = { project: PROJECT, old_session: OLD_SESSION, screenshots: [], responses: [] };
const shot = async (page, name) => {
  await page.screenshot({ path: path.join(OUT, name), fullPage: true });
  evidence.screenshots.push(name);
};
async function sessions() {
  const r = await fetch(`${API}/projects/${PROJECT}/discussion-sessions`, {
    headers: { "X-Bot-Id": LEADER },
  });
  return (await r.json()).items || [];
}
(async () => {
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
  page.setDefaultTimeout(120000);
  try {
    await page.goto(`${WEB}/projects/${PROJECT}`, { waitUntil: "domcontentloaded" });
    const dialog = page.getByTestId("disc-approval-dialog");
    await dialog.waitFor({ state: "visible", timeout: 120000 });
    await page.getByRole("button", { name: "打回重新讨论" }).click();
    await page.getByLabel("打回意见").fill("预算不足，按打回流程创建新会话继续讨论。");
    await page.waitForTimeout(300);
    await shot(page, "07-reopen-comment.png");
    const resolveResponse = page.waitForResponse(
      (r) => r.request().method() === "POST" && r.url().endsWith(`/api/discussion-sessions/${OLD_SESSION}/resolve`),
      { timeout: 120000 },
    );
    const createResponse = page.waitForResponse(
      (r) => r.request().method() === "POST" && r.url().endsWith(`/api/projects/${PROJECT}/discussion-sessions`),
      { timeout: 120000 },
    );
    await page.getByRole("button", { name: "确认打回并重新讨论" }).click();
    const rr = await resolveResponse;
    const cr = await createResponse;
    evidence.responses.push({
      kind: "resolve_rejected",
      status: rr.status(),
      body: (await rr.text()).slice(0, 800),
    });
    evidence.responses.push({
      kind: "create_session",
      status: cr.status(),
      body: (await cr.text()).slice(0, 2000),
    });
    await page.waitForTimeout(3000);
    await shot(page, "08-reopened-session.png");
    const items = await sessions();
    const created = items.find((s) => s.previous_session_id === OLD_SESSION) || null;
    evidence.created_session = created ? {
      session_id: created.session_id,
      previous_session_id: created.previous_session_id,
      status: created.status,
      scope_version: created.requirement_scope?.version,
      scope_status: created.requirement_scope?.status,
    } : null;
    const old = items.find((s) => s.session_id === OLD_SESSION);
    evidence.old_session_after = old ? { status: old.status, resolution_comment: old.resolution_comment || null } : null;
    fs.writeFileSync(path.join(OUT, "reopen-evidence.json"), JSON.stringify(evidence, null, 2));
    console.log("done", JSON.stringify(evidence.created_session));
    await browser.close();
    process.exit(evidence.created_session ? 0 : 2);
  } catch (error) {
    evidence.error = String(error?.stack || error);
    fs.writeFileSync(path.join(OUT, "reopen-evidence.json"), JSON.stringify(evidence, null, 2));
    try { await shot(page, "99-reopen-failure.png"); } catch {}
    console.log("FAILED", error);
    await browser.close();
    process.exit(2);
  }
})();

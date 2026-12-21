#!/usr/bin/env node
/* Real Chromium runner for external browser acceptance suites.
 * Only talks to the supplied local origin; never executes suite-provided code.
 */
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');

function fail(message) {
  process.stdout.write(JSON.stringify({ status: 'failed', errors: [String(message)] }));
  process.exit(1);
}

async function main() {
  const [url, suiteFile, phase, outputFile, screenshotDir] = process.argv.slice(2);
  if (!url || !suiteFile || !phase || !outputFile || !screenshotDir) fail('usage');
  const suite = JSON.parse(fs.readFileSync(suiteFile, 'utf8'));
  const steps = Array.isArray(suite[phase]) ? suite[phase] : [];
  fs.mkdirSync(screenshotDir, { recursive: true });
  let chromium;
  try {
    ({ chromium } = require('playwright'));
  } catch (error) {
    process.stdout.write(JSON.stringify({ status: 'unverified', reason: `playwright unavailable: ${error.message}` }));
    process.exit(0);
  }
  const origin = new URL(url).origin;
  const errors = [];
  const pageErrors = [];
  let browser;
  try {
    browser = await chromium.launch({ headless: true });
    const context = await browser.newContext({ serviceWorkers: 'block', acceptDownloads: false });
    await context.route('**/*', async (route) => {
      const target = route.request().url();
      if (target.startsWith(origin + '/') || target === origin) return route.continue();
      return route.abort();
    });
    const page = await context.newPage();
    page.on('pageerror', (error) => pageErrors.push(String(error)));
    page.on('websocket', (ws) => { try { ws.close(); } catch (_) {} });
    await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 10000 });
    const observations = [];
    for (const step of steps) {
      const actions = Array.isArray(step.actions) ? step.actions : [];
      if (!step.id || !Array.isArray(actions) || actions.length > 16) throw new Error(`invalid step ${step.id || '?'}`);
      for (const action of actions) {
        const op = action.op;
        const selector = action.selector || '';
        if (!['click', 'fill', 'visible', 'count', 'reload', 'navigation'].includes(op)) throw new Error(`unsupported action ${op}`);
        if (op === 'reload') {
          await page.reload({ waitUntil: 'domcontentloaded', timeout: 8000 });
        } else if (op === 'navigation') {
          if (!action.value) throw new Error('navigation requires button name');
          await page.getByRole('navigation').getByRole('button', { name: action.value, exact: true }).click({ timeout: 4000 });
        } else if (op === 'click') {
          if (!selector) throw new Error('click requires selector');
          if (action.response_path) {
            const [response] = await Promise.all([
              page.waitForResponse((r) => new URL(r.url()).pathname === action.response_path, { timeout: 5000 }),
              page.locator(selector).first().click({ timeout: 4000 }),
            ]);
            if (!response.ok()) throw new Error(`click response ${action.response_path} status ${response.status()}`);
          } else {
            await page.locator(selector).first().click({ timeout: 4000 });
          }
        } else if (op === 'fill') {
          if (!selector || typeof action.value !== 'string') throw new Error('fill requires selector/value');
          await page.locator(selector).first().fill(action.value, { timeout: 4000 });
        } else if (op === 'visible') {
          if (!selector) throw new Error('visible requires selector');
          await page.locator(selector).first().waitFor({ state: 'visible', timeout: 4000 });
        } else if (op === 'count') {
          if (!selector) throw new Error('count requires selector');
          const actual = await page.locator(selector).count();
          if (action.value !== undefined && actual !== action.value) throw new Error(`count ${selector}: expected ${action.value}, got ${actual}`);
        }
      }
      const expected = step.expected || {};
      if (!expected.op || !expected.selector) throw new Error(`step ${step.id} missing expected observation`);
      let actual;
      const deadline = Date.now() + 4000;
      while (true) {
        if (expected.op === 'text') {
          actual = (await page.locator(expected.selector).first().textContent({ timeout: 4000 })) || '';
        } else if (expected.op === 'count' || expected.op === 'absent') {
          actual = await page.locator(expected.selector).count();
        } else if (expected.op === 'visible') {
          actual = await page.locator(expected.selector).first().isVisible();
        } else {
          throw new Error(`unsupported observation ${expected.op}`);
        }
        const ok = expected.op === 'text'
          ? (expected.value === undefined || actual.trim() === String(expected.value))
          : expected.op === 'count' ? actual === expected.value
            : expected.op === 'visible' ? actual === true : actual === 0;
        if (ok || Date.now() >= deadline) break;
        await page.waitForTimeout(100);
      }
      if (expected.op === 'text' && expected.value !== undefined && actual.trim() !== String(expected.value)) {
        throw new Error(`step ${step.id} text ${expected.selector}: expected ${JSON.stringify(expected.value)}, got ${JSON.stringify(actual.trim())}`);
      } else if (expected.op === 'count' && actual !== expected.value) {
        throw new Error(`step ${step.id} count ${expected.selector}: expected ${expected.value}, got ${actual}`);
      } else if (expected.op === 'visible' && actual !== true) {
        throw new Error(`step ${step.id} ${expected.selector} not visible`);
      } else if (expected.op === 'absent' && actual !== 0) {
        throw new Error(`step ${step.id} expected absent ${expected.selector}, got ${actual}`);
      }
      const shotName = `${String(observations.length + 1).padStart(2, '0')}-${String(step.id).replace(/[^A-Za-z0-9_-]/g, '_')}.png`;
      const shotBytes = await page.screenshot({ fullPage: true });
      fs.writeFileSync(path.join(screenshotDir, shotName), shotBytes);
      observations.push({
        id: step.id,
        actual,
        expected: expected.value === undefined ? true : expected.value,
        screenshot: shotName,
        screenshot_sha256: crypto.createHash('sha256').update(shotBytes).digest('hex'),
        url: page.url(),
      });
    }
    if (pageErrors.length) errors.push(...pageErrors.map((e) => `pageerror: ${e}`));
    const result = {
      status: errors.length ? 'failed' : 'passed',
      phase, origin,
      observations,
      errors,
      screenshots: observations.map((o) => o.screenshot),
    };
    fs.writeFileSync(outputFile, JSON.stringify(result, null, 2));
    process.stdout.write(JSON.stringify(result));
  } catch (error) {
    const result = { status: 'failed', phase, origin, observations: [], errors: [String(error.message || error)], screenshots: [] };
    fs.writeFileSync(outputFile, JSON.stringify(result, null, 2));
    process.stdout.write(JSON.stringify(result));
  } finally {
    if (browser) await browser.close().catch(() => {});
  }
}

main().catch((error) => fail(error && error.message ? error.message : error));

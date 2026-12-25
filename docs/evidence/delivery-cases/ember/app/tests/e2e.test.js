"use strict";

const { test, after } = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawn } = require("node:child_process");

const ROOT = path.resolve(__dirname, "..");

function randomPort() {
  return 35000 + Math.floor(Math.random() * 10000);
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

function makeTmpDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "ember-e2e-"));
}

async function waitForHealth(base, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  let lastErr = null;
  while (Date.now() < deadline) {
    try {
      const res = await fetch(base + "/health");
      if (res.status === 200) return;
      lastErr = new Error("health status " + res.status);
    } catch (err) {
      lastErr = err;
    }
    await sleep(50);
  }
  throw new Error("server did not become healthy: " + (lastErr && lastErr.message));
}

function startServer(tmpDir, port) {
  const child = spawn(process.execPath, ["server.js"], {
    cwd: ROOT,
    env: {
      ...process.env,
      HOST: "127.0.0.1",
      PORT: String(port),
      HEXAGRAPH_DATA_DIR: tmpDir,
    },
    stdio: "ignore",
  });
  const base = `http://127.0.0.1:${port}`;
  return { child, base };
}

async function stopServer(child) {
  if (!child || child.exitCode !== null) return;
  await new Promise((resolve) => {
    let done = false;
    const finish = () => {
      if (done) return;
      done = true;
      resolve();
    };
    child.once("exit", finish);
    try {
      child.kill("SIGTERM");
    } catch (_) {
      finish();
      return;
    }
    setTimeout(() => {
      try {
        child.kill("SIGKILL");
      } catch (_) {
        /* ignore */
      }
      finish();
    }, 2000);
  });
}

async function req(base, method, urlPath, body) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    opts.headers["content-type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(base + urlPath, opts);
  let json = null;
  const text = await res.text();
  try {
    json = text ? JSON.parse(text) : null;
  } catch (_) {
    json = null;
  }
  return { status: res.status, body: json, text };
}

function itemOf(state, bean) {
  return state.stock.items.find((i) => i.bean === bean);
}

test("端到端验收：并发超订、取消回滚、重复入库、精度、非法跳转、重启持久化", async () => {
  const tmpDir = makeTmpDir();
  let server = startServer(tmpDir, randomPort());

  try {
    await waitForHealth(server.base, 5000);

    // 1) /health 与根页面必需 id，以及试算
    const health = await req(server.base, "GET", "/health");
    assert.strictEqual(health.status, 200);
    assert.strictEqual(health.body.status, "OK");

    const page = await req(server.base, "GET", "/");
    assert.strictEqual(page.status, 200);
    for (const id of [
      "code",
      "grams",
      "reserve",
      "notice",
      "water",
      "natural",
      "finished",
      "cost",
      "stock",
      "receipt",
      "amount",
      "receive",
      "production",
    ]) {
      assert.ok(
        page.text.includes(`id="${id}"`) || page.text.includes(`id='${id}'`),
        `页面缺少 id=${id}`
      );
    }

    const quote = await req(server.base, "POST", "/api/quote", { grams: 2000 });
    assert.strictEqual(quote.status, 200);
    assert.strictEqual(quote.body.cost, 192);

    // 2) 并发超订
    const initial = await req(server.base, "GET", "/api/state");
    assert.strictEqual(initial.status, 200);
    assert.strictEqual(itemOf(initial.body, "W").actual, 6000);
    assert.strictEqual(itemOf(initial.body, "N").actual, 4000);

    const codes = [];
    for (let i = 1; i <= 10; i++) codes.push("C" + String(i).padStart(2, "0"));

    const results = await Promise.all(
      codes.map((code) =>
        req(server.base, "POST", "/api/batches", { code, grams: 2000 })
      )
    );

    const created = results.filter((r) => r.status === 201);
    const rejected = results.filter((r) => r.status === 409);
    assert.strictEqual(created.length, 5, "应恰好 5 个 201");
    assert.strictEqual(rejected.length, 5, "应恰好 5 个 409");
    for (const r of rejected) {
      assert.ok(
        typeof r.body.error === "string" && r.body.error.includes("原料不足"),
        "409 error 应含 原料不足"
      );
    }

    const afterOverbook = await req(server.base, "GET", "/api/state");
    const wAfter = itemOf(afterOverbook.body, "W");
    const nAfter = itemOf(afterOverbook.body, "N");
    assert.strictEqual(wAfter.available, 0);
    assert.ok(wAfter.available >= 0 && nAfter.available >= 0, "可用量不得为负");
    assert.ok(wAfter.actual >= 0 && nAfter.actual >= 0, "实存不得为负");

    // 3) 取消回滚
    const successCodes = codes.filter((_, idx) => results[idx].status === 201);
    for (const code of successCodes) {
      const cancel = await req(server.base, "POST", `/api/batches/${code}/cancel`);
      assert.strictEqual(cancel.status, 200, `取消 ${code} 应 200`);
      const st = cancel.body.batch ? cancel.body.batch.status : cancel.body.status;
      assert.strictEqual(st, "已取消");
    }

    const afterCancel = await req(server.base, "GET", "/api/state");
    assert.strictEqual(itemOf(afterCancel.body, "W").actual, 6000);
    assert.strictEqual(itemOf(afterCancel.body, "N").actual, 4000);
    assert.strictEqual(itemOf(afterCancel.body, "W").reserved, 0);
    assert.strictEqual(itemOf(afterCancel.body, "N").reserved, 0);

    const firstCancelled = successCodes[0];
    const cancelAgain = await req(
      server.base,
      "POST",
      `/api/batches/${firstCancelled}/cancel`
    );
    assert.strictEqual(cancelAgain.status, 409);
    const startCancelled = await req(
      server.base,
      "POST",
      `/api/batches/${firstCancelled}/start`
    );
    assert.strictEqual(startCancelled.status, 409);

    // 4) 重复开单
    const b01 = await req(server.base, "POST", "/api/batches", {
      code: "B01",
      grams: 2000,
    });
    assert.strictEqual(b01.status, 201);
    const b01dup = await req(server.base, "POST", "/api/batches", {
      code: "B01",
      grams: 2000,
    });
    assert.strictEqual(b01dup.status, 409);
    const b01cancel = await req(server.base, "POST", "/api/batches/B01/cancel");
    assert.strictEqual(b01cancel.status, 200);

    const afterB01Cancel = await req(server.base, "GET", "/api/state");
    assert.strictEqual(itemOf(afterB01Cancel.body, "W").actual, 6000);
    assert.strictEqual(itemOf(afterB01Cancel.body, "N").actual, 4000);
    assert.strictEqual(itemOf(afterB01Cancel.body, "W").reserved, 0);
    assert.strictEqual(itemOf(afterB01Cancel.body, "N").reserved, 0);

    // 5) 开炉扣减与非法流转
    const b03 = await req(server.base, "POST", "/api/batches", {
      code: "B03",
      grams: 2000,
    });
    assert.strictEqual(b03.status, 201);
    const b03start = await req(server.base, "POST", "/api/batches/B03/start");
    assert.strictEqual(b03start.status, 200);
    const b03started = b03start.body.batch ? b03start.body.batch : b03start.body;
    assert.strictEqual(b03started.status, "烘焙中");

    const afterStart = await req(server.base, "GET", "/api/state");
    assert.strictEqual(itemOf(afterStart.body, "W").actual, 4800);
    assert.strictEqual(itemOf(afterStart.body, "N").actual, 3200);

    const b03startAgain = await req(server.base, "POST", "/api/batches/B03/start");
    assert.strictEqual(b03startAgain.status, 409);
    const afterStartAgain = await req(server.base, "GET", "/api/state");
    assert.strictEqual(itemOf(afterStartAgain.body, "W").actual, 4800);

    // 6) 完工校验与精度
    const badFinish = await req(server.base, "POST", "/api/batches/B03/finish", {
      yieldGrams: 2100,
    });
    assert.strictEqual(badFinish.status, 400);
    assert.ok(
      typeof badFinish.body.error === "string" &&
        badFinish.body.error.includes("成品重量无效"),
      "400 error 应含 成品重量无效"
    );

    const goodFinish = await req(server.base, "POST", "/api/batches/B03/finish", {
      yieldGrams: 1600,
    });
    assert.strictEqual(goodFinish.status, 200);
    const finishedBatch = goodFinish.body.batch
      ? goodFinish.body.batch
      : goodFinish.body;
    assert.strictEqual(finishedBatch.status, "已完成");
    assert.strictEqual(goodFinish.body.lossRate, 20);
    assert.strictEqual(goodFinish.body.unitCost, 120);

    const afterFinish = await req(server.base, "GET", "/api/state");
    assert.strictEqual(afterFinish.body.finishedTotal, 1600);

    const finishAgain = await req(server.base, "POST", "/api/batches/B03/finish", {
      yieldGrams: 1600,
    });
    assert.strictEqual(finishAgain.status, 409);

    // 7) 来货与重启持久化
    const receipt = await req(server.base, "POST", "/api/receipts", {
      receiptNo: "R01",
      grams: 500,
    });
    assert.strictEqual(receipt.status, 200);
    const receiptDup = await req(server.base, "POST", "/api/receipts", {
      receiptNo: "R01",
      grams: 500,
    });
    assert.strictEqual(receiptDup.status, 409);
    assert.ok(
      typeof receiptDup.body.error === "string" &&
        receiptDup.body.error.includes("来货单号重复"),
      "409 error 应含 来货单号重复"
    );

    const beforeRestart = await req(server.base, "GET", "/api/state");
    assert.strictEqual(itemOf(beforeRestart.body, "W").actual, 5300);
    assert.strictEqual(itemOf(beforeRestart.body, "N").actual, 3200);
    assert.strictEqual(beforeRestart.body.finishedTotal, 1600);

    // 重启：同 tmpDir，新端口
    await stopServer(server.child);
    server = startServer(tmpDir, randomPort());
    await waitForHealth(server.base, 5000);

    const afterRestart = await req(server.base, "GET", "/api/state");
    assert.strictEqual(afterRestart.status, 200);
    assert.strictEqual(itemOf(afterRestart.body, "W").actual, 5300);
    assert.strictEqual(itemOf(afterRestart.body, "N").actual, 3200);
    assert.strictEqual(afterRestart.body.finishedTotal, 1600);

    const b01After = afterRestart.body.batches.find((b) => b.code === "B01");
    const b03After = afterRestart.body.batches.find((b) => b.code === "B03");
    assert.ok(b01After, "重启后应保留 B01");
    assert.strictEqual(b01After.status, "已取消");
    assert.ok(b03After, "重启后应保留 B03");
    assert.strictEqual(b03After.status, "已完成");

    const missingStart = await req(
      server.base,
      "POST",
      "/api/batches/NOPE/start"
    );
    assert.ok(
      missingStart.status === 404 || missingStart.status === 409,
      "不存在批号 start 应 404 或 409"
    );
  } finally {
    await stopServer(server.child);
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

after(() => {
  // 兜底：确保没有遗留子进程（各测试已在 finally 中清理）
});

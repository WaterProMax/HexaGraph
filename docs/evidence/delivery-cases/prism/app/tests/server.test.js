'use strict';

const { test } = require('node:test');
const assert = require('assert');
const { spawn } = require('node:child_process');
const path = require('path');
const fs = require('fs').promises;
const os = require('os');

test('真实回归测试：服务启动、健康检查、第一关结算、拒绝单步', async () => {
  // 随机高位端口
  const PORT = 10000 + Math.floor(Math.random() * 50000);
  const tmpDir = path.join(os.tmpdir(), `hexagraph-test-${Date.now()}-${Math.random().toString(36).slice(2)}`);
  await fs.mkdir(tmpDir, { recursive: true });

  const serverProcess = spawn('node', ['server.js'], {
    env: {
      ...process.env,
      PORT: String(PORT),
      HOST: '127.0.0.1',
      HEXAGRAPH_DATA_DIR: tmpDir
    },
    stdio: 'pipe'
  });

  // 等待服务就绪
  await new Promise((resolve, reject) => {
    const timeout = setTimeout(() => reject(new Error('服务启动超时')), 10000);
    serverProcess.stdout.on('data', (data) => {
      if (data.toString().includes('服务器运行在')) {
        clearTimeout(timeout);
        resolve();
      }
    });
    serverProcess.stderr.on('data', (data) => {
      // 忽略 stderr
    });
    serverProcess.on('error', (err) => {
      clearTimeout(timeout);
      reject(err);
    });
  });

  const baseUrl = `http://127.0.0.1:${PORT}`;

  try {
    // 1. GET /health 断言 200
    const healthRes = await fetch(`${baseUrl}/health`);
    assert.strictEqual(healthRes.status, 200, 'GET /health 应返回 200');
    const healthBody = await healthRes.json();
    assert.strictEqual(healthBody.status, 'OK');

    // 2. POST /api/complete 提交第一关两步 history（先 (3,2) 后 (1,2)）
    const completeRes = await fetch(`${baseUrl}/api/complete`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        levelId: 1,
        history: [{ row: 3, col: 2 }, { row: 1, col: 2 }]
      })
    });
    assert.strictEqual(completeRes.status, 200, '两步通关应返回 200');
    const completeBody = await completeRes.json();
    assert.strictEqual(completeBody.solved, true, 'solved 应为 true');
    assert.strictEqual(completeBody.stars, 3, 'stars 应为 3');

    // 3. POST 只含第一步的 history 断言 4xx 拒绝
    const failRes = await fetch(`${baseUrl}/api/complete`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        levelId: 1,
        history: [{ row: 3, col: 2 }]
      })
    });
    assert.ok(failRes.status >= 400 && failRes.status < 500, `单步应返回 4xx，实际 ${failRes.status}`);
  } finally {
    // 清理
    serverProcess.kill('SIGTERM');
    // 等待进程退出
    await new Promise((resolve) => {
      serverProcess.on('close', resolve);
      setTimeout(resolve, 2000);
    });
    // 清理临时目录
    await fs.rm(tmpDir, { recursive: true, force: true }).catch(() => {});
  }
});
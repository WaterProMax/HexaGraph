'use strict';

/**
 * T-01 验收测试：真实启动 server.js 子进程 + 真实 HTTP 请求。
 *
 * 覆盖：
 *  1. GET /health 返回 HTTP 200，JSON 含 status/ok
 *  2. 默认配置（无 HOST/PORT 环境变量）可正常启动并监听 127.0.0.1:3000
 *  3. 端口被占用时向 stderr 输出明确错误并以非零退出码退出
 */

const test = require('node:test');
const assert = require('node:assert');
const http = require('node:http');
const net = require('node:net');
const path = require('node:path');
const { spawn } = require('node:child_process');

const SERVER_PATH = path.join(__dirname, '..', 'server.js');

/**
 * 发起一次 HTTP GET 请求。
 * @param {number} port
 * @param {string} requestPath
 * @returns {Promise<{statusCode: number, headers: object, body: string}>}
 */
function httpGet(port, requestPath) {
  return new Promise((resolve, reject) => {
    const req = http.get(
      { host: '127.0.0.1', port, path: requestPath, timeout: 5000 },
      (res) => {
        const chunks = [];
        res.on('data', (chunk) => chunks.push(chunk));
        res.on('end', () => {
          resolve({
            statusCode: res.statusCode,
            headers: res.headers,
            body: Buffer.concat(chunks).toString('utf8'),
          });
        });
      },
    );
    req.on('timeout', () => {
      req.destroy(new Error('HTTP 请求超时'));
    });
    req.on('error', reject);
  });
}

/**
 * 轮询等待端口可连接。
 * @param {number} port
 * @param {number} [timeoutMs]
 * @returns {Promise<void>}
 */
function waitForPort(port, timeoutMs = 10000) {
  const deadline = Date.now() + timeoutMs;
  return new Promise((resolve, reject) => {
    const attempt = () => {
      const socket = net.connect({ host: '127.0.0.1', port });
      socket.once('connect', () => {
        socket.destroy();
        resolve();
      });
      socket.once('error', () => {
        socket.destroy();
        if (Date.now() > deadline) {
          reject(new Error(`等待端口 ${port} 就绪超时`));
          return;
        }
        setTimeout(attempt, 50);
      });
    };
    attempt();
  });
}

/**
 * 启动 server.js 子进程并收集输出。
 * @param {object} [env]
 * @returns {{child: import('child_process').ChildProcess, stdout: () => string, stderr: () => string, exited: Promise<{code: number|null, signal: string|null}>}}
 */
function spawnServer(env) {
  const child = spawn(process.execPath, [SERVER_PATH], {
    cwd: path.join(__dirname, '..'),
    env: { ...process.env, ...(env || {}) },
    stdio: ['ignore', 'pipe', 'pipe'],
  });

  let stdout = '';
  let stderr = '';
  child.stdout.on('data', (chunk) => {
    stdout += chunk.toString('utf8');
  });
  child.stderr.on('data', (chunk) => {
    stderr += chunk.toString('utf8');
  });

  const exited = new Promise((resolve) => {
    child.once('exit', (code, signal) => resolve({ code, signal }));
  });

  return {
    child,
    stdout: () => stdout,
    stderr: () => stderr,
    exited,
  };
}

/**
 * 结束子进程并等待退出。
 * @param {import('child_process').ChildProcess} child
 * @param {Promise<{code: number|null, signal: string|null}>} exited
 */
async function stopServer(child, exited) {
  if (child.exitCode !== null || child.signalCode !== null) {
    await exited;
    return;
  }
  child.kill('SIGKILL');
  await exited;
}

test('GET /health 返回 HTTP 200 且 JSON 含 status/ok', async () => {
  const server = spawnServer({ HOST: '127.0.0.1', PORT: '0' });
  try {
    // PORT=0 时由系统分配端口，从 stdout 中解析实际端口
    const deadline = Date.now() + 10000;
    let port = null;
    while (Date.now() < deadline) {
      const match = /http:\/\/[^:]+:(\d+)\//.exec(server.stdout());
      if (match) {
        port = Number(match[1]);
        break;
      }
      if (server.child.exitCode !== null) {
        break;
      }
      await new Promise((resolve) => setTimeout(resolve, 50));
    }
    assert.ok(port, `未能从启动输出中解析端口，stdout=${server.stdout()} stderr=${server.stderr()}`);

    const res = await httpGet(port, '/health');
    assert.strictEqual(res.statusCode, 200);
    assert.match(String(res.headers['content-type'] || ''), /application\/json/);
    const payload = JSON.parse(res.body);
    assert.strictEqual(payload.status, 'ok');
  } finally {
    await stopServer(server.child, server.exited);
  }
});

test('默认配置（无 HOST/PORT）监听 127.0.0.1:3000 并可访问 /health', async () => {
  const env = { ...process.env };
  delete env.HOST;
  delete env.PORT;

  const server = spawnServer(env);
  try {
    await waitForPort(3000);
    const res = await httpGet(3000, '/health');
    assert.strictEqual(res.statusCode, 200);
    const payload = JSON.parse(res.body);
    assert.strictEqual(payload.status, 'ok');
    assert.match(server.stdout(), /3000/);
  } finally {
    await stopServer(server.child, server.exited);
  }
});

test('端口被占用时向 stderr 输出明确错误并以非零退出码退出', async () => {
  const blocker = net.createServer();
  await new Promise((resolve, reject) => {
    blocker.once('error', reject);
    blocker.listen(0, '127.0.0.1', resolve);
  });
  const { port } = blocker.address();

  try {
    const server = spawnServer({ HOST: '127.0.0.1', PORT: String(port) });
    const result = await server.exited;
    assert.notStrictEqual(result.code, 0, '端口占用时应以非零退出码退出');
    assert.strictEqual(result.code, 1);
    const stderr = server.stderr();
    assert.ok(stderr.trim().length > 0, '端口占用时应向 stderr 输出错误信息');
    assert.match(stderr, /占用|EADDRINUSE|启动失败/);
    assert.ok(stderr.includes(String(port)), `错误信息应包含端口号 ${port}，实际：${stderr}`);
  } finally {
    await new Promise((resolve) => blocker.close(resolve));
  }
});

'use strict';

/**
 * T-06 验收测试：预览数据隔离（F7 / C9）真实行为验证。
 *
 * 全部断言都通过真实子进程 + 真实 HTTP 请求 + 真实文件读写完成，
 * 不依赖模块加载或纯函数返回值。
 *
 * 覆盖：
 *  1. 预览使用独立数据目录与独立监听端口（与验收默认 data/ 与 3000 不同）
 *  2. 预览写入不修改验收数据文件（验收数据在预览写入前后完全一致）
 *  3. 预览重启后保留预览自己的记录（持久化在预览目录）
 *  4. 预览与验收服务同时运行、互不连接（各自数据独立可见）
 *  5. 预览拒绝使用验收数据目录 / 验收端口（隔离约束不可被绕过）
 */

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const http = require('node:http');
const net = require('node:net');
const { spawn } = require('node:child_process');

const ROOT = path.join(__dirname, '..');
const PREVIEW_PATH = path.join(ROOT, 'src', 'preview.js');
const SERVER_PATH = path.join(ROOT, 'server.js');
const ACCEPTANCE_DATA_DIR = path.join(ROOT, 'data');
const ACCEPTANCE_PORT = 3000;

/**
 * 发起一次 HTTP 请求。
 * @param {number} port
 * @param {string} method
 * @param {string} requestPath
 * @param {object} [body]
 * @returns {Promise<{statusCode: number, headers: object, body: string}>}
 */
function httpRequest(port, method, requestPath, body) {
  return new Promise((resolve, reject) => {
    const payload = body === undefined ? null : Buffer.from(JSON.stringify(body), 'utf8');
    const req = http.request(
      {
        host: '127.0.0.1',
        port,
        path: requestPath,
        method,
        timeout: 5000,
        headers: payload
          ? { 'Content-Type': 'application/json', 'Content-Length': payload.length }
          : {},
      },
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
    req.on('timeout', () => req.destroy(new Error('HTTP 请求超时')));
    req.on('error', reject);
    if (payload) {
      req.write(payload);
    }
    req.end();
  });
}

/**
 * 等待端口可连接。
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
 * 获取一个当前空闲的端口号。
 * @returns {Promise<number>}
 */
function freePort() {
  return new Promise((resolve, reject) => {
    const probe = net.createServer();
    probe.once('error', reject);
    probe.listen(0, '127.0.0.1', () => {
      const { port } = probe.address();
      probe.close(() => resolve(port));
    });
  });
}

/**
 * 启动一个 node 子进程并收集输出。
 * @param {string} scriptPath
 * @param {object} env
 * @returns {{child: import('child_process').ChildProcess, stdout: () => string, stderr: () => string, exited: Promise<{code: number|null, signal: string|null}>}}
 */
function spawnNode(scriptPath, env) {
  const child = spawn(process.execPath, [scriptPath], {
    cwd: ROOT,
    env: { ...process.env, ...env },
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

  return { child, stdout: () => stdout, stderr: () => stderr, exited };
}

/**
 * 结束子进程并等待退出。
 * @param {{child: import('child_process').ChildProcess, exited: Promise<object>}} proc
 */
async function stopNode(proc) {
  if (proc.child.exitCode !== null || proc.child.signalCode !== null) {
    await proc.exited;
    return;
  }
  proc.child.kill('SIGKILL');
  await proc.exited;
}

/**
 * 创建临时目录（用于预览数据目录与验收数据目录）。
 * @param {string} prefix
 * @returns {string}
 */
function makeTempDir(prefix) {
  return fs.mkdtempSync(path.join(os.tmpdir(), prefix));
}

/**
 * 读取数据文件内容（不存在返回 null）。
 * @param {string} dataDir
 * @returns {string|null}
 */
function readDataFile(dataDir) {
  const filePath = path.join(dataDir, 'todos.json');
  try {
    return fs.readFileSync(filePath, 'utf8');
  } catch (err) {
    if (err && err.code === 'ENOENT') {
      return null;
    }
    throw err;
  }
}

/**
 * 启动预览子进程并等待其监听就绪。
 * @param {{dataDir: string, port: number}} config
 * @returns {Promise<object>} 子进程句柄
 */
async function startPreview(config) {
  const proc = spawnNode(PREVIEW_PATH, {
    PREVIEW_DATA_DIR: config.dataDir,
    PREVIEW_PORT: String(config.port),
  });
  await waitForPort(config.port);
  return proc;
}

test('预览使用独立数据目录与独立监听端口', async () => {
  const previewDir = makeTempDir('preview-iso-');
  const port = await freePort();
  const proc = await startPreview({ dataDir: previewDir, port });

  try {
    // 端口隔离：预览监听的是自己的端口，而不是验收默认端口 3000
    assert.notStrictEqual(port, ACCEPTANCE_PORT);
    const health = await httpRequest(port, 'GET', '/health');
    assert.strictEqual(health.statusCode, 200);
    assert.strictEqual(JSON.parse(health.body).status, 'ok');

    // 数据隔离：预览写入落在预览目录，而不是验收默认目录 data/
    const created = await httpRequest(port, 'POST', '/api/todos', { title: '预览专属记录' });
    assert.strictEqual(created.statusCode, 201);
    const todo = JSON.parse(created.body).todo;
    assert.strictEqual(todo.title, '预览专属记录');

    const previewFile = readDataFile(previewDir);
    assert.ok(previewFile, '预览写入应创建预览目录下的数据文件');
    assert.deepStrictEqual(
      JSON.parse(previewFile).map((item) => item.title),
      ['预览专属记录'],
    );

    // 预览目录与验收目录不是同一路径
    assert.notStrictEqual(path.resolve(previewDir), path.resolve(ACCEPTANCE_DATA_DIR));
    assert.ok(
      !path.resolve(previewDir).startsWith(path.resolve(ACCEPTANCE_DATA_DIR) + path.sep),
      '预览数据目录不应位于验收数据目录内',
    );
  } finally {
    await stopNode(proc);
    fs.rmSync(previewDir, { recursive: true, force: true });
  }
});

test('预览写入不改动验收数据，且重启后保留预览自己的记录', async () => {
  const previewDir = makeTempDir('preview-persist-');
  const acceptanceDir = makeTempDir('acceptance-');
  const acceptanceSeed = [
    { id: 'acceptance-1', title: '验收记录', done: false },
  ];
  fs.writeFileSync(
    path.join(acceptanceDir, 'todos.json'),
    `${JSON.stringify(acceptanceSeed, null, 2)}\n`,
    'utf8',
  );
  const acceptanceBefore = readDataFile(acceptanceDir);

  const port = await freePort();
  let proc = await startPreview({ dataDir: previewDir, port });

  try {
    // 预览写入两条记录
    const first = await httpRequest(port, 'POST', '/api/todos', { title: '预览记录 A' });
    assert.strictEqual(first.statusCode, 201);
    const second = await httpRequest(port, 'POST', '/api/todos', { title: '预览记录 B' });
    assert.strictEqual(second.statusCode, 201);

    // 验收数据文件在预览写入前后完全一致
    assert.strictEqual(
      readDataFile(acceptanceDir),
      acceptanceBefore,
      '预览写入不得修改验收数据文件',
    );

    // 预览列表只包含预览自己的记录，看不到验收记录
    const listed = await httpRequest(port, 'GET', '/api/todos');
    assert.strictEqual(listed.statusCode, 200);
    const titles = JSON.parse(listed.body).todos.map((item) => item.title).sort();
    assert.deepStrictEqual(titles, ['预览记录 A', '预览记录 B']);

    // 重启预览：关闭后重新启动，记录仍然保留
    await stopNode(proc);
    proc = await startPreview({ dataDir: previewDir, port });

    const afterRestart = await httpRequest(port, 'GET', '/api/todos');
    assert.strictEqual(afterRestart.statusCode, 200);
    const restartTitles = JSON.parse(afterRestart.body).todos.map((item) => item.title).sort();
    assert.deepStrictEqual(
      restartTitles,
      ['预览记录 A', '预览记录 B'],
      '预览重启后应保留预览自己的记录',
    );

    // 重启后验收数据依然未被改动
    assert.strictEqual(readDataFile(acceptanceDir), acceptanceBefore);
  } finally {
    await stopNode(proc);
    fs.rmSync(previewDir, { recursive: true, force: true });
    fs.rmSync(acceptanceDir, { recursive: true, force: true });
  }
});

test('预览与验收服务同时运行且数据互不连接', async () => {
  const previewDir = makeTempDir('preview-parallel-');
  const acceptanceDir = makeTempDir('acceptance-parallel-');
  const previewPort = await freePort();
  const acceptancePort = await freePort();

  const acceptance = spawnNode(SERVER_PATH, {
    DATA_DIR: acceptanceDir,
    PORT: String(acceptancePort),
    HOST: '127.0.0.1',
  });
  let preview = null;

  try {
    await waitForPort(acceptancePort);
    preview = await startPreview({ dataDir: previewDir, port: previewPort });

    // 两个服务监听不同端口
    assert.notStrictEqual(previewPort, acceptancePort);

    // 各自写入自己的记录
    const previewCreated = await httpRequest(previewPort, 'POST', '/api/todos', {
      title: '仅预览可见',
    });
    assert.strictEqual(previewCreated.statusCode, 201);
    const acceptanceCreated = await httpRequest(acceptancePort, 'POST', '/api/todos', {
      title: '仅验收可见',
    });
    assert.strictEqual(acceptanceCreated.statusCode, 201);

    // 预览看不到验收记录，验收也看不到预览记录
    const previewList = JSON.parse((await httpRequest(previewPort, 'GET', '/api/todos')).body);
    assert.deepStrictEqual(previewList.todos.map((item) => item.title), ['仅预览可见']);

    const acceptanceList = JSON.parse(
      (await httpRequest(acceptancePort, 'GET', '/api/todos')).body,
    );
    assert.deepStrictEqual(acceptanceList.todos.map((item) => item.title), ['仅验收可见']);

    // 数据文件分别落在各自目录
    assert.deepStrictEqual(
      JSON.parse(readDataFile(previewDir)).map((item) => item.title),
      ['仅预览可见'],
    );
    assert.deepStrictEqual(
      JSON.parse(readDataFile(acceptanceDir)).map((item) => item.title),
      ['仅验收可见'],
    );
  } finally {
    if (preview) {
      await stopNode(preview);
    }
    await stopNode(acceptance);
    fs.rmSync(previewDir, { recursive: true, force: true });
    fs.rmSync(acceptanceDir, { recursive: true, force: true });
  }
});

test('预览拒绝使用验收数据目录或验收端口', async () => {
  // 使用验收默认数据目录启动预览：必须失败退出，且不写入验收数据
  const acceptanceBefore = readDataFile(ACCEPTANCE_DATA_DIR);
  const port = await freePort();
  const badDir = spawnNode(PREVIEW_PATH, {
    PREVIEW_DATA_DIR: ACCEPTANCE_DATA_DIR,
    PREVIEW_PORT: String(port),
  });
  const dirResult = await badDir.exited;
  assert.notStrictEqual(dirResult.code, 0, '预览不得使用验收数据目录');
  assert.match(badDir.stderr(), /数据目录/);
  assert.strictEqual(
    readDataFile(ACCEPTANCE_DATA_DIR),
    acceptanceBefore,
    '预览启动失败时不得改动验收数据',
  );

  // 使用验收默认端口启动预览：必须失败退出
  const previewDir = makeTempDir('preview-badport-');
  try {
    const badPort = spawnNode(PREVIEW_PATH, {
      PREVIEW_DATA_DIR: previewDir,
      PREVIEW_PORT: String(ACCEPTANCE_PORT),
    });
    const portResult = await badPort.exited;
    assert.notStrictEqual(portResult.code, 0, '预览不得使用验收端口');
    assert.match(badPort.stderr(), /端口/);
  } finally {
    fs.rmSync(previewDir, { recursive: true, force: true });
  }
});

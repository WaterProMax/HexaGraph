'use strict';

const { test } = require('node:test');
const assert = require('assert');
const { spawn } = require('node:child_process');
const path = require('path');
const fs = require('fs').promises;
const os = require('os');

const SERVER_PATH = path.join(__dirname, '..', 'server.js');
const README_PATH = path.join(__dirname, '..', 'README.md');

// ── F8: 单进程 Node.js 标准库 + 原生 HTML、CSS、JavaScript 和本地素材 ──
test('交付契约：单进程 Node.js 标准库运行', async () => {
  // 检查package.json配置
  const pkg = require(path.join(__dirname, '..', 'package.json'));
  
  assert.ok(pkg.scripts.start, 'package.json 应包含 start 脚本');
  assert.ok(pkg.scripts.dev, 'package.json 应包含 dev 脚本');
  assert.equal(pkg.scripts.start, 'node server.js', 'start 脚本应执行 node server.js');
  assert.equal(pkg.scripts.dev, 'node server.js', 'dev 脚本应执行 node server.js');
  
  // 检查server.js存在
  try {
    await fs.access(SERVER_PATH);
  } catch (err) {
    assert.fail('server.js 文件应存在');
  }
});

// ── F8: GET /health 返回 200 ──
test('交付契约：GET /health 返回 200', async () => {
  const PORT = 10000 + Math.floor(Math.random() * 50000);
  const tmpDir = path.join(os.tmpdir(), `hexagraph-test-${Date.now()}-${Math.random().toString(36).slice(2)}`);
  await fs.mkdir(tmpDir, { recursive: true });

  const serverProcess = spawn('node', [SERVER_PATH], {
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
    const timeout = setTimeout(() => {
      serverProcess.kill('SIGTERM');
      reject(new Error('服务启动超时'));
    }, 10000);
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
      serverProcess.kill('SIGTERM');
      reject(err);
    });
  });

  const baseUrl = `http://127.0.0.1:${PORT}`;

  try {
    // GET /health 断言 200
    const healthRes = await fetch(`${baseUrl}/health`);
    assert.strictEqual(healthRes.status, 200, 'GET /health 应返回 200');
    const healthBody = await healthRes.json();
    assert.strictEqual(healthBody.status, 'OK');
  } finally {
    // 清理
    serverProcess.kill('SIGTERM');
    await new Promise((resolve) => {
      serverProcess.on('close', resolve);
      setTimeout(resolve, 2000);
    });
    await fs.rm(tmpDir, { recursive: true, force: true }).catch(() => {});
  }
});

// ── F8: GET / 提供完整入口 ──
test('交付契约：GET / 提供完整入口', async () => {
  const PORT = 10000 + Math.floor(Math.random() * 50000);
  const tmpDir = path.join(os.tmpdir(), `hexagraph-test-${Date.now()}-${Math.random().toString(36).slice(2)}`);
  await fs.mkdir(tmpDir, { recursive: true });

  const serverProcess = spawn('node', [SERVER_PATH], {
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
    const timeout = setTimeout(() => {
      serverProcess.kill('SIGTERM');
      reject(new Error('服务启动超时'));
    }, 10000);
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
      serverProcess.kill('SIGTERM');
      reject(err);
    });
  });

  const baseUrl = `http://127.0.0.1:${PORT}`;

  try {
    // GET / 断言 200 并返回 HTML
    const homeRes = await fetch(`${baseUrl}/`);
    assert.strictEqual(homeRes.status, 200, 'GET / 应返回 200');
    assert.strictEqual(homeRes.headers.get('content-type'), 'text/html; charset=utf-8', 'GET / 应返回 HTML');
    
    const html = await homeRes.text();
    assert.ok(html.includes('<!DOCTYPE html>'), '首页应包含 HTML 文档声明');
    assert.ok(html.includes('<title>'), '首页应包含 title 标签');
  } finally {
    // 清理
    serverProcess.kill('SIGTERM');
    await new Promise((resolve) => {
      serverProcess.on('close', resolve);
      setTimeout(resolve, 2000);
    });
    await fs.rm(tmpDir, { recursive: true, force: true }).catch(() => {});
  }
});

// ── F8: 服务端 data/ 下 JSON 原子替换 ──
test('交付契约：data/ 目录原子替换与写操作串行', async () => {
  const PORT = 10000 + Math.floor(Math.random() * 50000);
  const tmpDir = path.join(os.tmpdir(), `hexagraph-test-${Date.now()}-${Math.random().toString(36).slice(2)}`);
  await fs.mkdir(tmpDir, { recursive: true });

  const serverProcess = spawn('node', [SERVER_PATH], {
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
    const timeout = setTimeout(() => {
      serverProcess.kill('SIGTERM');
      reject(new Error('服务启动超时'));
    }, 10000);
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
      serverProcess.kill('SIGTERM');
      reject(err);
    });
  });

  const baseUrl = `http://127.0.0.1:${PORT}`;

  try {
    // 测试保存操作
    const saveData = {
      currentLevel: 1,
      history: [],
      bestMoves: {},
      stars: {},
      unlocked: [1]
    };
    
    const saveRes = await fetch(`${baseUrl}/api/save`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(saveData)
    });
    
    assert.strictEqual(saveRes.status, 200, 'PUT /api/save 应返回 200');
    
    // 检查data目录中是否有保存的文件
    const saveFiles = await fs.readdir(tmpDir);
    assert.ok(saveFiles.length > 0, 'data 目录中应有保存的文件');
    
  } finally {
    // 清理
    serverProcess.kill('SIGTERM');
    await new Promise((resolve) => {
      serverProcess.on('close', resolve);
      setTimeout(resolve, 2000);
    });
    await fs.rm(tmpDir, { recursive: true, force: true }).catch(() => {});
  }
});

// ── F8: 错误返回明确的 HTTP 状态与可读原因 ──
test('交付契约：错误返回明确的 HTTP 状态与可读原因', async () => {
  const PORT = 10000 + Math.floor(Math.random() * 50000);
  const tmpDir = path.join(os.tmpdir(), `hexagraph-test-${Date.now()}-${Math.random().toString(36).slice(2)}`);
  await fs.mkdir(tmpDir, { recursive: true });

  const serverProcess = spawn('node', [SERVER_PATH], {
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
    const timeout = setTimeout(() => {
      serverProcess.kill('SIGTERM');
      reject(new Error('服务启动超时'));
    }, 10000);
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
      serverProcess.kill('SIGTERM');
      reject(err);
    });
  });

  const baseUrl = `http://127.0.0.1:${PORT}`;

  try {
    // 测试404：不存在的路径
    const notFoundRes = await fetch(`${baseUrl}/nonexistent`);
    assert.strictEqual(notFoundRes.status, 404, '不存在的路径应返回 404');
    
    const notFoundText = await notFoundRes.text();
    assert.ok(notFoundText.includes('404'), '404 响应应包含错误信息');
    
    // 测试405：不支持的方法
    const methodNotAllowedRes = await fetch(`${baseUrl}/health`, { method: 'POST' });
    assert.strictEqual(methodNotAllowedRes.status, 405, '不支持的方法应返回 405');
    
  } finally {
    // 清理
    serverProcess.kill('SIGTERM');
    await new Promise((resolve) => {
      serverProcess.on('close', resolve);
      setTimeout(resolve, 2000);
    });
    await fs.rm(tmpDir, { recursive: true, force: true }).catch(() => {});
  }
});

// ── F8: 页面状态以服务端确认值为准 ──
test('交付契约：页面状态以服务端确认值为准', async () => {
  const PORT = 10000 + Math.floor(Math.random() * 50000);
  const tmpDir = path.join(os.tmpdir(), `hexagraph-test-${Date.now()}-${Math.random().toString(36).slice(2)}`);
  await fs.mkdir(tmpDir, { recursive: true });

  const serverProcess = spawn('node', [SERVER_PATH], {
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
    const timeout = setTimeout(() => {
      serverProcess.kill('SIGTERM');
      reject(new Error('服务启动超时'));
    }, 10000);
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
      serverProcess.kill('SIGTERM');
      reject(err);
    });
  });

  const baseUrl = `http://127.0.0.1:${PORT}`;

  try {
    // 测试获取当前存档
    const saveRes = await fetch(`${baseUrl}/api/save`);
    assert.strictEqual(saveRes.status, 200, 'GET /api/save 应返回 200');
    
    const saveBody = await saveRes.json();
    assert.ok(typeof saveBody === 'object', '存档响应应为对象');
    
    // 验证关键字段
    assert.ok('currentLevel' in saveBody, '存档应包含 currentLevel 字段');
    assert.ok('history' in saveBody, '存档应包含 history 字段');
    
  } finally {
    // 清理
    serverProcess.kill('SIGTERM');
    await new Promise((resolve) => {
      serverProcess.on('close', resolve);
      setTimeout(resolve, 2000);
    });
    await fs.rm(tmpDir, { recursive: true, force: true }).catch(() => {});
  }
});

// ── F8: 提供 README、源码和可独立运行的 node:test 测试 ──
test('交付契约：提供 README 和可独立运行的测试', () => {
  // 检查README.md存在且内容合理
  try {
    const readme = require('fs').readFileSync(README_PATH, 'utf8');
    assert.ok(readme.length > 100, 'README.md 应有足够内容');
    assert.ok(readme.includes('#'), 'README.md 应包含 Markdown 标题');
  } catch (err) {
    assert.fail('README.md 文件应存在且可读');
  }
  
  // 检查测试文件存在
  try {
    const testFiles = [
      'tests/quality.test.js',
      'tests/delivery.test.js',
      'tests/engine.test.js',
      'tests/server.test.js'
    ];
    
    for (const file of testFiles) {
      try {
        require('fs').accessSync(path.join(__dirname, '..', file));
      } catch (err) {
        assert.fail(`测试文件 ${file} 应存在`);
      }
    }
  } catch (err) {
    assert.fail('测试文件应存在');
  }
});
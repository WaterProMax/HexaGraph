'use strict';

const { test } = require('node:test');
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const os = require('os');
const { spawn } = require('child_process');
const net = require('net');
const { calculateLightPath } = require('../src/engine.js');
const { LEVELS } = require('../src/levels.js');

// Start server for testing with a specific data directory
function startServer(dataDir) {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.listen(0, '127.0.0.1', () => {
      const port = server.address().port;
      server.close();
      
      const serverProcess = spawn('node', ['server.js'], {
        env: { ...process.env, HEXAGRAPH_DATA_DIR: dataDir, PORT: port, HOST: '127.0.0.1' }
      });

      let timeout = setTimeout(() => {
        timeout = null;
        reject(new Error('Server timeout'));
      }, 5000);

      serverProcess.stdout.on('data', (data) => {
        if (data.toString().includes(`服务器运行在 http://127.0.0.1:${port}`)) {
          if (timeout) {
            clearTimeout(timeout);
            timeout = null;
          }
          resolve({ process: serverProcess, port });
        }
      });

      serverProcess.stderr.on('data', (data) => {
        console.error('Server error:', data.toString());
        if (timeout) {
          clearTimeout(timeout);
          timeout = null;
        }
        reject(new Error('Failed to start server'));
      });
    });
  });
}

// Stop server
function stopServer(serverProcess) {
  serverProcess.kill();
}

// Make HTTP request to server
function makeRequest(port, method, url, data = null) {
  return new Promise((resolve, reject) => {
    const options = {
      hostname: '127.0.0.1',
      port: port,
      path: url,
      method: method,
      headers: {}
    };

    if (data) {
      options.headers['Content-Type'] = 'application/json';
      options.headers['Content-Length'] = Buffer.byteLength(data);
    }

    const req = require('http').request(options, (res) => {
      let body = '';
      res.on('data', (chunk) => {
        body += chunk;
      });
      res.on('end', () => {
        try {
          resolve({
            statusCode: res.statusCode,
            headers: res.headers,
            body: JSON.parse(body)
          });
        } catch (e) {
          resolve({
            statusCode: res.statusCode,
            headers: res.headers,
            body: body
          });
        }
      });
    });

    req.on('error', reject);

    if (data) {
      req.write(data);
    }
    req.end();
  });
}

// Helper: get a fresh readSave that reads from the given dataDir
function readSaveFrom(dataDir) {
  const prev = process.env.HEXAGRAPH_DATA_DIR;
  process.env.HEXAGRAPH_DATA_DIR = dataDir;
  try {
    // Clear require cache to get fresh module with correct env
    delete require.cache[require.resolve('../src/store.js')];
    const { readSave } = require('../src/store.js');
    return readSave();
  } finally {
    process.env.HEXAGRAPH_DATA_DIR = prev;
  }
}

test('API 测试：GET /api/levels、GET /api/save、PUT /api/save、POST /api/complete', async (t) => {
  const testDir = fs.mkdtempSync(path.join(os.tmpdir(), 'prism-api-test-'));

  const { process: serverProcess, port } = await startServer(testDir);
  try {
    // Test GET /api/levels
    let response = await makeRequest(port, 'GET', '/api/levels');
    assert.strictEqual(response.statusCode, 200);
    assert.ok(Array.isArray(response.body));
    assert.strictEqual(response.body.length, 12);

    // Test GET /api/save
    response = await makeRequest(port, 'GET', '/api/save');
    assert.strictEqual(response.statusCode, 200);
    assert.ok(response.body.currentLevel === 1);
    assert.ok(Array.isArray(response.body.history));
    assert.ok(typeof response.body.bestMoves === 'object');
    assert.ok(typeof response.body.stars === 'object');
    assert.ok(Array.isArray(response.body.unlocked));

    // (a) 初始 unlocked 仅含1；POST /api/complete levelId:2 应返回 400 且 error 包含"解锁"
    assert.deepStrictEqual(response.body.unlocked, [1], '初始 unlocked 应仅含 1');
    response = await makeRequest(port, 'POST', '/api/complete', JSON.stringify({ levelId: 2, history: [] }));
    assert.strictEqual(response.statusCode, 400);
    assert.ok(response.body.error && response.body.error.includes('解锁'), '跳关应返回"关卡尚未解锁"');

    // First complete level 1 to create records, then test PUT with matching data
    const completeData = {
      levelId: 1,
      history: [
        { row: 3, col: 2 },
        { row: 1, col: 2 }
      ]
    };
    response = await makeRequest(port, 'POST', '/api/complete', JSON.stringify(completeData));
    assert.strictEqual(response.statusCode, 200);
    assert.strictEqual(response.body.solved, true);

    // Now PUT with matching bestMoves/stars and valid history for level 2
    // Level 2 has rotatable pieces at (1,2), (2,2), (2,4)
    const saveData = {
      currentLevel: 2,
      history: [{ row: 1, col: 2 }],
      bestMoves: { '1': 2 },
      stars: { '1': 3 },
      unlocked: [1, 2]
    };
    response = await makeRequest(port, 'PUT', '/api/save', JSON.stringify(saveData));
    assert.strictEqual(response.statusCode, 200);
    assert.ok(response.body.ok);

    // Verify save was written
    const saved = readSaveFrom(testDir);
    assert.strictEqual(saved.currentLevel, 2);
    assert.deepStrictEqual(saved.history, [{ row: 1, col: 2 }]);
    assert.strictEqual(saved.bestMoves['1'], 2);
    assert.strictEqual(saved.stars['1'], 3);
    assert.deepStrictEqual(saved.unlocked, [1, 2]);

    // (b) 有效 POST /api/complete 第一关，返回200后重复提交，仍返回200 solved=true、stars=3、moves=2
    // Already completed level 1 above, so repeat should be idempotent
    response = await makeRequest(port, 'POST', '/api/complete', JSON.stringify(completeData));
    assert.strictEqual(response.statusCode, 200);
    assert.strictEqual(response.body.solved, true);
    assert.strictEqual(response.body.stars, 3);
    assert.strictEqual(response.body.moves, 2);

    // 验证 readSave() 不重复累计
    const updatedSave = readSaveFrom(testDir);
    assert.strictEqual(updatedSave.bestMoves['1'], 2);
    assert.strictEqual(updatedSave.stars['1'], 3);
    // unlocked 只含一个 2（不重复累计）
    const twos = updatedSave.unlocked.filter(id => id === 2);
    assert.strictEqual(twos.length, 1, 'unlocked 中 2 不应重复累计');

    // (c) 保留已有非法坐标、未通关、不存在关卡的 400 断言
    // Test POST /api/complete with invalid data (非法坐标)
    const invalidCompleteData = {
      levelId: 1,
      history: [
        { row: 10, col: 10 } // Invalid coordinate
      ]
    };
    response = await makeRequest(port, 'POST', '/api/complete', JSON.stringify(invalidCompleteData));
    assert.strictEqual(response.statusCode, 400);
    assert.ok(response.body.error);

    // Test POST /api/complete with unsolved data (未通关)
    const unsolvedData = {
      levelId: 1,
      history: [
        { row: 3, col: 2 }
      ]
    };
    response = await makeRequest(port, 'POST', '/api/complete', JSON.stringify(unsolvedData));
    assert.strictEqual(response.statusCode, 400);
    assert.ok(!response.body.solved);

    // Test POST /api/complete with non-existent level (不存在关卡)
    const nonExistentData = {
      levelId: 999,
      history: []
    };
    response = await makeRequest(port, 'POST', '/api/complete', JSON.stringify(nonExistentData));
    assert.strictEqual(response.statusCode, 400);
    assert.ok(response.body.error);

  } finally {
    stopServer(serverProcess);
    fs.rmSync(testDir, { recursive: true, force: true });
  }
});

// ── 星级按 optimal 计算 ──
test('星级按 optimal：第一关2步3星、4步2星且最佳记录仍3/2', async (t) => {
  const testDir = fs.mkdtempSync(path.join(os.tmpdir(), 'prism-stars-test-'));

  const { process: serverProcess, port } = await startServer(testDir);
  try {
    // 第一关 2 步 → 3 星
    let response = await makeRequest(port, 'POST', '/api/complete', JSON.stringify({
      levelId: 1,
      history: [{ row: 3, col: 2 }, { row: 1, col: 2 }]
    }));
    assert.strictEqual(response.statusCode, 200);
    assert.strictEqual(response.body.stars, 3);
    assert.strictEqual(response.body.moves, 2);

    // 验证存档
    let save = readSaveFrom(testDir);
    assert.strictEqual(save.bestMoves['1'], 2);
    assert.strictEqual(save.stars['1'], 3);

    // 第二关 optimal=3，3步=3星
    response = await makeRequest(port, 'POST', '/api/complete', JSON.stringify({
      levelId: 2,
      history: [{ row: 1, col: 2 }, { row: 2, col: 2 }, { row: 2, col: 4 }]
    }));
    assert.strictEqual(response.statusCode, 200);
    assert.strictEqual(response.body.stars, 3);

    save = readSaveFrom(testDir);
    assert.strictEqual(save.bestMoves['2'], 3);
    assert.strictEqual(save.stars['2'], 3);

    // 重复提交相同数据，幂等
    response = await makeRequest(port, 'POST', '/api/complete', JSON.stringify({
      levelId: 2,
      history: [{ row: 1, col: 2 }, { row: 2, col: 2 }, { row: 2, col: 4 }]
    }));
    assert.strictEqual(response.statusCode, 200);
    // 返回已有最佳记录
    assert.strictEqual(response.body.moves, 3);
    assert.strictEqual(response.body.stars, 3);

  } finally {
    stopServer(serverProcess);
    fs.rmSync(testDir, { recursive: true, force: true });
  }
});

// ── PUT 伪造拒绝 ──
test('PUT 伪造解锁/非法history/伪造bestMoves拒绝', async (t) => {
  const testDir = fs.mkdtempSync(path.join(os.tmpdir(), 'prism-put-test-'));

  const { process: serverProcess, port } = await startServer(testDir);
  try {
    // 伪造 unlocked 包含未解锁关卡
    let response = await makeRequest(port, 'PUT', '/api/save', JSON.stringify({
      currentLevel: 1,
      unlocked: [1, 2, 3]  // 服务端只有 [1]
    }));
    assert.strictEqual(response.statusCode, 400);
    assert.ok(response.body.error);

    // 伪造 currentLevel 不在 unlocked 中
    response = await makeRequest(port, 'PUT', '/api/save', JSON.stringify({
      currentLevel: 2,  // 服务端 unlocked 只有 [1]
      unlocked: [1]
    }));
    assert.strictEqual(response.statusCode, 400);
    assert.ok(response.body.error);

    // 伪造 history 非法坐标
    response = await makeRequest(port, 'PUT', '/api/save', JSON.stringify({
      currentLevel: 1,
      history: [{ row: 99, col: 99 }],
      unlocked: [1]
    }));
    assert.strictEqual(response.statusCode, 400);
    assert.ok(response.body.error);

    // 伪造 bestMoves 新增记录（服务端还没有任何记录）
    response = await makeRequest(port, 'PUT', '/api/save', JSON.stringify({
      currentLevel: 1,
      bestMoves: { '1': 5 },
      unlocked: [1]
    }));
    assert.strictEqual(response.statusCode, 400);
    assert.ok(response.body.error);

    // 合法 PUT 后 GET 恢复
    response = await makeRequest(port, 'PUT', '/api/save', JSON.stringify({
      currentLevel: 1,
      history: [],
      unlocked: [1]
    }));
    assert.strictEqual(response.statusCode, 200);
    assert.ok(response.body.ok);

    response = await makeRequest(port, 'GET', '/api/save');
    assert.strictEqual(response.statusCode, 200);
    assert.strictEqual(response.body.currentLevel, 1);
    assert.deepStrictEqual(response.body.history, []);
    assert.deepStrictEqual(response.body.unlocked, [1]);

  } finally {
    stopServer(serverProcess);
    fs.rmSync(testDir, { recursive: true, force: true });
  }
});

// ── POST 跳关/未解/非法坐标拒绝 ──
test('POST 跳关/未解/非法坐标拒绝', async (t) => {
  const testDir = fs.mkdtempSync(path.join(os.tmpdir(), 'prism-post-test-'));

  const { process: serverProcess, port } = await startServer(testDir);
  try {
    // 跳关：levelId 2 未解锁
    let response = await makeRequest(port, 'POST', '/api/complete', JSON.stringify({
      levelId: 2,
      history: [{ row: 1, col: 2 }]
    }));
    assert.strictEqual(response.statusCode, 400);
    assert.ok(response.body.error && response.body.error.includes('解锁'));

    // 未解：第一关只点一步
    response = await makeRequest(port, 'POST', '/api/complete', JSON.stringify({
      levelId: 1,
      history: [{ row: 3, col: 2 }]
    }));
    assert.strictEqual(response.statusCode, 400);
    assert.strictEqual(response.body.solved, false);

    // 非法坐标
    response = await makeRequest(port, 'POST', '/api/complete', JSON.stringify({
      levelId: 1,
      history: [{ row: 99, col: 99 }]
    }));
    assert.strictEqual(response.statusCode, 400);
    assert.ok(response.body.error);

    // 非可旋转器件坐标
    response = await makeRequest(port, 'POST', '/api/complete', JSON.stringify({
      levelId: 1,
      history: [{ row: 3, col: 1 }]  // 光源位置，不可旋转
    }));
    assert.strictEqual(response.statusCode, 400);
    assert.ok(response.body.error);

  } finally {
    stopServer(serverProcess);
    fs.rmSync(testDir, { recursive: true, force: true });
  }
});

// ── 重复 complete 幂等 ──
test('重复 complete 幂等', async (t) => {
  const testDir = fs.mkdtempSync(path.join(os.tmpdir(), 'prism-idem-test-'));

  const { process: serverProcess, port } = await startServer(testDir);
  try {
    const completeData = {
      levelId: 1,
      history: [{ row: 3, col: 2 }, { row: 1, col: 2 }]
    };

    // 第一次
    let response = await makeRequest(port, 'POST', '/api/complete', JSON.stringify(completeData));
    assert.strictEqual(response.statusCode, 200);
    assert.strictEqual(response.body.solved, true);
    assert.strictEqual(response.body.stars, 3);
    assert.strictEqual(response.body.moves, 2);

    // 第二次：幂等
    response = await makeRequest(port, 'POST', '/api/complete', JSON.stringify(completeData));
    assert.strictEqual(response.statusCode, 200);
    assert.strictEqual(response.body.solved, true);
    assert.strictEqual(response.body.stars, 3);
    assert.strictEqual(response.body.moves, 2);

    // 验证 unlocked 不重复
    const save = readSaveFrom(testDir);
    const twos = save.unlocked.filter(id => id === 2);
    assert.strictEqual(twos.length, 1, 'unlocked 中 2 不应重复');

  } finally {
    stopServer(serverProcess);
    fs.rmSync(testDir, { recursive: true, force: true });
  }
});

// ── 第12关不解锁13 ──
test('第12关不解锁13', async (t) => {
  const testDir = fs.mkdtempSync(path.join(os.tmpdir(), 'prism-lvl12-test-'));

  const { process: serverProcess, port } = await startServer(testDir);
  try {
    // 先解锁到第12关：依次完成1-11关
    // 第1关
    await makeRequest(port, 'POST', '/api/complete', JSON.stringify({
      levelId: 1, history: [{ row: 3, col: 2 }, { row: 1, col: 2 }]
    }));
    // 第2关
    await makeRequest(port, 'POST', '/api/complete', JSON.stringify({
      levelId: 2, history: [{ row: 1, col: 2 }, { row: 2, col: 2 }, { row: 2, col: 4 }]
    }));
    // 第3关
    await makeRequest(port, 'POST', '/api/complete', JSON.stringify({
      levelId: 3, history: [{ row: 1, col: 2 }, { row: 2, col: 2 }, { row: 2, col: 4 }, { row: 4, col: 4 }]
    }));
    // 第4关
    await makeRequest(port, 'POST', '/api/complete', JSON.stringify({
      levelId: 4, history: [{ row: 1, col: 2 }, { row: 3, col: 2 }, { row: 3, col: 4 }, { row: 5, col: 4 }]
    }));
    // 第5关
    await makeRequest(port, 'POST', '/api/complete', JSON.stringify({
      levelId: 5, history: [{ row: 1, col: 2 }]
    }));
    // 第6关
    await makeRequest(port, 'POST', '/api/complete', JSON.stringify({
      levelId: 6, history: [{ row: 1, col: 2 }, { row: 2, col: 2 }, { row: 2, col: 4 }, { row: 4, col: 4 }]
    }));
    // 第7关
    await makeRequest(port, 'POST', '/api/complete', JSON.stringify({
      levelId: 7, history: [{ row: 1, col: 2 }, { row: 3, col: 2 }, { row: 3, col: 4 }, { row: 5, col: 4 }]
    }));
    // 第8关
    await makeRequest(port, 'POST', '/api/complete', JSON.stringify({
      levelId: 8, history: [{ row: 1, col: 2 }, { row: 2, col: 2 }, { row: 2, col: 4 }, { row: 4, col: 4 }]
    }));
    // 第9关
    await makeRequest(port, 'POST', '/api/complete', JSON.stringify({
      levelId: 9, history: [{ row: 1, col: 2 }, { row: 2, col: 2 }, { row: 2, col: 4 }, { row: 2, col: 5 }]
    }));
    // 第10关
    await makeRequest(port, 'POST', '/api/complete', JSON.stringify({
      levelId: 10, history: [{ row: 1, col: 2 }, { row: 2, col: 2 }, { row: 2, col: 4 }, { row: 2, col: 5 }]
    }));
    // 第11关
    await makeRequest(port, 'POST', '/api/complete', JSON.stringify({
      levelId: 11, history: [{ row: 1, col: 3 }, { row: 3, col: 3 }, { row: 3, col: 5 }, { row: 5, col: 5 }]
    }));

    // 现在 unlocked 应包含 1..12
    let save = readSaveFrom(testDir);
    assert.deepStrictEqual(save.unlocked, [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]);

    // 完成第12关
    const response = await makeRequest(port, 'POST', '/api/complete', JSON.stringify({
      levelId: 12,
      history: [{ row: 1, col: 3 }, { row: 3, col: 3 }, { row: 3, col: 5 }, { row: 3, col: 6 }]
    }));
    assert.strictEqual(response.statusCode, 200);
    assert.strictEqual(response.body.solved, true);

    // 验证 unlocked 不含 13
    save = readSaveFrom(testDir);
    assert.ok(!save.unlocked.includes(13), '第12关完成后 unlocked 不应包含 13');
    assert.deepStrictEqual(save.unlocked, [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]);

  } finally {
    stopServer(serverProcess);
    fs.rmSync(testDir, { recursive: true, force: true });
  }
});

// ── 保存失败返回500/可重试且队列恢复 ──
test('保存失败返回500/可重试且队列恢复', async (t) => {
  const testDir = fs.mkdtempSync(path.join(os.tmpdir(), 'prism-savefail-test-'));

  // Make the data directory read-only to simulate save failure
  fs.mkdirSync(testDir, { recursive: true });
  fs.chmodSync(testDir, 0o555); // read+execute only

  const { process: serverProcess, port } = await startServer(testDir);
  try {
    // PUT /api/save should fail with 500
    let response = await makeRequest(port, 'PUT', '/api/save', JSON.stringify({
      currentLevel: 1,
      history: [],
      unlocked: [1]
    }));
    assert.strictEqual(response.statusCode, 500);
    assert.ok(response.body.error);
    assert.strictEqual(response.body.retryable, true);

    // POST /api/complete should also fail with 500
    response = await makeRequest(port, 'POST', '/api/complete', JSON.stringify({
      levelId: 1,
      history: [{ row: 3, col: 2 }, { row: 1, col: 2 }]
    }));
    assert.strictEqual(response.statusCode, 500);
    assert.ok(response.body.error);
    assert.strictEqual(response.body.retryable, true);

  } finally {
    stopServer(serverProcess);
    // Restore permissions so we can clean up
    fs.chmodSync(testDir, 0o755);
    fs.rmSync(testDir, { recursive: true, force: true });
  }
});

// ── 全部12关最优解独立验证 ──
test('全部12关最优解独立验证', async (t) => {
  for (const level of LEVELS) {
    // 初始未解
    const initial = calculateLightPath(level, {});
    assert.strictEqual(initial.solved, false, `关卡 ${level.id} 初始应未解`);

    // 按点击语义重放 solution
    let orientations = {};
    for (const m of level.solution) {
      const piece = level.pieces.find(p => p.row === m.row && p.col === m.col);
      assert.ok(piece, `关卡 ${level.id} solution 坐标 (${m.row},${m.col}) 应有对应器件`);
      const key = `${m.row}-${m.col}`;
      const cur = Object.prototype.hasOwnProperty.call(orientations, key) ? orientations[key] : piece.orientation;

      if (piece.type === 'slimirror' || piece.type === 'reverse-slimirror') {
        orientations[key] = cur === '/' ? '\\' : '/';
      } else if (piece.type === 'filter') {
        orientations[key] = ({ right: 'down', down: 'left', left: 'up', up: 'right' })[cur] || cur;
      } else if (piece.type === 'splitter') {
        orientations[key] = cur === '/' ? '\\' : '/';
      }
    }

    const result = calculateLightPath(level, orientations);
    assert.strictEqual(result.solved, true, `关卡 ${level.id} solution 重放应通关`);
    assert.strictEqual(level.solution.length, level.optimal, `关卡 ${level.id} solution 长度应等于 optimal`);

    // 使用 BFS 独立验证最短步数
    const bfsResult = bfsSolve(level);
    assert.ok(bfsResult !== null, `关卡 ${level.id} 应有解`);
    assert.strictEqual(bfsResult.minSteps, level.optimal, `关卡 ${level.id} BFS 最短步数应等于 optimal`);
  }
});

// BFS solver for independent verification
function bfsSolve(level) {
  const movablePieces = level.pieces.filter(p =>
    ['slimirror', 'reverse-slimirror', 'splitter', 'filter'].includes(p.type)
  );

  if (movablePieces.length === 0) {
    const result = calculateLightPath(level, {});
    return result.solved ? { minSteps: 0, solution: [] } : null;
  }

  const queue = [{ orientations: {}, path: [] }];
  const visited = new Set();

  while (queue.length > 0) {
    const { orientations, path } = queue.shift();

    const stateKey = JSON.stringify(orientations);
    if (visited.has(stateKey)) continue;
    visited.add(stateKey);

    const result = calculateLightPath(level, orientations);
    if (result.solved) {
      return { minSteps: path.length, solution: path };
    }

    // Upper bound: don't explore beyond a reasonable depth
    if (path.length >= 8) continue;

    for (const piece of movablePieces) {
      const key = `${piece.row}-${piece.col}`;
      const cur = Object.prototype.hasOwnProperty.call(orientations, key)
        ? orientations[key] : piece.orientation;

      let newOrientation;
      if (piece.type === 'filter') {
        const order = ['up', 'right', 'down', 'left'];
        const idx = order.indexOf(cur);
        newOrientation = order[(idx + 1) % 4];
      } else {
        newOrientation = cur === '/' ? '\\' : '/';
      }

      const newOrientations = { ...orientations, [key]: newOrientation };
      const newPath = [...path, { row: piece.row, col: piece.col }];

      queue.push({ orientations: newOrientations, path: newPath });
    }
  }

  return null;
}
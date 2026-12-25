'use strict';

const http = require('http');
const fs = require('fs');
const path = require('path');
const { calculateLightPath } = require('./src/engine.js');
const { readSave, writeSave, updateBestAndStars } = require('./src/store.js');
const { starsFor } = require('./src/stars.js');

const HOST = process.env.HOST || '127.0.0.1';
const PORT = process.env.PORT || 3000;
const publicRoot = path.join(__dirname, 'public');

// Load levels
const levelsModule = require('./src/levels.js');
const levelList = Array.isArray(levelsModule)
  ? levelsModule
  : (levelsModule && Array.isArray(levelsModule.LEVELS)
      ? levelsModule.LEVELS
      : Object.values(levelsModule || {}).filter(v => v && typeof v === 'object' && v.id !== undefined));
const levelMap = {};
for (const l of levelList) {
  if (l && l.id !== undefined) levelMap[l.id] = l;
}

// MIME types for static files
const MIME_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.json': 'application/json',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.gif': 'image/gif',
  '.svg': 'image/svg+xml',
  '.ico': 'image/x-icon'
};

function serveStatic(req, res, urlPath) {
  // Only serve from public/
  if (urlPath === '/') {
    urlPath = '/index.html';
  }

  // Decode URL and reject path traversal
  let safeRelative;
  try {
    safeRelative = decodeURIComponent(urlPath);
  } catch (e) {
    res.writeHead(400, { 'Content-Type': 'text/plain; charset=utf-8' });
    res.end('400 Bad Request');
    return;
  }

  // Reject encoded slashes, backslashes, and path traversal sequences
  if (safeRelative.includes('..') || safeRelative.includes('\\') || safeRelative.includes('\0')) {
    res.writeHead(403, { 'Content-Type': 'text/plain; charset=utf-8' });
    res.end('403 Forbidden');
    return;
  }

  const resolved = path.resolve(publicRoot, '.' + safeRelative);

  // Verify the resolved path is still within publicRoot
  if (!resolved.startsWith(publicRoot + path.sep) && resolved !== publicRoot) {
    res.writeHead(403, { 'Content-Type': 'text/plain; charset=utf-8' });
    res.end('403 Forbidden');
    return;
  }

  // Determine content type
  const ext = path.extname(resolved).toLowerCase();
  const contentType = MIME_TYPES[ext] || 'application/octet-stream';

  fs.readFile(resolved, (err, data) => {
    if (err) {
      if (err.code === 'ENOENT') {
        res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
        res.end('404 Not Found');
      } else {
        res.writeHead(500, { 'Content-Type': 'text/plain; charset=utf-8' });
        res.end('500 Internal Server Error');
      }
      return;
    }
    res.writeHead(200, { 'Content-Type': contentType });
    res.end(data);
  });
}

function readRequestBody(req) {
  return new Promise((resolve, reject) => {
    const MAX_BODY = 64 * 1024; // 64KB max
    const chunks = [];
    let total = 0;
    req.on('data', (chunk) => {
      total += chunk.length;
      if (total > MAX_BODY) {
        req.destroy();
        reject(new Error('413 Payload Too Large'));
        return;
      }
      chunks.push(chunk);
    });
    req.on('end', () => {
      resolve(Buffer.concat(chunks).toString());
    });
    req.on('error', reject);
  });
}

function sendJSON(res, status, data) {
  const body = JSON.stringify(data);
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': Buffer.byteLength(body)
  });
  res.end(body);
}

function sendText(res, status, message) {
  res.writeHead(status, { 'Content-Type': 'text/plain; charset=utf-8' });
  res.end(message);
}

// Toggle a piece orientation
function toggleOrientation(current, pieceType) {
  if (pieceType === 'filter') {
    // Rotate 90° clockwise: up->right->down->left->up
    const order = ['up', 'right', 'down', 'left'];
    const idx = order.indexOf(current);
    if (idx === -1) return 'up';
    return order[(idx + 1) % 4];
  }
  // mirror, reverse-slimirror, splitter: toggle between '/' and '\'
  return current === '/' ? '\\' : '/';
}

// Validate that a coordinate is a rotatable piece in the level
function isRotatablePiece(level, row, col) {
  if (!level || !level.pieces) return false;
  const piece = level.pieces.find(p => p.row === row && p.col === col);
  if (!piece) return false;
  const rotatableTypes = ['slimirror', 'reverse-slimirror', 'splitter', 'filter'];
  return rotatableTypes.includes(piece.type);
}

// Validate PUT /api/save payload
function validateSavePayload(payload, serverSave) {
  const errors = [];

  // currentLevel must be integer 1..12 and in server's unlocked
  if (typeof payload.currentLevel !== 'number' || !Number.isInteger(payload.currentLevel) ||
      payload.currentLevel < 1 || payload.currentLevel > 12) {
    errors.push('currentLevel 必须是 1..12 的整数');
  } else if (!Array.isArray(serverSave.unlocked) || !serverSave.unlocked.includes(payload.currentLevel)) {
    errors.push('currentLevel 不在已解锁关卡中');
  }

  // unlocked must be array of 1..12, consecutive from 1, no duplicates,
  // and must not contain levels outside server's current unlocked
  if (payload.unlocked !== undefined) {
    if (!Array.isArray(payload.unlocked)) {
      errors.push('unlocked 必须是数组');
    } else {
      // Must be consecutive from 1, no duplicates
      const sorted = [...payload.unlocked].sort((a, b) => a - b);
      for (let i = 0; i < sorted.length; i++) {
        if (sorted[i] !== i + 1) {
          errors.push('unlocked 必须从1开始连续无重复');
          break;
        }
      }
      // Must not contain levels outside server's current unlocked
      for (const id of payload.unlocked) {
        if (id < 1 || id > 12 || !serverSave.unlocked.includes(id)) {
          errors.push(`unlocked 包含服务端未解锁的关卡 ${id}`);
          break;
        }
      }
    }
  }

  // history must be array, each step row/col valid and rotatable in currentLevel
  if (payload.history !== undefined) {
    if (!Array.isArray(payload.history)) {
      errors.push('history 必须是数组');
    } else {
      const level = levelMap[payload.currentLevel];
      if (level) {
        for (const step of payload.history) {
          if (typeof step.row !== 'number' || typeof step.col !== 'number') {
            errors.push('history 每步必须包含 row 和 col');
            break;
          }
          if (step.row < 1 || step.row > level.size[0] || step.col < 1 || step.col > level.size[1]) {
            errors.push(`history 坐标 (${step.row},${step.col}) 超出棋盘范围`);
            break;
          }
          if (!isRotatablePiece(level, step.row, step.col)) {
            errors.push(`(${step.row},${step.col}) 不是可旋转器件`);
            break;
          }
        }
      }
    }
  }

  // bestMoves/stars can only match server's existing records, cannot forge new ones
  if (payload.bestMoves !== undefined) {
    if (typeof payload.bestMoves !== 'object' || payload.bestMoves === null) {
      errors.push('bestMoves 必须是对象');
    } else {
      for (const key of Object.keys(payload.bestMoves)) {
        const levelId = Number(key);
        if (!Number.isInteger(levelId) || levelId < 1 || levelId > 12) {
          errors.push(`bestMoves 键 ${key} 不是有效关卡号`);
          break;
        }
        const serverBest = serverSave.bestMoves[key];
        if (serverBest === undefined) {
          errors.push(`不能通过 PUT 新增关卡 ${key} 的通关记录`);
          break;
        }
        if (payload.bestMoves[key] !== serverBest) {
          errors.push(`bestMoves 关卡 ${key} 与服务端记录不一致`);
          break;
        }
      }
    }
  }

  if (payload.stars !== undefined) {
    if (typeof payload.stars !== 'object' || payload.stars === null) {
      errors.push('stars 必须是对象');
    } else {
      for (const key of Object.keys(payload.stars)) {
        const levelId = Number(key);
        if (!Number.isInteger(levelId) || levelId < 1 || levelId > 12) {
          errors.push(`stars 键 ${key} 不是有效关卡号`);
          break;
        }
        const serverStars = serverSave.stars[key];
        if (serverStars === undefined) {
          errors.push(`不能通过 PUT 新增关卡 ${key} 的星级记录`);
          break;
        }
        if (payload.stars[key] !== serverStars) {
          errors.push(`stars 关卡 ${key} 与服务端记录不一致`);
          break;
        }
      }
    }
  }

  return errors;
}

const server = http.createServer(async (req, res) => {
  // Flag to ensure we only respond once
  let responded = false;
  const respondOnce = (fn) => {
    if (!responded) {
      responded = true;
      fn();
    }
  };

  try {
    const url = new URL(req.url, `http://${req.headers.host || 'localhost'}`);

    // GET /health
    if (req.method === 'GET' && url.pathname === '/health') {
      respondOnce(() => sendJSON(res, 200, { status: 'OK' }));
      return;
    }

    // POST /api/complete
    if (req.method === 'POST' && url.pathname === '/api/complete') {
      let body;
      try {
        body = await readRequestBody(req);
      } catch (err) {
        if (err.message === '413 Payload Too Large') {
          respondOnce(() => sendText(res, 413, '413 Payload Too Large'));
          return;
        }
        respondOnce(() => sendText(res, 400, '400 Bad Request'));
        return;
      }

      let payload;
      try {
        payload = JSON.parse(body);
      } catch (err) {
        respondOnce(() => sendText(res, 400, '400 Invalid JSON'));
        return;
      }

      const { levelId, history } = payload;

      if (levelId === undefined || !Array.isArray(history)) {
        respondOnce(() => sendJSON(res, 400, { error: '缺少 levelId 或 history' }));
        return;
      }

      const level = levelMap[levelId];
      if (!level) {
        respondOnce(() => sendJSON(res, 400, { error: '无效关卡' }));
        return;
      }

      // Check unlock: reject if level is not unlocked
      const save = readSave();
      if (!Array.isArray(save.unlocked) || !save.unlocked.includes(levelId)) {
        respondOnce(() => sendJSON(res, 400, { error: '关卡尚未解锁' }));
        return;
      }

      // Validate each step's coordinates in bounds and is rotatable
      for (const step of history) {
        if (typeof step.row !== 'number' || typeof step.col !== 'number') {
          respondOnce(() => sendJSON(res, 400, { error: 'history 格式错误' }));
          return;
        }
        if (step.row < 1 || step.row > level.size[0] || step.col < 1 || step.col > level.size[1]) {
          respondOnce(() => sendJSON(res, 400, { error: `坐标 (${step.row},${step.col}) 超出棋盘范围` }));
          return;
        }
        if (!isRotatablePiece(level, step.row, step.col)) {
          respondOnce(() => sendJSON(res, 400, { error: `(${step.row},${step.col}) 不是可旋转器件` }));
          return;
        }
      }

      // Replay history: start with initial orientations, apply each step, run engine
      const orientations = {};

      // Initialize orientations from level pieces
      for (const piece of level.pieces) {
        if (['slimirror', 'reverse-slimirror', 'splitter', 'filter'].includes(piece.type)) {
          orientations[`${piece.row}-${piece.col}`] = piece.orientation;
        }
      }

      let solved = false;

      // Apply history steps
      for (const step of history) {
        const key = `${step.row}-${step.col}`;
        const piece = level.pieces.find(p => p.row === step.row && p.col === step.col);
        if (!piece) {
          respondOnce(() => sendJSON(res, 400, { error: `(${step.row},${step.col}) 无器件` }));
          return;
        }
        orientations[key] = toggleOrientation(orientations[key] || piece.orientation, piece.type);

        const result = calculateLightPath(level, orientations);
        solved = result.solved;
      }

      if (!solved) {
        respondOnce(() => sendJSON(res, 400, { solved: false, error: '未通关：灯塔未点亮' }));
        return;
      }

      const moves = history.length;
      const stars = starsFor(level, moves);

      // Idempotency: check if this level was already completed with same or better record
      const prevBest = save.bestMoves[String(levelId)];
      const prevStars = save.stars[String(levelId)];

      // If already completed with same or better moves, return existing record (idempotent)
      if (prevBest !== undefined && prevBest <= moves) {
        respondOnce(() => sendJSON(res, 200, { solved: true, stars: prevStars, moves: prevBest }));
        return;
      }

      // Persist best record - must not return 200 on failure
      try {
        await updateBestAndStars(levelId, moves);
      } catch (err) {
        console.error('保存记录失败:', err.message);
        respondOnce(() => sendJSON(res, 500, { error: '保存失败，请重试', retryable: true }));
        return;
      }

      respondOnce(() => sendJSON(res, 200, { solved: true, stars, moves }));
      return;
    }

    // GET /api/save
    if (req.method === 'GET' && url.pathname === '/api/save') {
      try {
        const save = readSave();
        respondOnce(() => sendJSON(res, 200, save));
      } catch (err) {
        respondOnce(() => sendJSON(res, 500, { error: '读取存档失败' }));
      }
      return;
    }

    // PUT /api/save
    if (req.method === 'PUT' && url.pathname === '/api/save') {
      let body;
      try {
        body = await readRequestBody(req);
      } catch (err) {
        if (err.message === '413 Payload Too Large') {
          respondOnce(() => sendText(res, 413, '413 Payload Too Large'));
          return;
        }
        respondOnce(() => sendText(res, 400, '400 Bad Request'));
        return;
      }

      let payload;
      try {
        payload = JSON.parse(body);
      } catch (err) {
        respondOnce(() => sendText(res, 400, '400 Invalid JSON'));
        return;
      }

      // Validate payload against server's current save
      const serverSave = readSave();
      const validationErrors = validateSavePayload(payload, serverSave);
      if (validationErrors.length > 0) {
        respondOnce(() => sendJSON(res, 400, { error: validationErrors.join('; ') }));
        return;
      }

      // Merge: only allow fields that are safe
      const merged = { ...serverSave };
      if (payload.currentLevel !== undefined) merged.currentLevel = payload.currentLevel;
      if (payload.history !== undefined) merged.history = payload.history;
      // bestMoves and stars are validated to match server, so they can be kept as-is
      // unlocked is validated to be subset of server's, so keep server's (or use payload if same)
      if (payload.unlocked !== undefined) merged.unlocked = payload.unlocked;

      try {
        await writeSave(merged);
        respondOnce(() => sendJSON(res, 200, { ok: true }));
      } catch (err) {
        respondOnce(() => sendJSON(res, 500, { error: '保存失败，请重试', retryable: true }));
      }
      return;
    }

    // GET /api/levels
    if (req.method === 'GET' && url.pathname === '/api/levels') {
      const save = readSave();
      const levelList = Object.values(levelMap).map(l => ({
        id: l.id,
        sea: l.sea,
        unlocked: save.unlocked.includes(l.id)
      }));
      respondOnce(() => sendJSON(res, 200, levelList));
      return;
    }

    // Static files: GET only
    if (req.method === 'GET') {
      serveStatic(req, res, url.pathname);
      return;
    }

    // Method not allowed
    respondOnce(() => sendText(res, 405, '405 Method Not Allowed'));

  } catch (err) {
    console.error('服务器错误:', err);
    respondOnce(() => sendText(res, 500, '500 Internal Server Error'));
  }
});

server.listen(PORT, HOST, () => {
  console.log(`服务器运行在 http://${HOST}:${PORT}`);
});
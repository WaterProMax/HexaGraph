'use strict';

const http = require('http');
const fs = require('fs');
const path = require('path');

const store = require('./src/store');
const stock = require('./src/stock');
const recipe = require('./src/recipe');
const batch = require('./src/batch');
const trace = require('./src/trace');

const PUBLIC_DIR = path.join(__dirname, 'public');
const DATA_DIR = process.env.HEXAGRAPH_DATA_DIR || path.join(__dirname, 'data');
const WRITE_QUEUE = store.createWriteQueue();

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.json': 'application/json; charset=utf-8',
  '.ico': 'image/x-icon',
  '.txt': 'text/plain; charset=utf-8',
};

function sendJson(res, status, body) {
  const payload = JSON.stringify(body);
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': Buffer.byteLength(payload),
    'Cache-Control': 'no-store',
  });
  res.end(payload);
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    req.on('data', (chunk) => {
      size += chunk.length;
      if (size > 1e6) {
        reject(Object.assign(new Error('请求体过大'), { status: 400 }));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on('end', () => {
      const raw = Buffer.concat(chunks).toString('utf8').trim();
      if (!raw) return resolve({});
      try {
        const parsed = JSON.parse(raw);
        if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
          return reject(Object.assign(new Error('请求体必须是 JSON 对象'), { status: 400 }));
        }
        resolve(parsed);
      } catch (err) {
        reject(Object.assign(new Error('JSON 解析失败'), { status: 400 }));
      }
    });
    req.on('error', (err) => reject(Object.assign(err, { status: 400 })));
  });
}

function serveStatic(res, relPath) {
  const normalized = path.normalize(relPath).replace(/^([/\\])+/, '');
  const target = path.resolve(PUBLIC_DIR, normalized);
  const root = path.resolve(PUBLIC_DIR);
  if (target !== root && !target.startsWith(root + path.sep)) {
    sendJson(res, 404, { error: '未找到资源' });
    return;
  }
  fs.readFile(target, (err, data) => {
    if (err) {
      sendJson(res, 404, { error: '未找到资源' });
      return;
    }
    const type = MIME[path.extname(target).toLowerCase()] || 'application/octet-stream';
    res.writeHead(200, {
      'Content-Type': type,
      'Content-Length': data.length,
      'Cache-Control': 'no-store',
    });
    res.end(data);
  });
}

function toPositiveInt(value) {
  const n = typeof value === 'string' ? Number(value.trim()) : value;
  if (typeof n !== 'number' || !Number.isFinite(n) || !Number.isInteger(n) || n <= 0) return null;
  return n;
}

function errorMessage(err) {
  const raw = (err && err.message) || '服务器内部错误';
  if (raw.includes('来货单号')) return '来货单号重复';
  return raw;
}

async function buildState() {
  const stockState = await stock.getStock({ dataDir: DATA_DIR });
  const listed = await trace.listBatches({}, { dataDir: DATA_DIR });
  const batches = (listed.batches || []).map((b) => ({
    code: b.code,
    recipe: b.recipe,
    grams: b.grams,
    status: b.status,
    yieldGrams: b.yieldGrams,
    lossRate: b.lossRate,
    unitCost: b.unitCost,
    timeline: b.timeline || [],
  }));
  return {
    stock: { items: stockState.items, ledger: stockState.ledger || [] },
    batches,
    finishedTotal: listed.finishedTotal || 0,
    todayFinished: listed.todayFinished || 0,
  };
}

async function handleApi(req, res, pathname) {
  const method = req.method || 'GET';

  if (pathname === '/api/state' && method === 'GET') {
    const state = await buildState();
    return sendJson(res, 200, state);
  }

  if (pathname === '/api/quote' && method === 'POST') {
    const body = await readBody(req);
    const grams = toPositiveInt(body.grams);
    if (grams === null) return sendJson(res, 400, { error: '投料克重无效' });
    const recipeCode = body.recipe || 'morning-mist';
    const result = recipe.calculate({ recipe: recipeCode, grams });
    return sendJson(res, 200, result);
  }

  if (pathname === '/api/batches' && method === 'POST') {
    const body = await readBody(req);
    const grams = toPositiveInt(body.grams);
    if (grams === null) return sendJson(res, 400, { error: '投料克重无效' });
    const code = typeof body.code === 'string' ? body.code.trim() : '';
    if (!code) return sendJson(res, 400, { error: '批号不能为空' });
    const created = await batch.createBatch(
      { code, recipe: body.recipe || 'morning-mist', grams },
      { dataDir: DATA_DIR, queue: WRITE_QUEUE }
    );
    return sendJson(res, 201, created);
  }

  const actionMatch = pathname.match(/^\/api\/batches\/([^/]+)\/(cancel|start)$/);
  if (actionMatch && method === 'POST') {
    const code = decodeURIComponent(actionMatch[1]);
    const action = actionMatch[2];
    const updated =
      action === 'cancel'
        ? await batch.cancelBatch(code, { dataDir: DATA_DIR, queue: WRITE_QUEUE })
        : await batch.startBatch(code, { dataDir: DATA_DIR, queue: WRITE_QUEUE });
    return sendJson(res, 200, updated);
  }

  const finishMatch = pathname.match(/^\/api\/batches\/([^/]+)\/finish$/);
  if (finishMatch && method === 'POST') {
    const code = decodeURIComponent(finishMatch[1]);
    const body = await readBody(req);
    const yieldGrams = toPositiveInt(body.yieldGrams);
    if (yieldGrams === null) return sendJson(res, 400, { error: '成品重量无效' });
    const result = await batch.finishBatch(code, yieldGrams, { dataDir: DATA_DIR, queue: WRITE_QUEUE });
    return sendJson(res, 200, result);
  }

  if (pathname === '/api/receipts' && method === 'POST') {
    const body = await readBody(req);
    const grams = toPositiveInt(body.grams);
    if (grams === null) return sendJson(res, 400, { error: '克重必须是正整数' });
    const receiptNo = typeof body.receiptNo === 'string' ? body.receiptNo.trim() : '';
    if (!receiptNo) return sendJson(res, 400, { error: '来货单号不能为空' });
    const bean = body.bean === 'N' ? 'N' : 'W';
    const result = await stock.createReceipt({ bean, grams, receiptNo }, { dataDir: DATA_DIR, queue: WRITE_QUEUE });
    return sendJson(res, 200, result);
  }

  return sendJson(res, 404, { error: '未找到接口' });
}

async function handleRequest(req, res) {
  let pathname;
  try {
    pathname = new URL(req.url || '/', 'http://localhost').pathname;
  } catch (err) {
    return sendJson(res, 400, { error: '请求路径无效' });
  }

  try {
    if (pathname === '/health') {
      return sendJson(res, 200, { status: 'OK' });
    }
    if (pathname.startsWith('/api/')) {
      return await handleApi(req, res, pathname);
    }
    if (pathname === '/' || pathname === '/index.html') {
      return serveStatic(res, 'index.html');
    }
    if (pathname.startsWith('/public/')) {
      return serveStatic(res, pathname.slice('/public/'.length));
    }
    return sendJson(res, 404, { error: '未找到资源' });
  } catch (err) {
    const status = err && Number.isInteger(err.status) ? err.status : 500;
    return sendJson(res, status, { error: errorMessage(err) });
  }
}

const server = http.createServer((req, res) => {
  handleRequest(req, res).catch(() => {
    if (!res.headersSent) sendJson(res, 500, { error: '服务器内部错误' });
    else res.end();
  });
});

if (require.main === module) {
  const port = Number(process.env.PORT) || 3000;
  const host = process.env.HOST || '127.0.0.1';
  server.listen(port, host, () => {
    process.stdout.write('EMBER 余温 listening on http://' + host + ':' + port + '\n');
  });
}

module.exports = { server, handleRequest };

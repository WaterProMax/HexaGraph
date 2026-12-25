'use strict';

/**
 * 薄 HTTP 适配层：只做路由、JSON 解析与错误映射。
 * 业务逻辑全部来自 lib/（shows / holds / orders / wallet），
 * 数据目录由 lib/store 依据 HEXAGRAPH_DATA_DIR 决定，这里不碰任何存储细节。
 */

const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');

const shows = require('./lib/shows');
const holds = require('./lib/holds');
const orders = require('./lib/orders');
const wallet = require('./lib/wallet');

const PUBLIC_DIR = path.join(__dirname, 'public');
const MAX_BODY_BYTES = 64 * 1024;

const STATIC_FILES = {
  '/': { file: 'index.html', type: 'text/html; charset=utf-8' },
  '/index.html': { file: 'index.html', type: 'text/html; charset=utf-8' },
  '/public/style.css': { file: 'style.css', type: 'text/css; charset=utf-8' },
  '/public/app.js': { file: 'app.js', type: 'text/javascript; charset=utf-8' },
};

function sendJson(res, statusCode, payload) {
  const body = JSON.stringify(payload);
  res.writeHead(statusCode, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': Buffer.byteLength(body),
    'Cache-Control': 'no-store',
  });
  res.end(body);
}

function sendError(res, statusCode, message) {
  sendJson(res, statusCode, { error: message || '请求失败' });
}

function statusOf(err) {
  const raw = err && (err.statusCode || err.status);
  const code = Number(raw);
  if (Number.isInteger(code) && code >= 400 && code <= 599) return code;
  return 500;
}

function messageOf(err) {
  if (err && typeof err.message === 'string' && err.message.trim()) return err.message;
  return '服务器内部错误';
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    req.on('data', (chunk) => {
      size += chunk.length;
      if (size > MAX_BODY_BYTES) {
        const err = new Error('请求体过大');
        err.statusCode = 400;
        reject(err);
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
    req.on('error', reject);
  });
}

async function readJsonBody(req) {
  const raw = await readBody(req);
  if (!raw.trim()) return {};
  let parsed;
  try {
    parsed = JSON.parse(raw);
  } catch (err) {
    const bad = new Error('请求体不是合法 JSON');
    bad.statusCode = 400;
    throw bad;
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    const bad = new Error('请求体必须是 JSON 对象');
    bad.statusCode = 400;
    throw bad;
  }
  return parsed;
}

function serveStatic(res, entry) {
  const filePath = path.join(PUBLIC_DIR, entry.file);
  fs.readFile(filePath, (err, data) => {
    if (err) {
      sendError(res, 404, '页面资源不存在');
      return;
    }
    res.writeHead(200, {
      'Content-Type': entry.type,
      'Content-Length': data.length,
      'Cache-Control': 'no-cache',
    });
    res.end(data);
  });
}

function decodeSegment(value) {
  try {
    return decodeURIComponent(value);
  } catch (err) {
    return value;
  }
}

async function handle(req, res) {
  const url = new URL(req.url || '/', 'http://localhost');
  const pathname = url.pathname;
  const method = (req.method || 'GET').toUpperCase();

  if (method === 'GET' && pathname === '/health') {
    sendJson(res, 200, { status: 'OK' });
    return;
  }

  if (method === 'GET' && Object.prototype.hasOwnProperty.call(STATIC_FILES, pathname)) {
    serveStatic(res, STATIC_FILES[pathname]);
    return;
  }

  if (method === 'GET' && pathname === '/api/shows') {
    sendJson(res, 200, await shows.listShows());
    return;
  }

  const seatsMatch = /^\/api\/shows\/([^/]+)\/seats$/.exec(pathname);
  if (method === 'GET' && seatsMatch) {
    sendJson(res, 200, await shows.getSeats(decodeSegment(seatsMatch[1])));
    return;
  }

  if (method === 'POST' && pathname === '/api/holds') {
    const body = await readJsonBody(req);
    const result = await holds.createHold({
      showId: body.showId,
      name: body.name,
      seats: body.seats,
    });
    sendJson(res, 200, result);
    return;
  }

  const holdMatch = /^\/api\/holds\/([^/]+)$/.exec(pathname);
  if (method === 'DELETE' && holdMatch) {
    sendJson(res, 200, await holds.releaseHold(decodeSegment(holdMatch[1])));
    return;
  }

  if (method === 'POST' && pathname === '/api/orders') {
    const body = await readJsonBody(req);
    const ticket = await orders.createOrder({ holdId: body.holdId });
    sendJson(res, 200, ticket);
    return;
  }

  if (method === 'GET' && pathname === '/api/orders') {
    const name = url.searchParams.get('name');
    sendJson(res, 200, await wallet.getWallet(name));
    return;
  }

  const refundMatch = /^\/api\/orders\/([^/]+)\/refund$/.exec(pathname);
  if (method === 'POST' && refundMatch) {
    const body = await readJsonBody(req);
    const result = await wallet.refundOrder(decodeSegment(refundMatch[1]), body.name);
    sendJson(res, 200, result);
    return;
  }

  sendError(res, 404, '接口不存在');
}

const server = http.createServer((req, res) => {
  Promise.resolve()
    .then(() => handle(req, res))
    .catch((err) => {
      if (res.headersSent) {
        try {
          res.end();
        } catch (e) {
          /* ignore */
        }
        return;
      }
      const status = statusOf(err);
      if (status >= 500) {
        // 未捕获异常：记录但不崩溃。
        console.error('[server] 未处理异常:', err && err.stack ? err.stack : err);
      }
      sendError(res, status, messageOf(err));
    });
});

server.on('clientError', (err, socket) => {
  if (socket && !socket.destroyed) {
    socket.end('HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n');
  }
});

if (require.main === module) {
  const host = process.env.HOST || '127.0.0.1';
  const port = Number(process.env.PORT) || 3000;
  server.listen(port, host, () => {
    console.log(`Lumen 售票服务已启动：http://${host}:${port}`);
  });
}

module.exports = { server, handle };

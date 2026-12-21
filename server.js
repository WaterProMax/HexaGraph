'use strict';

const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');

const {
  ValidationError,
  addBookmark,
  searchBookmarks,
  deleteBookmark,
} = require('./src/bookmarks.js');
const { createStore } = require('./src/store.js');

const HOST = process.env.HOST || '127.0.0.1';
const PORT = Number(process.env.PORT || 3000);

const PUBLIC_DIR = path.resolve(__dirname, 'public');
const INDEX_FILE = path.join(PUBLIC_DIR, 'index.html');

const MAX_BODY_BYTES = 1024 * 1024;

function sendJson(res, statusCode, payload) {
  const body = JSON.stringify(payload);
  res.writeHead(statusCode, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': Buffer.byteLength(body),
  });
  res.end(body);
}

function sendText(res, statusCode, text) {
  res.writeHead(statusCode, { 'Content-Type': 'text/plain; charset=utf-8' });
  res.end(text);
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    req.on('data', (chunk) => {
      size += chunk.length;
      if (size > MAX_BODY_BYTES) {
        reject(new ValidationError('request body too large', 'body'));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
    req.on('error', reject);
  });
}

function parseJsonBody(raw) {
  if (typeof raw !== 'string' || raw.trim() === '') return {};
  try {
    const parsed = JSON.parse(raw);
    if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
      throw new ValidationError('request body must be a JSON object', 'body');
    }
    return parsed;
  } catch (err) {
    if (err instanceof ValidationError) throw err;
    throw new ValidationError('request body must be valid JSON', 'body');
  }
}

/**
 * Build the request handler bound to a bookmark store.
 * Exposed so tests can inject a temporary store.
 */
function createHandler(options = {}) {
  const store = options.store || createStore();

  return async function handleRequest(req, res) {
    let url;
    try {
      url = new URL(req.url || '/', `http://${req.headers.host || 'localhost'}`);
    } catch {
      sendText(res, 400, 'Bad Request');
      return;
    }

    const { pathname } = url;
    const method = (req.method || 'GET').toUpperCase();

    try {
      if (pathname === '/health') {
        if (method !== 'GET' && method !== 'HEAD') {
          sendText(res, 405, 'Method Not Allowed');
          return;
        }
        sendText(res, 200, 'ok');
        return;
      }

      if (pathname === '/' || pathname === '/index.html') {
        if (method !== 'GET' && method !== 'HEAD') {
          sendText(res, 405, 'Method Not Allowed');
          return;
        }
        const html = fs.readFileSync(INDEX_FILE, 'utf8');
        res.writeHead(200, {
          'Content-Type': 'text/html; charset=utf-8',
          'Content-Length': Buffer.byteLength(html),
        });
        res.end(method === 'HEAD' ? undefined : html);
        return;
      }

      if (pathname === '/api/bookmarks') {
        if (method === 'GET') {
          const keyword = url.searchParams.get('q') || url.searchParams.get('search') || '';
          const all = await store.read();
          sendJson(res, 200, searchBookmarks(all, keyword));
          return;
        }

        if (method === 'POST') {
          const raw = await readBody(req);
          const payload = parseJsonBody(raw);
          const current = await store.read();
          const { bookmark, bookmarks } = addBookmark(current, payload);
          await store.write(bookmarks);
          sendJson(res, 201, bookmark);
          return;
        }

        sendText(res, 405, 'Method Not Allowed');
        return;
      }

      const deleteMatch = /^\/api\/bookmarks\/([^/]+)$/.exec(pathname);
      if (deleteMatch) {
        if (method !== 'DELETE') {
          sendText(res, 405, 'Method Not Allowed');
          return;
        }
        const id = decodeURIComponent(deleteMatch[1]);
        const current = await store.read();
        const { removed, bookmarks } = deleteBookmark(current, id);
        if (!removed) {
          sendJson(res, 404, { error: 'bookmark not found' });
          return;
        }
        await store.write(bookmarks);
        sendJson(res, 200, removed);
        return;
      }

      sendText(res, 404, 'Not Found');
    } catch (err) {
      if (err instanceof ValidationError || (err && err.status === 400)) {
        sendJson(res, 400, { error: err.message, field: err.field });
        return;
      }
      sendJson(res, 500, { error: 'internal server error' });
    }
  };
}

const defaultHandler = createHandler();

function handleRequest(req, res) {
  return defaultHandler(req, res);
}

function createServer(options = {}) {
  return http.createServer(createHandler(options));
}

function start() {
  const server = createServer();
  server.listen(PORT, HOST, () => {
    console.log(`Bookmark server listening on http://${HOST}:${PORT}`);
  });
  return server;
}

if (require.main === module) {
  start();
}

module.exports = { createServer, createHandler, handleRequest, HOST, PORT };

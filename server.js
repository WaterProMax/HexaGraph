'use strict';

/**
 * M4 启动与健康检查 + M1 页面路由 + /api/todos 薄转发
 *
 * - 监听 process.env.HOST || "127.0.0.1" 与 process.env.PORT || 3000
 * - GET /health 返回 HTTP 200
 * - GET / 返回完整 HTML 页面（src/page.js，契约 C1）
 * - /api/todos 系列请求只做 HTTP 适配（方法/路径 -> M2 函数调用、JSON 编解码、
 *   状态码映射），业务规则全部由 M2（src/api.js）实现，本文件不重复实现校验逻辑
 * - npm start / npm run dev 均为 node server.js，可重复启动
 * - 端口占用或启动失败输出明确错误
 *
 * 作为模块被 require 时不自动监听，便于测试与后续任务复用。
 */

const http = require('http');
const page = require('./src/page');
const api = require('./src/api');

const DEFAULT_HOST = '127.0.0.1';
const DEFAULT_PORT = 3000;

/**
 * 解析监听配置。
 * @param {NodeJS.ProcessEnv} [env]
 * @returns {{host: string, port: number}}
 */
function resolveListenOptions(env) {
  const source = env || process.env;
  const host = source.HOST || DEFAULT_HOST;
  const rawPort = source.PORT;
  const port = rawPort === undefined || rawPort === '' ? DEFAULT_PORT : Number(rawPort);
  if (!Number.isInteger(port) || port < 0 || port > 65535) {
    throw new Error(`无效的 PORT 环境变量：${rawPort}`);
  }
  return { host, port };
}

/**
 * 解析数据目录（未设置时使用 src/store.js 的默认目录）。
 * @param {NodeJS.ProcessEnv} [env]
 * @returns {string|undefined}
 */
function resolveDataDir(env) {
  const source = env || process.env;
  const dir = source.DATA_DIR;
  return dir === undefined || dir === '' ? undefined : dir;
}

/**
 * 发送 JSON 响应。
 * @param {import('http').ServerResponse} res
 * @param {number} status
 * @param {unknown} payload
 */
function sendJson(res, status, payload) {
  const body = JSON.stringify(payload);
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': Buffer.byteLength(body),
    'Cache-Control': 'no-store',
  });
  res.end(body);
}

/**
 * 发送 HTML 响应。
 * @param {import('http').ServerResponse} res
 * @param {number} status
 * @param {string} html
 */
function sendHtml(res, status, html) {
  res.writeHead(status, {
    'Content-Type': 'text/html; charset=utf-8',
    'Content-Length': Buffer.byteLength(html),
    'Cache-Control': 'no-store',
  });
  res.end(html);
}

/**
 * 读取并解析 JSON 请求体；空体返回 {}。
 * 仅做 HTTP 层解码，不做业务校验（业务校验在 M2）。
 * @param {import('http').IncomingMessage} req
 * @returns {Promise<object>}
 */
function readJsonBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    req.on('data', (chunk) => {
      size += chunk.length;
      if (size > 1024 * 1024) {
        reject(new api.ApiError(413, '请求体过大'));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on('end', () => {
      const raw = Buffer.concat(chunks).toString('utf8').trim();
      if (raw === '') {
        resolve({});
        return;
      }
      try {
        const parsed = JSON.parse(raw);
        resolve(parsed && typeof parsed === 'object' ? parsed : {});
      } catch (err) {
        reject(new api.ApiError(400, '请求体不是合法 JSON'));
      }
    });
    req.on('error', reject);
  });
}

/**
 * 处理 /api/todos 系列请求：路径/方法 -> M2 函数，结果按 C2–C6 包装为 JSON。
 *
 * 响应体形状（与 C2–C6 的 outputs 名称一致）：
 *   GET    /api/todos            -> 200 { todos: [...] }        (C2)
 *   POST   /api/todos            -> 201 { todo: {...} }         (C3)
 *   PATCH  /api/todos/:id        -> 200 { todo: {...} }         (C4)
 *   POST   /api/todos/:id/toggle -> 200 { todo: {...} }         (C5)
 *   DELETE /api/todos/:id        -> 200 { removed: true }       (C6)
 * 错误体统一为 { error: string }，状态码由 M2 的 ApiError.status 决定。
 *
 * @param {import('http').IncomingMessage} req
 * @param {import('http').ServerResponse} res
 * @param {string} pathname
 * @param {string|undefined} dataDir
 * @returns {Promise<boolean>} 是否已处理
 */
async function handleApi(req, res, pathname, dataDir) {
  if (pathname !== '/api/todos' && !pathname.startsWith('/api/todos/')) {
    return false;
  }

  const rest = pathname.slice('/api/todos'.length);
  const segments = rest.split('/').filter((segment) => segment !== '');

  try {
    if (segments.length === 0) {
      if (req.method === 'GET') {
        sendJson(res, 200, { todos: api.listTodos(dataDir) });
        return true;
      }
      if (req.method === 'POST') {
        const body = await readJsonBody(req);
        sendJson(res, 201, { todo: api.createTodo(body.title, dataDir) });
        return true;
      }
      sendJson(res, 405, { error: 'method_not_allowed' });
      return true;
    }

    const id = decodeURIComponent(segments[0]);

    if (segments.length === 1) {
      if (req.method === 'PATCH' || req.method === 'PUT') {
        const body = await readJsonBody(req);
        sendJson(res, 200, { todo: api.updateTodoTitle(id, body.title, dataDir) });
        return true;
      }
      if (req.method === 'DELETE') {
        sendJson(res, 200, { removed: api.removeTodo(id, dataDir) });
        return true;
      }
      sendJson(res, 405, { error: 'method_not_allowed' });
      return true;
    }

    if (segments.length === 2 && segments[1] === 'toggle' && req.method === 'POST') {
      sendJson(res, 200, { todo: api.toggleTodo(id, dataDir) });
      return true;
    }

    sendJson(res, 404, { error: 'not_found', path: pathname });
    return true;
  } catch (err) {
    if (err && err.name === 'ApiError') {
      sendJson(res, err.status, { error: err.message });
      return true;
    }
    sendJson(res, 500, { error: err && err.message ? err.message : '服务器内部错误' });
    return true;
  }
}

/**
 * 创建 HTTP 服务（不监听）。
 * @param {{dataDir?: string}} [options]
 * @returns {import('http').Server}
 */
function createServer(options) {
  const dataDir = options && options.dataDir !== undefined ? options.dataDir : resolveDataDir();

  return http.createServer((req, res) => {
    const url = req.url || '/';
    const pathname = url.split('?')[0];

    if (pathname === '/health') {
      sendJson(res, 200, { status: 'ok' });
      return;
    }

    if (pathname === '/' && (req.method === 'GET' || req.method === 'HEAD')) {
      sendHtml(res, 200, page.renderPage());
      return;
    }

    handleApi(req, res, pathname, dataDir)
      .then((handled) => {
        if (handled) {
          return;
        }
        sendJson(res, 404, { error: 'not_found', path: pathname });
      })
      .catch((err) => {
        sendJson(res, 500, { error: err && err.message ? err.message : '服务器内部错误' });
      });
  });
}

/**
 * 启动服务并返回监听中的 server 实例。
 * @param {{host?: string, port?: number, dataDir?: string}} [options]
 * @returns {Promise<import('http').Server>}
 */
function startServer(options) {
  const { host, port } = options || resolveListenOptions();
  const server = createServer(options);

  return new Promise((resolve, reject) => {
    const onError = (err) => {
      server.removeListener('listening', onListening);
      if (err && err.code === 'EADDRINUSE') {
        reject(new Error(`端口 ${port} 已被占用（${host}:${port}），请释放该端口或设置 PORT 环境变量后重试。`));
        return;
      }
      if (err && err.code === 'EACCES') {
        reject(new Error(`没有权限监听 ${host}:${port}，请更换端口或提升权限。`));
        return;
      }
      reject(new Error(`服务启动失败（${host}:${port}）：${err && err.message ? err.message : String(err)}`));
    };

    const onListening = () => {
      server.removeListener('error', onError);
      resolve(server);
    };

    server.once('error', onError);
    server.once('listening', onListening);
    server.listen(port, host);
  });
}

/**
 * 命令行入口：启动服务，失败时输出明确错误并以非零码退出。
 * @returns {Promise<void>}
 */
async function main() {
  let options;
  try {
    options = resolveListenOptions();
  } catch (err) {
    console.error(`[启动失败] ${err.message}`);
    process.exitCode = 1;
    return;
  }

  try {
    const server = await startServer(options);
    const address = server.address();
    const shownHost = address && typeof address === 'object' ? address.address : options.host;
    const shownPort = address && typeof address === 'object' ? address.port : options.port;
    console.log(`待办服务已启动：http://${shownHost}:${shownPort}/ （健康检查 /health）`);

    const shutdown = (signal) => {
      console.log(`收到 ${signal}，正在关闭服务…`);
      server.close(() => {
        process.exit(0);
      });
    };
    process.once('SIGINT', () => shutdown('SIGINT'));
    process.once('SIGTERM', () => shutdown('SIGTERM'));
  } catch (err) {
    console.error(`[启动失败] ${err.message}`);
    process.exitCode = 1;
  }
}

if (require.main === module) {
  main();
}

module.exports = {
  DEFAULT_HOST,
  DEFAULT_PORT,
  resolveListenOptions,
  resolveDataDir,
  createServer,
  startServer,
  main,
};

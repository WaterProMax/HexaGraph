'use strict';

/**
 * M4 启动与健康检查
 *
 * - 监听 process.env.HOST || "127.0.0.1" 与 process.env.PORT || 3000
 * - GET /health 返回 HTTP 200
 * - npm start / npm run dev 均为 node server.js，可重复启动
 * - 端口占用或启动失败输出明确错误
 *
 * 作为模块被 require 时不自动监听，便于测试与后续任务复用。
 */

const http = require('http');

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
 * 创建 HTTP 服务（不监听）。
 * @returns {import('http').Server}
 */
function createServer() {
  return http.createServer((req, res) => {
    const url = req.url || '/';
    const pathname = url.split('?')[0];

    if (pathname === '/health') {
      const body = JSON.stringify({ status: 'ok' });
      res.writeHead(200, {
        'Content-Type': 'application/json; charset=utf-8',
        'Content-Length': Buffer.byteLength(body),
      });
      res.end(body);
      return;
    }

    const body = JSON.stringify({ error: 'not_found', path: pathname });
    res.writeHead(404, {
      'Content-Type': 'application/json; charset=utf-8',
      'Content-Length': Buffer.byteLength(body),
    });
    res.end(body);
  });
}

/**
 * 启动服务并返回监听中的 server 实例。
 * @param {{host?: string, port?: number}} [options]
 * @returns {Promise<import('http').Server>}
 */
function startServer(options) {
  const { host, port } = options || resolveListenOptions();
  const server = createServer();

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
  createServer,
  startServer,
  main,
};

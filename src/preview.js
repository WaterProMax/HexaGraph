'use strict';

/**
 * M5 预览启动入口（契约 C9）
 *
 * 目标（F7）：预览实例与验收服务/数据完全隔离。
 *  - 数据隔离：预览默认使用独立数据目录 <repo>/data-preview，
 *    与验收/正式默认目录 <repo>/data（src/store.js 的 DEFAULT_DATA_DIR）不同；
 *    可用 PREVIEW_DATA_DIR 覆盖，但解析结果永远不会等于验收目录。
 *  - 端口隔离：预览默认监听 127.0.0.1:3100，与验收/正式默认端口 3000 不同；
 *    可用 PREVIEW_PORT 覆盖，但解析结果永远不会等于验收端口。
 *  - 服务隔离：预览复用 server.js 的 createServer/startServer，但只传入
 *    预览自己的 dataDir 与端口，不读取验收进程的 DATA_DIR/PORT 环境变量，
 *    因此两个进程之间没有共享的监听端口或数据文件。
 *
 * 契约 C9：
 *   inputs:  dataDir (string, required) —— 预览专用数据目录，与验收数据隔离
 *   outputs: isolated (boolean, required) —— 预览服务与数据是否与验收过程隔离
 *
 * 作为模块被 require 时不自动监听，便于测试与复用。
 */

const path = require('path');
const store = require('./store');
const server = require('../server');

/** 预览默认监听地址 */
const DEFAULT_PREVIEW_HOST = '127.0.0.1';
/** 预览默认端口（与验收/正式默认端口 3000 不同） */
const DEFAULT_PREVIEW_PORT = 3100;
/** 预览默认数据目录名（与验收/正式默认目录 data 不同） */
const DEFAULT_PREVIEW_DATA_DIR_NAME = 'data-preview';

/** 验收/正式默认数据目录（来自 M3 的 store 默认值） */
const ACCEPTANCE_DATA_DIR = path.resolve(store.DEFAULT_DATA_DIR);
/** 验收/正式默认端口（来自 M4 的 server 默认值） */
const ACCEPTANCE_PORT = server.DEFAULT_PORT;

/** 预览默认数据目录 */
const DEFAULT_PREVIEW_DATA_DIR = path.resolve(
  path.join(__dirname, '..', DEFAULT_PREVIEW_DATA_DIR_NAME),
);

/**
 * 规范化路径，便于比较（解析为绝对路径并去掉末尾分隔符）。
 * @param {string} dir
 * @returns {string}
 */
function normalizeDir(dir) {
  const resolved = path.resolve(dir);
  return resolved.length > 1 && resolved.endsWith(path.sep)
    ? resolved.slice(0, -1)
    : resolved;
}

/**
 * 判断两个数据目录是否指向同一位置（含父子目录关系，避免嵌套共享数据）。
 * @param {string} a
 * @param {string} b
 * @returns {boolean}
 */
function sameOrNestedDir(a, b) {
  const left = normalizeDir(a);
  const right = normalizeDir(b);
  if (left === right) {
    return true;
  }
  return left.startsWith(right + path.sep) || right.startsWith(left + path.sep);
}

/**
 * 解析预览数据目录。
 * 优先使用显式传入的 dataDir，其次 PREVIEW_DATA_DIR，最后默认 data-preview。
 * 结果与验收目录相同或互相嵌套时抛出错误，保证数据隔离。
 * @param {{dataDir?: string, env?: NodeJS.ProcessEnv}} [options]
 * @returns {string} 绝对路径
 */
function resolvePreviewDataDir(options) {
  const opts = options || {};
  const env = opts.env || process.env;

  let candidate;
  if (opts.dataDir !== undefined && opts.dataDir !== null && opts.dataDir !== '') {
    candidate = opts.dataDir;
  } else if (env.PREVIEW_DATA_DIR !== undefined && env.PREVIEW_DATA_DIR !== '') {
    candidate = env.PREVIEW_DATA_DIR;
  } else {
    candidate = DEFAULT_PREVIEW_DATA_DIR;
  }

  const resolved = normalizeDir(candidate);
  if (sameOrNestedDir(resolved, ACCEPTANCE_DATA_DIR)) {
    throw new Error(
      `预览数据目录不能与验收数据目录相同或互相嵌套：${resolved}（验收目录 ${ACCEPTANCE_DATA_DIR}）`,
    );
  }
  return resolved;
}

/**
 * 解析预览监听配置。
 * 优先使用显式传入的 host/port，其次 PREVIEW_HOST/PREVIEW_PORT，最后默认值。
 * 端口与验收端口相同时抛出错误，保证服务隔离。
 * @param {{host?: string, port?: number|string, env?: NodeJS.ProcessEnv}} [options]
 * @returns {{host: string, port: number}}
 */
function resolvePreviewListenOptions(options) {
  const opts = options || {};
  const env = opts.env || process.env;

  const host = opts.host || env.PREVIEW_HOST || DEFAULT_PREVIEW_HOST;

  let rawPort;
  if (opts.port !== undefined && opts.port !== null && opts.port !== '') {
    rawPort = opts.port;
  } else if (env.PREVIEW_PORT !== undefined && env.PREVIEW_PORT !== '') {
    rawPort = env.PREVIEW_PORT;
  } else {
    rawPort = DEFAULT_PREVIEW_PORT;
  }

  const port = Number(rawPort);
  if (!Number.isInteger(port) || port < 0 || port > 65535) {
    throw new Error(`无效的预览端口：${rawPort}`);
  }
  if (port === ACCEPTANCE_PORT) {
    throw new Error(
      `预览端口不能与验收端口相同：${port}，请设置 PREVIEW_PORT 使用其他端口。`,
    );
  }
  return { host, port };
}

/**
 * 解析完整的预览配置。
 * @param {{dataDir?: string, host?: string, port?: number|string, env?: NodeJS.ProcessEnv}} [options]
 * @returns {{dataDir: string, host: string, port: number, isolated: boolean}}
 */
function resolvePreviewOptions(options) {
  const dataDir = resolvePreviewDataDir(options);
  const { host, port } = resolvePreviewListenOptions(options);
  return {
    dataDir,
    host,
    port,
    isolated: isIsolated({ dataDir, port }),
  };
}

/**
 * 判断给定预览配置是否与验收服务/数据隔离。
 * @param {{dataDir?: string, port?: number}} [config]
 * @returns {boolean}
 */
function isIsolated(config) {
  const cfg = config || {};
  const dataDir = cfg.dataDir === undefined ? DEFAULT_PREVIEW_DATA_DIR : cfg.dataDir;
  const port = cfg.port === undefined ? DEFAULT_PREVIEW_PORT : Number(cfg.port);
  const dataIsolated = !sameOrNestedDir(dataDir, ACCEPTANCE_DATA_DIR);
  const portIsolated = port !== ACCEPTANCE_PORT;
  return dataIsolated && portIsolated;
}

/**
 * 创建预览 HTTP 服务（不监听），数据目录固定为预览目录。
 * @param {{dataDir?: string, env?: NodeJS.ProcessEnv}} [options]
 * @returns {import('http').Server}
 */
function createPreviewServer(options) {
  const dataDir = resolvePreviewDataDir(options);
  return server.createServer({ dataDir });
}

/**
 * 启动预览服务并返回监听中的 server 实例。
 * @param {{dataDir?: string, host?: string, port?: number|string, env?: NodeJS.ProcessEnv}} [options]
 * @returns {Promise<import('http').Server>}
 */
function startPreview(options) {
  const config = resolvePreviewOptions(options);
  return server.startServer({
    host: config.host,
    port: config.port,
    dataDir: config.dataDir,
  });
}

/**
 * 命令行入口：启动预览实例，失败时输出明确错误并以非零码退出。
 * @returns {Promise<void>}
 */
async function main() {
  let config;
  try {
    config = resolvePreviewOptions();
  } catch (err) {
    console.error(`[预览启动失败] ${err.message}`);
    process.exitCode = 1;
    return;
  }

  try {
    const instance = await startPreview(config);
    const address = instance.address();
    const shownHost = address && typeof address === 'object' ? address.address : config.host;
    const shownPort = address && typeof address === 'object' ? address.port : config.port;
    console.log(
      `预览服务已启动：http://${shownHost}:${shownPort}/ （数据目录 ${config.dataDir}，与验收数据隔离）`,
    );

    const shutdown = (signal) => {
      console.log(`收到 ${signal}，正在关闭预览服务…`);
      instance.close(() => {
        process.exit(0);
      });
    };
    process.once('SIGINT', () => shutdown('SIGINT'));
    process.once('SIGTERM', () => shutdown('SIGTERM'));
  } catch (err) {
    console.error(`[预览启动失败] ${err.message}`);
    process.exitCode = 1;
  }
}

if (require.main === module) {
  main();
}

module.exports = {
  DEFAULT_PREVIEW_HOST,
  DEFAULT_PREVIEW_PORT,
  DEFAULT_PREVIEW_DATA_DIR,
  ACCEPTANCE_DATA_DIR,
  ACCEPTANCE_PORT,
  resolvePreviewDataDir,
  resolvePreviewListenOptions,
  resolvePreviewOptions,
  isIsolated,
  createPreviewServer,
  startPreview,
  main,
};

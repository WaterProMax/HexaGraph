'use strict';

/**
 * M1 持久化存储（接口 C7）
 *
 * 职责：
 *  - 业务数据保存在数据目录（默认 <项目>/data，可用 HEXAGRAPH_DATA_DIR 覆盖）下的 JSON 文件；
 *  - 仅当文件首次缺失时用默认值初始化；
 *  - 写入使用同目录临时文件 + fsync + rename 原子替换；
 *  - 文件损坏（非法 JSON / 结构不符）时报错，且不覆盖、不删除原文件；
 *  - 所有写操作通过串行队列执行，避免并发写互相覆盖。
 *
 * 仅使用 Node.js 标准库。
 */

const fs = require('node:fs');
const fsp = require('node:fs/promises');
const path = require('node:path');

const PROJECT_ROOT = path.resolve(__dirname, '..');

/** 实体名 -> 文件名（小写复数） */
const ENTITY_FILES = Object.freeze({
  Stock: 'stock.json',
  Receipt: 'receipts.json',
  Batch: 'batches.json',
  Ledger: 'ledger.json',
});

/** 实体名 -> 首次缺文件时的初始数据 */
const DEFAULT_DATA = Object.freeze({
  Stock: () => ({
    items: [
      { bean: 'W', actual: 6000, reserved: 0, available: 6000 },
      { bean: 'N', actual: 4000, reserved: 0, available: 4000 },
    ],
  }),
  Receipt: () => ({ items: [] }),
  Batch: () => ({ items: [] }),
  Ledger: () => ({ items: [] }),
});

/** 存储层错误：调用方（HTTP 层）应映射为 500。 */
class StoreError extends Error {
  constructor(message, options) {
    super(message);
    this.name = 'StoreError';
    this.code = 'STORE_ERROR';
    this.status = 500;
    if (options && options.cause) this.cause = options.cause;
  }
}

/** 数据文件损坏：原文件保持不动。 */
class StoreCorruptionError extends StoreError {
  constructor(entity, filePath, detail) {
    super(`数据文件损坏（${entity}）：${filePath}：${detail}`);
    this.name = 'StoreCorruptionError';
    this.code = 'STORE_CORRUPTED';
    this.entity = entity;
    this.filePath = filePath;
  }
}

function resolveDataDir(explicitDir) {
  const dir = explicitDir || process.env.HEXAGRAPH_DATA_DIR || path.join(PROJECT_ROOT, 'data');
  return path.resolve(dir);
}

function entityFileName(entity) {
  if (typeof entity !== 'string' || entity.length === 0) {
    throw new StoreError('实体名必须是非空字符串');
  }
  const fileName = ENTITY_FILES[entity];
  if (!fileName) {
    throw new StoreError(`未知实体：${entity}`);
  }
  return fileName;
}

function entityPath(entity, dataDir) {
  return path.join(resolveDataDir(dataDir), entityFileName(entity));
}

function isPlainObject(value) {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function validatePayload(entity, payload) {
  if (!isPlainObject(payload)) {
    throw new StoreError(`实体 ${entity} 的写入内容必须是对象`);
  }
  if (!Array.isArray(payload.items)) {
    throw new StoreError(`实体 ${entity} 的写入内容必须包含 items 数组`);
  }
  return payload;
}

function clone(value) {
  return JSON.parse(JSON.stringify(value));
}

async function ensureDataDir(dataDir) {
  const dir = resolveDataDir(dataDir);
  await fsp.mkdir(dir, { recursive: true });
  return dir;
}

async function fsyncDir(dir) {
  let handle;
  try {
    handle = await fsp.open(dir, 'r');
    await handle.sync();
  } catch (err) {
    // 某些平台不支持对目录 fsync，忽略即可（rename 本身仍是原子的）。
    if (err && (err.code === 'EISDIR' || err.code === 'EPERM' || err.code === 'EINVAL' || err.code === 'EBADF')) {
      return;
    }
    throw err;
  } finally {
    if (handle) await handle.close().catch(() => {});
  }
}

/**
 * 原子写入：写临时文件 -> fsync -> rename 覆盖目标。
 * 失败时清理临时文件，目标文件保持原状。
 */
async function atomicWriteFile(filePath, contents) {
  const dir = path.dirname(filePath);
  await fsp.mkdir(dir, { recursive: true });
  const tmpPath = path.join(
    dir,
    `.${path.basename(filePath)}.${process.pid}.${Date.now()}.${Math.random().toString(16).slice(2)}.tmp`,
  );
  let handle;
  try {
    handle = await fsp.open(tmpPath, 'wx', 0o600);
    await handle.writeFile(contents, 'utf8');
    await handle.sync();
    await handle.close();
    handle = undefined;
    await fsp.rename(tmpPath, filePath);
    await fsyncDir(dir);
  } catch (err) {
    if (handle) await handle.close().catch(() => {});
    await fsp.rm(tmpPath, { force: true }).catch(() => {});
    throw err;
  }
}

function parseEntityFile(entity, filePath, raw) {
  let parsed;
  try {
    parsed = JSON.parse(raw);
  } catch (err) {
    throw new StoreCorruptionError(entity, filePath, `JSON 解析失败：${err.message}`);
  }
  if (!isPlainObject(parsed) || !Array.isArray(parsed.items)) {
    throw new StoreCorruptionError(entity, filePath, '结构不符：缺少 items 数组');
  }
  return parsed;
}

/**
 * 读取实体数据。文件缺失时用默认值初始化（仅首次），并原子写入。
 * 文件损坏时抛出 StoreCorruptionError，原文件保持不变。
 */
async function readEntity(entity, options = {}) {
  const filePath = entityPath(entity, options.dataDir);
  let raw;
  try {
    raw = await fsp.readFile(filePath, 'utf8');
  } catch (err) {
    if (err && err.code === 'ENOENT') {
      const initial = DEFAULT_DATA[entity]();
      await atomicWriteFile(filePath, `${JSON.stringify(initial, null, 2)}\n`);
      return clone(initial);
    }
    throw new StoreError(`读取数据文件失败（${entity}）：${filePath}：${err.message}`, { cause: err });
  }
  return clone(parseEntityFile(entity, filePath, raw));
}

/**
 * 写入实体数据（原子替换）。payload 必须是 { items: [...] } 形状的对象。
 * 返回写入后的数据副本。
 */
async function writeEntity(entity, payload, options = {}) {
  const data = validatePayload(entity, payload);
  const filePath = entityPath(entity, options.dataDir);
  const serialized = `${JSON.stringify(data, null, 2)}\n`;
  try {
    await atomicWriteFile(filePath, serialized);
  } catch (err) {
    if (err instanceof StoreError) throw err;
    throw new StoreError(`写入数据文件失败（${entity}）：${filePath}：${err.message}`, { cause: err });
  }
  return clone(data);
}

/** 串行写队列：所有写操作按提交顺序依次执行。 */
function createWriteQueue() {
  let tail = Promise.resolve();
  return function enqueue(task) {
    if (typeof task !== 'function') {
      return Promise.reject(new StoreError('写队列任务必须是函数'));
    }
    const run = tail.then(() => task());
    // 队列本身不因单个任务失败而中断。
    tail = run.then(
      () => undefined,
      () => undefined,
    );
    return run;
  };
}

const defaultWriteQueue = createWriteQueue();

/**
 * 串行执行一次读-改-写事务。
 * mutator 接收当前数据副本，返回新的数据（或 undefined 表示不修改）。
 */
function updateEntity(entity, mutator, options = {}) {
  if (typeof mutator !== 'function') {
    return Promise.reject(new StoreError('mutator 必须是函数'));
  }
  const queue = options.queue || defaultWriteQueue;
  return queue(async () => {
    const current = await readEntity(entity, options);
    const next = await mutator(current);
    if (next === undefined) return current;
    return writeEntity(entity, next, options);
  });
}

/** 确保数据目录存在（启动时调用）。 */
async function initDataDir(options = {}) {
  return ensureDataDir(options.dataDir);
}

/** 同步判断数据目录是否存在（供测试/启动检查使用）。 */
function dataDirExists(options = {}) {
  return fs.existsSync(resolveDataDir(options.dataDir));
}

module.exports = {
  ENTITY_FILES,
  DEFAULT_DATA,
  StoreError,
  StoreCorruptionError,
  resolveDataDir,
  entityPath,
  initDataDir,
  dataDirExists,
  readEntity,
  writeEntity,
  updateEntity,
  createWriteQueue,
  atomicWriteFile,
};

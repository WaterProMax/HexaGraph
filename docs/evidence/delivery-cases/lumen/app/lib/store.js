'use strict';

/**
 * 原子 JSON 存储。
 *
 * 约定：
 * - 数据目录由调用方给出（默认取环境变量 HEXAGRAPH_DATA_DIR，其次项目 data/）。
 * - 每个业务集合一个 JSON 文件，写入时先写同目录临时文件再 rename 原子替换。
 * - 仅在文件缺失时用初始化数据创建；文件存在但损坏时抛错，绝不覆盖原文件。
 */

const fs = require('node:fs');
const path = require('node:path');

const PROJECT_ROOT = path.resolve(__dirname, '..');

class StoreError extends Error {
  constructor(message, code) {
    super(message);
    this.name = 'StoreError';
    this.code = code || 'STORE_ERROR';
  }
}

class CorruptDataError extends StoreError {
  constructor(file, cause) {
    super(`数据文件损坏：${file}`, 'CORRUPT_DATA');
    this.file = file;
    this.cause = cause;
  }
}

function resolveDataDir(explicitDir) {
  if (explicitDir) return path.resolve(explicitDir);
  if (process.env.HEXAGRAPH_DATA_DIR) {
    return path.resolve(process.env.HEXAGRAPH_DATA_DIR);
  }
  return path.join(PROJECT_ROOT, 'data');
}

function ensureDir(dir) {
  fs.mkdirSync(dir, { recursive: true });
}

function filePathFor(dir, name) {
  if (typeof name !== 'string' || !/^[A-Za-z0-9_-]+$/.test(name)) {
    throw new StoreError(`非法数据集合名：${String(name)}`, 'INVALID_NAME');
  }
  return path.join(dir, `${name}.json`);
}

function readJsonFile(file) {
  let raw;
  try {
    raw = fs.readFileSync(file, 'utf8');
  } catch (err) {
    if (err && err.code === 'ENOENT') return { exists: false, value: undefined };
    throw err;
  }
  try {
    return { exists: true, value: JSON.parse(raw) };
  } catch (err) {
    throw new CorruptDataError(file, err);
  }
}

/**
 * 原子写入：临时文件 + fsync + rename。
 */
function writeJsonAtomic(file, value) {
  const dir = path.dirname(file);
  ensureDir(dir);
  const tmp = path.join(
    dir,
    `.${path.basename(file)}.${process.pid}.${Date.now()}.${Math.random()
      .toString(16)
      .slice(2)}.tmp`
  );
  const payload = `${JSON.stringify(value, null, 2)}\n`;
  let fd;
  try {
    fd = fs.openSync(tmp, 'w');
    fs.writeFileSync(fd, payload, 'utf8');
    fs.fsyncSync(fd);
    fs.closeSync(fd);
    fd = undefined;
    fs.renameSync(tmp, file);
  } catch (err) {
    if (fd !== undefined) {
      try {
        fs.closeSync(fd);
      } catch (_) {
        /* ignore */
      }
    }
    try {
      fs.unlinkSync(tmp);
    } catch (_) {
      /* ignore */
    }
    throw err;
  }
}

/**
 * 读取集合；文件缺失时用 initialValue 初始化（仅首次）。
 * 文件损坏时抛 CorruptDataError，原文件保持不变。
 */
function readCollection(name, initialValue, options) {
  const dir = resolveDataDir(options && options.dataDir);
  const file = filePathFor(dir, name);
  const result = readJsonFile(file);
  if (result.exists) return result.value;
  const initial = typeof initialValue === 'function' ? initialValue() : initialValue;
  writeJsonAtomic(file, initial);
  return initial;
}

/**
 * 覆盖写入集合（原子替换）。
 */
function writeCollection(name, value, options) {
  const dir = resolveDataDir(options && options.dataDir);
  const file = filePathFor(dir, name);
  writeJsonAtomic(file, value);
  return value;
}

/**
 * 读-改-写：mutator 返回新值（或原地修改后返回同一对象）。
 */
function updateCollection(name, initialValue, mutator, options) {
  const current = readCollection(name, initialValue, options);
  const next = mutator(current);
  const value = next === undefined ? current : next;
  writeCollection(name, value, options);
  return value;
}

module.exports = {
  PROJECT_ROOT,
  StoreError,
  CorruptDataError,
  resolveDataDir,
  filePathFor,
  readJsonFile,
  writeJsonAtomic,
  readCollection,
  writeCollection,
  updateCollection,
};

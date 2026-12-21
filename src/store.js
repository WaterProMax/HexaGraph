'use strict';

/**
 * M3 本机文件持久化存储
 *
 * 契约 C7：
 *   inputs:  dataDir (string, required), todos (array, optional)
 *   outputs: todos (array, required) —— 从数据文件加载的记录列表
 *
 * 行为：
 *  - 数据文件固定为 <dataDir>/todos.json
 *  - 文件缺失、为空或内容不是数组时，按空列表启动
 *  - 首次写入时自动创建数据目录与文件
 *  - 写入采用「临时文件 + 原子重命名」，避免半截文件
 */

const fs = require('fs');
const path = require('path');

const DEFAULT_DATA_DIR = path.join(__dirname, '..', 'data');
const DATA_FILE_NAME = 'todos.json';

/**
 * 解析数据文件路径。
 * @param {string} [dataDir]
 * @returns {string}
 */
function dataFilePath(dataDir) {
  return path.join(dataDir || DEFAULT_DATA_DIR, DATA_FILE_NAME);
}

/**
 * 从数据目录加载记录列表。
 * 文件缺失、为空或内容非法时返回空列表。
 * @param {string} [dataDir]
 * @returns {Array<{id: string, title: string, done: boolean}>}
 */
function loadTodos(dataDir) {
  const filePath = dataFilePath(dataDir);

  let raw;
  try {
    raw = fs.readFileSync(filePath, 'utf8');
  } catch (err) {
    if (err && err.code === 'ENOENT') {
      return [];
    }
    throw err;
  }

  if (raw.trim() === '') {
    return [];
  }

  let parsed;
  try {
    parsed = JSON.parse(raw);
  } catch (err) {
    throw new Error(`数据文件格式非法（${filePath}）：${err.message}`);
  }

  if (!Array.isArray(parsed)) {
    throw new Error(`数据文件内容应为数组（${filePath}）`);
  }

  return parsed;
}

/**
 * 将记录列表写入数据目录，返回写入的记录列表。
 * 目录或文件不存在时自动创建。
 * @param {string} [dataDir]
 * @param {Array<{id: string, title: string, done: boolean}>} [todos]
 * @returns {Array<{id: string, title: string, done: boolean}>}
 */
function saveTodos(dataDir, todos) {
  const list = Array.isArray(todos) ? todos : [];
  const filePath = dataFilePath(dataDir);
  const dir = path.dirname(filePath);

  fs.mkdirSync(dir, { recursive: true });

  const tmpPath = `${filePath}.${process.pid}.${Date.now()}.tmp`;
  const payload = `${JSON.stringify(list, null, 2)}\n`;
  try {
    fs.writeFileSync(tmpPath, payload, 'utf8');
    fs.renameSync(tmpPath, filePath);
  } catch (err) {
    try {
      fs.unlinkSync(tmpPath);
    } catch (cleanupErr) {
      if (!cleanupErr || cleanupErr.code !== 'ENOENT') {
        // 清理失败不掩盖原始错误
      }
    }
    throw err;
  }

  return list;
}

module.exports = {
  DEFAULT_DATA_DIR,
  DATA_FILE_NAME,
  dataFilePath,
  loadTodos,
  saveTodos,
};

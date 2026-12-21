'use strict';

/**
 * M3 本机文件持久化存储（桩）
 *
 * 契约 C7：
 *   inputs:  dataDir (string, required), todos (array, optional)
 *   outputs: todos (array, required) —— 从数据文件加载的记录列表
 *
 * 后续任务（T-02）实现按 dataDir 读写 data/todos.json。
 */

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
 * 从数据目录加载记录列表（桩：返回空列表）。
 * @param {string} [dataDir]
 * @returns {Array<{id: string, title: string, done: boolean}>}
 */
function loadTodos(dataDir) {
  void dataFilePath(dataDir);
  return [];
}

/**
 * 将记录列表写入数据目录（桩：不做任何写入）。
 * @param {string} [dataDir]
 * @param {Array<{id: string, title: string, done: boolean}>} [todos]
 * @returns {Array<{id: string, title: string, done: boolean}>}
 */
function saveTodos(dataDir, todos) {
  void dataFilePath(dataDir);
  return Array.isArray(todos) ? todos : [];
}

module.exports = {
  DEFAULT_DATA_DIR,
  DATA_FILE_NAME,
  dataFilePath,
  loadTodos,
  saveTodos,
};

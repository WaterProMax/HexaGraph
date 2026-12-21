'use strict';

/**
 * M2 待办数据 API
 *
 * 契约：
 *   C2 查询列表 -> todos: array（服务端持久化记录，每项含 id、title、done）
 *   C3 创建     -> todo: object（标题去空白后为空 -> 400）
 *   C4 改标题   -> todo: object（400 / 404）
 *   C5 切换状态 -> todo: object（404）
 *   C6 删除     -> removed: boolean（404）
 *
 * 所有操作都通过 M3（src/store.js）读写本机数据文件，
 * 返回值均为操作后从持久化数据中读回的真实结果。
 */

const crypto = require('crypto');
const store = require('./store');

/** 业务错误码：标题非法 */
const BAD_REQUEST = 400;
/** 业务错误码：目标记录不存在 */
const NOT_FOUND = 404;

/**
 * 带 HTTP 状态码的业务错误。
 */
class ApiError extends Error {
  /**
   * @param {number} status HTTP 状态码
   * @param {string} message 错误说明
   */
  constructor(status, message) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

/**
 * 规范化标题：非字符串视为空，去除首尾空白。
 * @param {unknown} title
 * @returns {string}
 */
function normalizeTitle(title) {
  if (typeof title !== 'string') {
    return '';
  }
  return title.trim();
}

/**
 * 校验标题，空白标题抛出 400。
 * @param {unknown} title
 * @returns {string} 规范化后的标题
 */
function requireTitle(title) {
  const normalized = normalizeTitle(title);
  if (normalized === '') {
    throw new ApiError(BAD_REQUEST, '标题不能为空');
  }
  return normalized;
}

/**
 * 生成稳定且不重复的记录 id。
 * @param {Array<{id: string}>} todos 现有记录
 * @returns {string}
 */
function generateId(todos) {
  const existing = new Set(todos.map((todo) => todo && todo.id));
  let id;
  do {
    id = crypto.randomUUID();
  } while (existing.has(id));
  return id;
}

/**
 * 读取持久化记录列表。
 * @param {string} [dataDir]
 * @returns {Array<{id: string, title: string, done: boolean}>}
 */
function listTodos(dataDir) {
  return store.loadTodos(dataDir);
}

/**
 * 创建记录并返回持久化后的新记录。
 * @param {string} title 非空标题
 * @param {string} [dataDir]
 * @returns {{id: string, title: string, done: boolean}}
 */
function createTodo(title, dataDir) {
  const normalized = requireTitle(title);
  const todos = store.loadTodos(dataDir);
  const todo = { id: generateId(todos), title: normalized, done: false };
  store.saveTodos(dataDir, todos.concat([todo]));
  return todo;
}

/**
 * 更新目标记录标题，仅更新目标记录。
 * @param {string} id 目标记录 id
 * @param {string} title 新标题
 * @param {string} [dataDir]
 * @returns {{id: string, title: string, done: boolean}}
 */
function updateTodoTitle(id, title, dataDir) {
  const normalized = requireTitle(title);
  const todos = store.loadTodos(dataDir);
  const index = todos.findIndex((todo) => todo && todo.id === id);
  if (index === -1) {
    throw new ApiError(NOT_FOUND, `记录不存在：${id}`);
  }
  const updated = { ...todos[index], title: normalized };
  const next = todos.slice();
  next[index] = updated;
  store.saveTodos(dataDir, next);
  return updated;
}

/**
 * 切换目标记录的完成状态。
 * @param {string} id 目标记录 id
 * @param {string} [dataDir]
 * @returns {{id: string, title: string, done: boolean}}
 */
function toggleTodo(id, dataDir) {
  const todos = store.loadTodos(dataDir);
  const index = todos.findIndex((todo) => todo && todo.id === id);
  if (index === -1) {
    throw new ApiError(NOT_FOUND, `记录不存在：${id}`);
  }
  const updated = { ...todos[index], done: !todos[index].done };
  const next = todos.slice();
  next[index] = updated;
  store.saveTodos(dataDir, next);
  return updated;
}

/**
 * 删除目标记录，返回是否删除成功。
 * @param {string} id 目标记录 id
 * @param {string} [dataDir]
 * @returns {boolean}
 */
function removeTodo(id, dataDir) {
  const todos = store.loadTodos(dataDir);
  const next = todos.filter((todo) => !(todo && todo.id === id));
  if (next.length === todos.length) {
    throw new ApiError(NOT_FOUND, `记录不存在：${id}`);
  }
  store.saveTodos(dataDir, next);
  return true;
}

module.exports = {
  ApiError,
  BAD_REQUEST,
  NOT_FOUND,
  normalizeTitle,
  listTodos,
  createTodo,
  updateTodoTitle,
  toggleTodo,
  removeTodo,
};

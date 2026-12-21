'use strict';

/**
 * M2 待办数据 API（桩）
 *
 * 契约：
 *   C2 查询列表 -> todos: array
 *   C3 创建     -> todo: object（标题空白 -> 400）
 *   C4 改标题   -> todo: object（400 / 404）
 *   C5 切换状态 -> todo: object（404）
 *   C6 删除     -> removed: boolean（404）
 *
 * 后续任务（T-03）实现真实逻辑；当前仅提供可加载的空桩。
 */

/**
 * 返回记录列表（桩：空列表）。
 * @returns {Array<{id: string, title: string, done: boolean}>}
 */
function listTodos() {
  return [];
}

/**
 * 创建记录（桩：未实现）。
 * @param {string} title
 */
function createTodo(title) {
  void title;
  throw new Error('createTodo 尚未实现（T-03）');
}

/**
 * 更新标题（桩：未实现）。
 * @param {string} id
 * @param {string} title
 */
function updateTodoTitle(id, title) {
  void id;
  void title;
  throw new Error('updateTodoTitle 尚未实现（T-03）');
}

/**
 * 切换完成状态（桩：未实现）。
 * @param {string} id
 */
function toggleTodo(id) {
  void id;
  throw new Error('toggleTodo 尚未实现（T-03）');
}

/**
 * 删除记录（桩：未实现）。
 * @param {string} id
 */
function removeTodo(id) {
  void id;
  throw new Error('removeTodo 尚未实现（T-03）');
}

module.exports = {
  listTodos,
  createTodo,
  updateTodoTitle,
  toggleTodo,
  removeTodo,
};

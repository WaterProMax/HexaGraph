'use strict';

/**
 * 记录列表查询模块入口（M5 → C6）。
 *
 * 契约：queryRecords({ month, category_id, keyword }) → records
 *   month       YYYY-MM，按月份过滤（可选）
 *   category_id 分类编号（可选）
 *   keyword     备注关键字（可选）
 *
 * 当前为骨架实现：不做任何过滤，也不引用其它模块，统一返回空数组。
 * 后续任务在此文件内补齐真实过滤逻辑。
 */

/**
 * 查询记录列表（占位实现）。
 *
 * @param {{month?: string, category_id?: string, keyword?: string}} [query] 查询条件
 * @returns {Array<object>} 记录数组，骨架阶段恒为空数组
 */
function queryRecords(query) {
  void query;
  return [];
}

module.exports = {
  queryRecords
};
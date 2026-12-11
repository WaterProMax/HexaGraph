'use strict';

/**
 * 记录列表查询模块入口（M5 → C6，F-06）。
 *
 * 契约：queryRecords({ month, category_id, keyword }) → records
 *   month       YYYY-MM，按月份过滤（可选）
 *   category_id 分类编号（可选）
 *   keyword     备注关键字（可选）
 *
 * 行为约定：
 *   - 依次串联：按月份过滤（含日期倒序排序）→ 分类筛选 → 备注关键词搜索；
 *   - 返回三者交集，且始终按日期倒序（同日期按 id 倒序）；
 *   - 参数全部为空时返回全部记录（倒序）；
 *   - 任何条件组合无命中时返回空数组，且不抛错；
 *   - 不修改入参数组与记录对象，始终返回新数组。
 *
 * 依赖：
 *   filterByMonth(records, month)      月份过滤 + 日期倒序排序
 *   filterByCategory(records, id)      分类筛选（空条件原样返回入参）
 *   searchByKeyword(records, keyword)  备注关键词搜索（空关键词返回副本）
 */

const { filterByMonth } = require('./filterMonth.js');
const { filterByCategory } = require('./filterCategory.js');
const { searchByKeyword } = require('./searchKeyword.js');

/**
 * 查询记录列表。
 *
 * @param {Array<object>} records 记录数组
 * @param {{month?: string, category_id?: string, keyword?: string}} [query] 查询条件
 * @returns {Array<object>} 命中的记录（新数组，按日期倒序）
 */
function queryRecords(records, query) {
  const conditions = query && typeof query === 'object' ? query : {};
  const { month, category_id: categoryId, keyword } = conditions;

  // 1) 月份过滤 + 日期倒序排序（month 为空时返回全部记录并排序）
  const byMonth = filterByMonth(records, month);
  // 2) 分类筛选（category_id 为空时原样返回上一步结果）
  const byCategory = filterByCategory(byMonth, categoryId);
  // 3) 备注关键词搜索（keyword 为空时返回上一步结果的副本）
  return searchByKeyword(byCategory, keyword);
}

module.exports = {
  queryRecords
};
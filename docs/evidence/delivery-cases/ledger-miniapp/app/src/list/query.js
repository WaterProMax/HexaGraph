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
 * 数据来源：
 *   - 默认从数据层读取全部记录（src/storage/adapter.js 的 `records` 键，
 *     与 src/record-store.js 的存储布局一致）；
 *   - 若调用方显式传入第二个参数 records（数组），则以其为准，
 *     便于纯函数式测试与上层复用。
 *
 * 依赖：
 *   filterByMonth(records, month)      月份过滤 + 日期倒序排序
 *   filterByCategory(records, id)      分类筛选（空条件原样返回入参）
 *   searchByKeyword(records, keyword)  备注关键词搜索（空关键词返回副本）
 */

const adapter = require('../storage/adapter.js');
const { filterByMonth } = require('./filterMonth.js');
const { filterByCategory } = require('./filterCategory.js');
const { searchByKeyword } = require('./searchKeyword.js');

/** 记录集合在存储适配器中的业务键名（与 record-store.js 保持一致） */
const RECORDS_KEY = 'records';

/**
 * 从数据层读取全部记录。
 *
 * 适配器在小程序运行时同步返回数组，在 Node 回退实现下返回 Promise；
 * 两种形态都归一为数组，读取失败或无数据时返回空数组（入口不抛错）。
 *
 * @returns {Array<object>|Promise<Array<object>>}
 */
function loadAllRecords() {
  let stored;
  try {
    stored = adapter.getItem(RECORDS_KEY);
  } catch (err) {
    return [];
  }

  if (stored && typeof stored.then === 'function') {
    return stored.then(
      (value) => (Array.isArray(value) ? value.slice() : []),
      () => []
    );
  }
  return Array.isArray(stored) ? stored.slice() : [];
}

/**
 * 对给定记录数组执行组合查询（纯函数）。
 *
 * @param {Array<object>} records 记录数组
 * @param {{month?: string, category_id?: string, keyword?: string}} conditions 查询条件
 * @returns {Array<object>} 命中的记录（新数组，按日期倒序）
 */
function applyQuery(records, conditions) {
  const { month, category_id: categoryId, keyword } = conditions;

  // 1) 月份过滤 + 日期倒序排序（month 为空时返回全部记录并排序）
  const byMonth = filterByMonth(records, month);
  // 2) 分类筛选（category_id 为空时原样返回上一步结果）
  const byCategory = filterByCategory(byMonth, categoryId);
  // 3) 备注关键词搜索（keyword 为空时返回上一步结果的副本）
  return searchByKeyword(byCategory, keyword);
}

/**
 * 查询记录列表。
 *
 * 用法一（C6 契约）：queryRecords({ month, category_id, keyword })
 * 用法二（纯函数）：queryRecords({ month, category_id, keyword }, records)
 *
 * 数据层同步可用时直接返回数组；数据层异步时返回 Promise<数组>。
 *
 * @param {{month?: string, category_id?: string, keyword?: string}} [query] 查询条件
 * @param {Array<object>} [records] 可选：显式提供的记录数组
 * @returns {Array<object>|Promise<Array<object>>} 命中的记录（新数组，按日期倒序）
 */
function queryRecords(query, records) {
  const conditions = query && typeof query === 'object' ? query : {};

  if (Array.isArray(records)) {
    return applyQuery(records, conditions);
  }

  const source = loadAllRecords();
  if (source && typeof source.then === 'function') {
    return source.then((list) => applyQuery(list, conditions));
  }
  return applyQuery(source, conditions);
}

module.exports = {
  queryRecords,
  RECORDS_KEY
};
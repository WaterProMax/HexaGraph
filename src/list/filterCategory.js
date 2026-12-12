'use strict';

/**
 * 按分类筛选记录（F-06 / M5 / C6）。
 *
 * 契约：
 *   filterByCategory(records, category_id)
 *     - category_id 为空（undefined / null / 空字符串 / 纯空白字符串）时，原样返回入参 records；
 *     - category_id 非空时，返回且仅返回 category_id 字段与之相等的记录（新数组）；
 *     - 字段名与 D1 记录模型一致：记录使用 `category_id`（见 src/record.js）；
 *     - 不修改入参数组与记录对象，保持入参原有顺序；
 *     - 入参不是数组时返回空数组。
 *
 * 本模块只负责分类维度，不涉及月份与关键词过滤。
 */

/**
 * 判断分类条件是否为空。
 *
 * @param {*} categoryId
 * @returns {boolean}
 */
function isEmptyCategory(categoryId) {
  if (categoryId === undefined || categoryId === null) return true;
  if (typeof categoryId === 'string') return categoryId.trim() === '';
  return false;
}

/**
 * 按分类筛选记录。
 *
 * @param {Array<object>} records 记录数组
 * @param {string} [categoryId] 分类编号；为空时原样返回入参
 * @returns {Array<object>}
 */
function filterByCategory(records, categoryId) {
  if (isEmptyCategory(categoryId)) {
    return records;
  }
  if (!Array.isArray(records)) return [];

  const matched = [];
  for (const record of records) {
    if (!record || typeof record !== 'object') continue;
    if (record.category_id === categoryId) {
      matched.push(record);
    }
  }
  return matched;
}

module.exports = { filterByCategory, isEmptyCategory };
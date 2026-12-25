'use strict';

/**
 * 各支出分类金额汇总（F-05 / N-03）。
 *
 * 契约：
 *   breakdownByCategory(records) -> Array<{ category_id: string, amount_cents: number }>
 *
 * 规则：
 *   - 只统计 type === 'expense' 的记录，收入记录一律忽略；
 *   - 按 category_id 聚合，金额全部为整数分累加，结果与逐笔分位相加完全一致；
 *   - 不含金额为 0 的分类（支出金额恒为正，聚合后不会出现 0，仍显式过滤）；
 *   - 跳过非法记录（非对象、type 非 expense、amount_cents 非正整数分、category_id 非非空字符串）；
 *   - 空数组 / 非数组入参 / 只含收入记录时返回空数组；
 *   - 不修改入参数组与记录对象。
 *
 * 完成定义：所有分类金额之和在分位等于支出合计（与 totals().expense_total_cents 一致）。
 */

const EXPENSE = 'expense';

/**
 * 判断金额是否为合法的正整数分。
 *
 * @param {*} value
 * @returns {boolean}
 */
function isValidAmountCents(value) {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0;
}

/**
 * 判断分类编号是否为非空字符串。
 *
 * @param {*} value
 * @returns {boolean}
 */
function isValidCategoryId(value) {
  return typeof value === 'string' && value.trim() !== '';
}

/**
 * 按分类汇总支出金额（整数分）。
 *
 * @param {Array<object>} records 记录数组
 * @returns {Array<{category_id: string, amount_cents: number}>}
 */
function breakdownByCategory(records) {
  /** @type {Map<string, number>} */
  const buckets = new Map();

  if (Array.isArray(records)) {
    for (const record of records) {
      if (!record || typeof record !== 'object') continue;
      if (record.type !== EXPENSE) continue;
      if (!isValidAmountCents(record.amount_cents)) continue;
      if (!isValidCategoryId(record.category_id)) continue;

      const categoryId = record.category_id;
      const prev = buckets.get(categoryId) || 0;
      const next = prev + record.amount_cents;
      if (!Number.isSafeInteger(next)) {
        throw new RangeError('分类合计超出安全整数范围');
      }
      buckets.set(categoryId, next);
    }
  }

  const result = [];
  for (const [categoryId, amountCents] of buckets) {
    if (amountCents === 0) continue;
    result.push({ category_id: categoryId, amount_cents: amountCents });
  }
  return result;
}

module.exports = { breakdownByCategory };
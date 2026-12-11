'use strict';

/**
 * C5 月度概览接口（F-04 / F-05 / N-03 / N-04）。
 *
 * 契约：
 *   monthlyOverview(month, records) -> {
 *     month: string,                       // 回显所选月份键 YYYY-MM
 *     expense_total_cents: number,         // 支出合计（整数分）
 *     income_total_cents: number,          // 收入合计（整数分）
 *     balance_cents: number,               // 结余 = 收入 − 支出（整数分）
 *     category_breakdown: Array<{          // 各支出分类金额与整数百分比占比
 *       category_id: string,
 *       amount_cents: number,
 *       percent: number
 *     }>
 *   }
 *
 * 实现只做纯计算：内部依次调用
 *   - filterByMonth        按月过滤记录（补记到往月的记录只计入往月）
 *   - totals               支出合计 / 收入合计 / 结余
 *   - breakdownByCategory  按分类汇总支出金额
 *   - breakdownPercents    为分类金额补充整数百分比
 *
 * 不写页面、不读存储、不修改入参。
 *
 * 完成定义：单次调用即可产出完整 C5 结构，且分类金额之和等于 expense_total_cents。
 * 为保证该恒等式，分类汇总与支出合计使用同一套“可计入支出”的判定：
 * 只有 type === 'expense'、amount_cents 为正整数分、category_id 为非空字符串的记录
 * 才同时进入支出合计与分类明细；其余记录（含缺分类的支出）一律跳过，
 * 避免出现“合计含该笔、分类明细不含该笔”的不一致。
 */

const { filterByMonth, isValidMonthKey } = require('./month.js');
const { totals } = require('./totals.js');
const { breakdownByCategory } = require('./category_breakdown.js');
const { breakdownPercents } = require('./percentage.js');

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
 * 判断记录是否可计入支出合计与分类明细。
 *
 * @param {*} record
 * @returns {boolean}
 */
function isCountableExpense(record) {
  if (!record || typeof record !== 'object') return false;
  if (record.type !== EXPENSE) return false;
  if (!isValidAmountCents(record.amount_cents)) return false;
  return isValidCategoryId(record.category_id);
}

/**
 * 生成某月的完整概览（C5）。
 *
 * @param {string} month 月份键 YYYY-MM
 * @param {Array<object>} records 全部记录（可跨月）
 * @returns {{
 *   month: string,
 *   expense_total_cents: number,
 *   income_total_cents: number,
 *   balance_cents: number,
 *   category_breakdown: Array<{category_id: string, amount_cents: number, percent: number}>
 * }}
 */
function monthlyOverview(month, records) {
  const monthKey = isValidMonthKey(month) ? month : '';
  const monthRecords = filterByMonth(records, monthKey);

  // 支出合计与分类明细共用同一过滤口径，保证“分类金额之和 === 支出合计”
  const countableExpenses = monthRecords.filter(isCountableExpense);

  const { income_total_cents } = totals(monthRecords);

  let expenseTotal = 0;
  for (const record of countableExpenses) {
    expenseTotal += record.amount_cents;
  }
  if (!Number.isSafeInteger(expenseTotal)) {
    throw new RangeError('支出合计超出安全整数范围');
  }

  const items = breakdownByCategory(countableExpenses);
  const categoryBreakdown = breakdownPercents(items, expenseTotal);

  return {
    month: monthKey,
    expense_total_cents: expenseTotal,
    income_total_cents,
    balance_cents: income_total_cents - expenseTotal,
    category_breakdown: categoryBreakdown
  };
}

module.exports = { monthlyOverview };
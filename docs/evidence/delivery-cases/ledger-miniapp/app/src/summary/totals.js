'use strict';

/**
 * 概览合计（F-04 / F-05）：支出合计、收入合计与结余。
 *
 * 契约：
 *   totals(records) -> {
 *     expense_total_cents: number,  // 只累加 type === 'expense' 的记录
 *     income_total_cents: number,   // 只累加 type === 'income' 的记录
 *     balance_cents: number         // 收入 − 支出
 *   }
 *
 * 规则：
 *   - 收入独立累加，绝不冲减支出；支出合计只反映支出记录；
 *   - 全部为整数分运算（整数累加），结果与逐笔分位相加完全一致；
 *   - 空数组 / 非数组入参返回三项均为 0；
 *   - 跳过非法记录（非对象、type 非 expense/income、amount_cents 非正整数分）；
 *   - 不修改入参数组与记录对象。
 */

const EXPENSE = 'expense';
const INCOME = 'income';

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
 * 计算支出合计、收入合计与结余（全部为整数分）。
 *
 * @param {Array<object>} records 记录数组
 * @returns {{expense_total_cents: number, income_total_cents: number, balance_cents: number}}
 */
function totals(records) {
  let expenseTotal = 0;
  let incomeTotal = 0;

  if (Array.isArray(records)) {
    for (const record of records) {
      if (!record || typeof record !== 'object') continue;
      if (!isValidAmountCents(record.amount_cents)) continue;

      if (record.type === EXPENSE) {
        expenseTotal += record.amount_cents;
      } else if (record.type === INCOME) {
        incomeTotal += record.amount_cents;
      }
    }
  }

  const balance = incomeTotal - expenseTotal;

  return {
    expense_total_cents: expenseTotal === 0 ? 0 : expenseTotal,
    income_total_cents: incomeTotal === 0 ? 0 : incomeTotal,
    balance_cents: balance === 0 ? 0 : balance
  };
}

module.exports = { totals };
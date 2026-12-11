'use strict';

/**
 * 列表行视图映射（M5 → F-06 / F-08 / C6）。
 *
 * 契约：toRowView(record, categoryName) → 列表展示行
 *   {
 *     id: string,            // 记录 id（原样透出，便于列表 key 与跳转详情）
 *     amount: string,        // 金额两位小数字符串（由分转换，不含符号），如 '35.00'
 *     amountText: string,    // 带收支符号的金额文本：支出 '−35.00'、收入 '+35.00'
 *     sign: string,          // 收支符号：支出 '−'（U+2212）、收入 '+'
 *     type: 'expense'|'income',
 *     categoryName: string,  // 分类名称（原样透出）
 *     date: string,          // 日期 YYYY-MM-DD（原样透出）
 *     note: string           // 备注；空备注（含仅空白）展示为空串
 *   }
 *
 * 行为约定：
 *   - 金额以“分”为整数存储（N-03），展示时统一两位小数，不做浮点运算；
 *   - 收支除颜色外同时带符号（N-08，可访问性）：支出用减号 '−'（U+2212），收入用 '+'；
 *   - 日期与分类名称原样透出，不做格式化或改写；
 *   - 空备注（undefined / null / 空串 / 纯空白）统一展示为空串；
 *   - 不修改入参记录对象，始终返回新对象。
 */

const { formatYuan } = require('../money.js');

/** 支出符号：减号 U+2212（视觉上比连字符更清晰，且可被读屏朗读） */
const EXPENSE_SIGN = '\u2212';

/** 收入符号 */
const INCOME_SIGN = '+';

/**
 * 把整数分格式化为两位小数字符串（不含符号）。
 *
 * @param {number} cents 整数分
 * @returns {string} 如 '35.00'
 */
function formatAmount(cents) {
  if (typeof cents !== 'number' || !Number.isSafeInteger(cents)) {
    throw new TypeError('toRowView 需要整数分金额');
  }
  // 记录金额恒为正数；若传入负数，符号由收支类型决定，这里取绝对值展示
  return formatYuan(Math.abs(cents));
}

/**
 * 归一化备注：空备注（含仅空白）展示为空串。
 *
 * @param {*} note
 * @returns {string}
 */
function normalizeNote(note) {
  if (typeof note !== 'string') return '';
  return note.trim() === '' ? '' : note;
}

/**
 * 把一条 D1 记录映射为列表展示行。
 *
 * @param {object} record D1 记录 { id, date, type, amount_cents, category_id, note }
 * @param {string} categoryName 分类名称
 * @returns {{id: string, amount: string, amountText: string, sign: string,
 *            type: string, categoryName: string, date: string, note: string}}
 */
function toRowView(record, categoryName) {
  if (record === null || typeof record !== 'object' || Array.isArray(record)) {
    throw new TypeError('toRowView 需要记录对象');
  }

  const type = record.type;
  const sign = type === 'income' ? INCOME_SIGN : EXPENSE_SIGN;
  const amount = formatAmount(record.amount_cents);

  return {
    id: record.id,
    amount,
    amountText: sign + amount,
    sign,
    type,
    categoryName: typeof categoryName === 'string' ? categoryName : '',
    date: record.date,
    note: normalizeNote(record.note)
  };
}

module.exports = { toRowView, EXPENSE_SIGN, INCOME_SIGN };
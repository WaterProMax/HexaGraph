'use strict';

/**
 * 存储层 → 月度概览的对接层（F-05 / C1 / C5）。
 *
 * 契约：
 *   overviewFromStorage(storage, month) -> Promise<{
 *     month: string,
 *     expense_total_cents: number,
 *     income_total_cents: number,
 *     balance_cents: number,
 *     category_breakdown: Array<{category_id: string, amount_cents: number, percent: number}>
 *   }>
 *
 * 设计要点：
 *   - storage 以入参注入，只依赖 C1 仓储层的查询能力（queryRecords），
 *     不直接引用任何具体存储文件路径，便于替换实现（真实仓储 / 内存 fake）。
 *   - 取到记录后交给 C5 的 monthlyOverview 做纯计算，本模块不做任何汇总逻辑。
 *   - 任何异常（查询抛错、返回结构异常、计算抛错）都归一为空概览：
 *     三项合计为 0、分类为空数组，绝不向页面抛出异常。
 *
 * 兼容的 storage 形态（按顺序尝试）：
 *   1. storage.queryRecords({ month })  → { success, records } 或记录数组
 *   2. storage.query({ month })         → 同上
 *   3. storage.list({ month })          → 同上
 *   4. storage.getAll() / storage.list() → 记录数组（由 monthlyOverview 按月过滤）
 *   5. storage 本身是函数              → 调用后取返回值
 *   6. storage 本身是记录数组          → 直接使用
 */

const { monthlyOverview } = require('./index.js');
const { isValidMonthKey } = require('./month.js');

/** 空概览的月份回显：非法月份时为空字符串 */
const EMPTY_MONTH = '';

/**
 * 构造空概览（三项合计为 0，分类为空数组）。
 *
 * @param {string} [month] 月份键；非法时回显空字符串
 * @returns {{
 *   month: string,
 *   expense_total_cents: number,
 *   income_total_cents: number,
 *   balance_cents: number,
 *   category_breakdown: Array<object>
 * }}
 */
function emptyOverview(month) {
  return {
    month: isValidMonthKey(month) ? month : EMPTY_MONTH,
    expense_total_cents: 0,
    income_total_cents: 0,
    balance_cents: 0,
    category_breakdown: []
  };
}

/**
 * 从仓储层返回值中提取记录数组。
 *
 * 支持三种形态：
 *   - 记录数组本身
 *   - { success: true, records: [...] }
 *   - { records: [...] }
 * 其余形态（含 success: false）一律视为“没有记录”。
 *
 * @param {*} payload
 * @returns {Array<object>}
 */
function extractRecords(payload) {
  if (Array.isArray(payload)) return payload;
  if (payload && typeof payload === 'object') {
    if (payload.success === false) return [];
    if (Array.isArray(payload.records)) return payload.records;
  }
  return [];
}

/**
 * 通过注入的 storage 取记录。
 *
 * 优先使用带月份条件的查询能力；若仓储层只提供全量读取，则取全量后
 * 交给 monthlyOverview 按月过滤（结果一致）。
 *
 * @param {*} storage 仓储层实现
 * @param {string} month 月份键 YYYY-MM
 * @returns {Promise<Array<object>>}
 */
async function loadRecords(storage, month) {
  if (Array.isArray(storage)) return storage;
  if (typeof storage === 'function') {
    return extractRecords(await storage(month));
  }
  if (!storage || typeof storage !== 'object') return [];

  const query = { month };

  if (typeof storage.queryRecords === 'function') {
    return extractRecords(await storage.queryRecords(query));
  }
  if (typeof storage.query === 'function') {
    return extractRecords(await storage.query(query));
  }
  if (typeof storage.list === 'function') {
    return extractRecords(await storage.list(query));
  }
  if (typeof storage.getAll === 'function') {
    return extractRecords(await storage.getAll());
  }

  return [];
}

/**
 * 从存储层读取记录并生成某月概览。
 *
 * 任何异常都不会向外抛出，而是返回空概览，避免页面级崩溃。
 *
 * @param {*} storage 仓储层实现（C1），以入参注入
 * @param {string} month 月份键 YYYY-MM
 * @returns {Promise<{
 *   month: string,
 *   expense_total_cents: number,
 *   income_total_cents: number,
 *   balance_cents: number,
 *   category_breakdown: Array<{category_id: string, amount_cents: number, percent: number}>
 * }>}
 */
async function overviewFromStorage(storage, month) {
  try {
    const records = await loadRecords(storage, month);
    return monthlyOverview(month, records);
  } catch (err) {
    return emptyOverview(month);
  }
}

module.exports = { overviewFromStorage, emptyOverview };
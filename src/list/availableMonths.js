'use strict';

/**
 * 月份切换控件的数据源：从记录中提取可选月份列表（F-06 / M5 / C6）。
 *
 * 契约：
 *   listMonths(records) → string[]
 *     从每条记录的 date（YYYY-MM-DD）中提取 YYYY-MM；
 *     去重后按倒序（最新月份在前）返回，跨年排序正确（按字符串字典序即时间序）。
 *
 * 行为约定：
 *   - 始终返回新数组，元素为月份键字符串；
 *   - 不修改入参数组，也不修改任何记录对象；
 *   - 入参不是数组时返回空数组；
 *   - 无记录（或没有任何可用记录）时返回空数组；
 *   - 跳过非法记录（非对象、日期非法）——它们无法提供可信的月份；
 *   - 本模块只产出月份清单，不涉及筛选与搜索。
 */

/** 日期格式 YYYY-MM-DD */
const DATE_PATTERN = /^(\d{4})-(\d{2})-(\d{2})$/;

/**
 * 校验是否为真实日历日期（YYYY-MM-DD，支持闰日，拒绝 2023-02-29 之类）。
 *
 * @param {*} value
 * @returns {boolean}
 */
function isValidDate(value) {
  if (typeof value !== 'string') return false;
  const match = DATE_PATTERN.exec(value);
  if (!match) return false;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  if (month < 1 || month > 12) return false;
  if (day < 1 || day > 31) return false;
  const date = new Date(Date.UTC(year, month - 1, day));
  return (
    date.getUTCFullYear() === year &&
    date.getUTCMonth() === month - 1 &&
    date.getUTCDate() === day
  );
}

/**
 * 从记录中提取可选月份列表（去重、倒序）。
 *
 * @param {Array<object>} records 记录数组
 * @returns {string[]} 月份键数组 YYYY-MM，最新在前
 */
function listMonths(records) {
  if (!Array.isArray(records)) return [];

  const seen = new Set();
  for (const record of records) {
    if (!record || typeof record !== 'object' || Array.isArray(record)) continue;
    if (!isValidDate(record.date)) continue;
    seen.add(record.date.slice(0, 7));
  }

  // YYYY-MM 定长且零填充，字典序即时间序；倒序得到最新月份在前
  return Array.from(seen).sort((a, b) => (a < b ? 1 : a > b ? -1 : 0));
}

module.exports = { listMonths };
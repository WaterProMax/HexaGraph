'use strict';

/**
 * 列表按月过滤 + 日期倒序排序（F-06 / M5 / C6）。
 *
 * 契约：
 *   filterByMonth(records, month) → records
 *     month  YYYY-MM；为空（undefined / null / ''）时返回全部记录
 *     结果按日期倒序（YYYY-MM-DD 字典序即时间序）；
 *     同日期按记录编号（id）倒序，保证排序稳定、结果可复现。
 *
 * 行为约定：
 *   - 始终返回新数组，元素仍是原记录对象引用（只读使用，不复制也不修改）；
 *   - 不修改入参数组，也不修改任何记录对象；
 *   - 入参不是数组时返回空数组；
 *   - month 非空但不是合法 YYYY-MM 时返回空数组（不静默退化为“全部”）；
 *   - 跳过非法记录（非对象、日期非法、id 非字符串）——它们无法参与稳定排序；
 *   - 本模块只做月份过滤与排序，不涉及分类筛选与关键词。
 */

/** 月份键格式 YYYY-MM */
const MONTH_KEY_PATTERN = /^(\d{4})-(\d{2})$/;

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
 * 校验月份键是否为合法的 YYYY-MM（月份 01–12）。
 *
 * @param {*} value
 * @returns {boolean}
 */
function isValidMonthKey(value) {
  if (typeof value !== 'string') return false;
  const match = MONTH_KEY_PATTERN.exec(value);
  if (!match) return false;
  const month = Number(match[2]);
  return month >= 1 && month <= 12;
}

/**
 * 判断 month 是否表示“不按月过滤”。
 *
 * @param {*} month
 * @returns {boolean}
 */
function isMonthEmpty(month) {
  return month === undefined || month === null || month === '';
}

/**
 * 记录是否可用于过滤与排序：必须是对象、日期合法、id 为非空字符串。
 *
 * @param {*} record
 * @returns {boolean}
 */
function isSortableRecord(record) {
  if (!record || typeof record !== 'object' || Array.isArray(record)) return false;
  if (!isValidDate(record.date)) return false;
  return typeof record.id === 'string' && record.id !== '';
}

/**
 * 按月份过滤记录，并按日期倒序（同日期按 id 倒序）排序。
 *
 * @param {Array<object>} records 记录数组
 * @param {string} [month] 月份键 YYYY-MM；为空时返回全部记录
 * @returns {Array<object>} 新数组
 */
function filterByMonth(records, month) {
  if (!Array.isArray(records)) return [];

  const filterAll = isMonthEmpty(month);
  if (!filterAll && !isValidMonthKey(month)) return [];

  const matched = [];
  for (const record of records) {
    if (!isSortableRecord(record)) continue;
    if (!filterAll && record.date.slice(0, 7) !== month) continue;
    matched.push(record);
  }

  matched.sort((a, b) => {
    if (a.date !== b.date) {
      // 日期倒序：较晚的日期排在前面
      return a.date < b.date ? 1 : -1;
    }
    // 同日期按 id 倒序，保证稳定且可复现
    if (a.id === b.id) return 0;
    return a.id < b.id ? 1 : -1;
  });

  return matched;
}

module.exports = { filterByMonth, isValidMonthKey };
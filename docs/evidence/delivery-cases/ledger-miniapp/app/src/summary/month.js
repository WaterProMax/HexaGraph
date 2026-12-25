'use strict';

/**
 * 月份键推导与按月过滤记录（F-03 / F-05）。
 *
 * 月份键（month key）统一为 `YYYY-MM` 字符串，由记录日期 `YYYY-MM-DD` 的前 7 位推导。
 * 记录归入“所选日期所在月份”，因此补记到往月的记录只出现在往月的过滤结果中，
 * 不会因为“录入时间”而落到当月。
 *
 * 契约：
 *   toMonthKey(dateStr)            '2024-05-15' → '2024-05'；非法输入返回 null
 *   filterByMonth(records, month)  返回该月记录的新数组；不改动入参（数组与元素均不修改）
 *
 * 跨年边界：'2024-12-31' → '2024-12'，'2025-01-01' → '2025-01'，两者互不相等，
 * 因此 12 月记录不会出现在次年 1 月的过滤结果中。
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
 * 由日期字符串推导月份键。
 *
 * @param {string} dateStr YYYY-MM-DD
 * @returns {string|null} YYYY-MM；输入非法时返回 null
 */
function toMonthKey(dateStr) {
  if (!isValidDate(dateStr)) return null;
  return dateStr.slice(0, 7);
}

/**
 * 过滤出指定月份的记录。
 *
 * - 只返回 date 落在 month 对应月份的记录；
 * - 返回新数组，元素仍是原记录对象引用（只读使用，不复制也不修改）；
 * - 不修改入参数组，也不修改任何记录对象；
 * - 入参不是数组时返回空数组；month 非法时返回空数组；
 * - 保持入参原有顺序。
 *
 * @param {Array<object>} records 记录数组
 * @param {string} month 月份键 YYYY-MM
 * @returns {Array<object>}
 */
function filterByMonth(records, month) {
  if (!Array.isArray(records)) return [];
  if (!isValidMonthKey(month)) return [];

  const matched = [];
  for (const record of records) {
    if (!record || typeof record !== 'object') continue;
    if (toMonthKey(record.date) === month) {
      matched.push(record);
    }
  }
  return matched;
}

module.exports = { toMonthKey, filterByMonth, isValidMonthKey };
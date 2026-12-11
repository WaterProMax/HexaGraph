'use strict';

/**
 * 记账日期工具（F-03）：默认今天，可回选过去任意日期，并归入所选月份。
 *
 * 约定：
 *   - 日期一律使用本地日历的 YYYY-MM-DD 字符串，不使用 UTC 换算，
 *     避免跨时区导致“今天”偏移一天。
 *   - 月份一律使用 YYYY-MM 字符串。
 *   - 未来日期（晚于今天）一律拒绝。
 *
 * 对外接口：
 *   today(now?)            → 'YYYY-MM-DD'，默认今天
 *   initDate(now?)         → { date, month }，初始化默认值（今天及其所属月份）
 *   setDate(input, now?)   → { date, month } | { error, field, message? }
 *   monthOf(date)          → 'YYYY-MM'（date 为合法 YYYY-MM-DD 时）
 *   isValidDate(value)     → boolean
 *   isFutureDate(value, now?) → boolean
 *   ERROR_CODES            → { INVALID_DATE, FUTURE_DATE }
 *
 * now 参数用于测试注入“当前时间”，可传 Date 或毫秒时间戳；省略时取真实当前时间。
 */

const ERROR_CODES = {
  INVALID_DATE: 'invalid_date',
  FUTURE_DATE: 'future_date'
};

/**
 * 把 now 参数规范化为 Date。
 *
 * @param {Date|number|undefined} now
 * @returns {Date}
 */
function resolveNow(now) {
  if (now === undefined || now === null) return new Date();
  if (now instanceof Date) {
    if (Number.isNaN(now.getTime())) {
      throw new TypeError('now 必须是合法时间');
    }
    return now;
  }
  if (typeof now === 'number' && Number.isFinite(now)) {
    return new Date(now);
  }
  throw new TypeError('now 必须是 Date 或毫秒时间戳');
}

/**
 * 两位补零。
 *
 * @param {number} value
 * @returns {string}
 */
function pad2(value) {
  return String(value).padStart(2, '0');
}

/**
 * 把本地日历的年月日格式化为 YYYY-MM-DD。
 *
 * @param {Date} date
 * @returns {string}
 */
function formatDate(date) {
  return (
    String(date.getFullYear()).padStart(4, '0') +
    '-' +
    pad2(date.getMonth() + 1) +
    '-' +
    pad2(date.getDate())
  );
}

/**
 * 返回今天日期（本地日历）YYYY-MM-DD。
 *
 * @param {Date|number} [now] 可注入的当前时间
 * @returns {string}
 */
function today(now) {
  return formatDate(resolveNow(now));
}

/**
 * 校验是否为真实日历的 YYYY-MM-DD（支持闰日，拒绝 2024-02-30 之类）。
 *
 * @param {*} value
 * @returns {boolean}
 */
function isValidDate(value) {
  if (typeof value !== 'string') return false;
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!match) return false;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  if (month < 1 || month > 12) return false;
  if (day < 1 || day > 31) return false;
  const probe = new Date(year, month - 1, day);
  return (
    probe.getFullYear() === year &&
    probe.getMonth() === month - 1 &&
    probe.getDate() === day
  );
}

/**
 * 取日期所属月份 YYYY-MM；非法日期返回 null。
 *
 * @param {string} date
 * @returns {string|null}
 */
function monthOf(date) {
  if (!isValidDate(date)) return null;
  return date.slice(0, 7);
}

/**
 * 判断日期是否晚于今天（未来日期）。
 * 非法日期返回 false（由 isValidDate 单独判定）。
 *
 * @param {string} date
 * @param {Date|number} [now]
 * @returns {boolean}
 */
function isFutureDate(date, now) {
  if (!isValidDate(date)) return false;
  return date > today(now);
}

/**
 * 初始化记账日期：默认今天，并给出所属月份。
 *
 * @param {Date|number} [now]
 * @returns {{date: string, month: string}}
 */
function initDate(now) {
  const date = today(now);
  return { date, month: monthOf(date) };
}

/**
 * 设置记账日期：接受过去任意日期（含今天），返回其所属月份 YYYY-MM。
 * 未来日期拒绝；非法日期拒绝。
 *
 * @param {string} input YYYY-MM-DD
 * @param {Date|number} [now]
 * @returns {{date: string, month: string} | {error: string, field: string, message?: string}}
 */
function setDate(input, now) {
  if (!isValidDate(input)) {
    return {
      error: ERROR_CODES.INVALID_DATE,
      field: 'date',
      message: '日期必须是合法的 YYYY-MM-DD'
    };
  }
  if (isFutureDate(input, now)) {
    return {
      error: ERROR_CODES.FUTURE_DATE,
      field: 'date',
      message: '不能选择未来日期'
    };
  }
  return { date: input, month: monthOf(input) };
}

module.exports = {
  today,
  initDate,
  setDate,
  monthOf,
  isValidDate,
  isFutureDate,
  ERROR_CODES
};
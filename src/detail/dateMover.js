'use strict';

/**
 * 修改日期后的月份归属迁移（F-07 / F-03 / M6 / C7）。
 *
 * 提供 moveDate(recordId, newDate)：
 *   1. 校验 newDate 为合法的 YYYY-MM-DD（真实日历日期，支持闰日）；
 *   2. 按记录编号读取当前记录（存储层 C1，src/record-store.js）；
 *   3. 只更新该记录的 date 字段并落盘；
 *   4. 返回更新后的记录与新旧月份。
 *
 * 语义保证：
 *   - 记录编号（id）不变，不产生副本，记录总数不增加；
 *   - 按月份查询（queryRecords({ month })）时，该笔只归属新日期所在月份，
 *     原月份不再命中（月份归属完全由 date 字段推导，不存在冗余的月份字段）；
 *   - 除 date 外的字段（type / amount_cents / category_id / note）保持原值。
 *
 * 返回契约：
 *   成功 → { success: true, updated: true, record: {...}, from_month: 'YYYY-MM', to_month: 'YYYY-MM' }
 *   日期非法 → { success: false, updated: false, error: 'invalid_date', field: 'date' }
 *   编号非法 → { success: false, updated: false, error: 'invalid_id', field: 'id' }
 *   记录不存在 → { success: false, updated: false, error: 'record_not_found', field: 'id' }
 *   写入失败 → { success: false, updated: false, error: 'storage_write_failed' }
 *
 * 说明：
 *   - 本模块只读写本地存储，不发起任何网络请求；
 *   - 校验失败时不写存储，存储中数据保持原值。
 */

const store = require('../record-store.js');

/** 错误码 */
const ERROR_CODES = {
  INVALID_DATE: 'invalid_date',
  INVALID_ID: 'invalid_id',
  RECORD_NOT_FOUND: 'record_not_found',
  STORAGE_WRITE_FAILED: 'storage_write_failed'
};

/** 日期格式 YYYY-MM-DD */
const DATE_PATTERN = /^(\d{4})-(\d{2})-(\d{2})$/;

/**
 * 构造失败结果。
 *
 * @param {string} code 错误码
 * @param {string} [field] 出错字段
 * @param {string} [message] 人类可读说明
 * @returns {{success: false, updated: false, error: string, field?: string, message?: string}}
 */
function fail(code, field, message) {
  const result = { success: false, updated: false, error: code };
  if (field !== undefined) result.field = field;
  if (message) result.message = message;
  return result;
}

/**
 * 校验日期是否为真实日历的 YYYY-MM-DD（支持闰日，拒绝无效日期）。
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
 * 取日期所属月份（YYYY-MM）。
 *
 * @param {string} date YYYY-MM-DD
 * @returns {string} YYYY-MM
 */
function monthOf(date) {
  return typeof date === 'string' ? date.slice(0, 7) : '';
}

/**
 * 将存储层记录归一为详情视图（只保留约定字段，金额保持分整数）。
 *
 * @param {object} record 存储层记录
 * @returns {{id: string, date: string, type: string, amount_cents: number, category_id: string, note: string}}
 */
function toDetail(record) {
  return {
    id: record.id,
    date: record.date,
    type: record.type,
    amount_cents: record.amount_cents,
    category_id: record.category_id,
    note: typeof record.note === 'string' ? record.note : ''
  };
}

/**
 * 按编号读取当前记录。
 *
 * @param {string} recordId
 * @returns {Promise<{ok: true, record: object} | {ok: false, result: object}>}
 */
async function readCurrent(recordId) {
  let result;
  try {
    result = await store.queryRecords();
  } catch (err) {
    return { ok: false, result: fail(ERROR_CODES.STORAGE_WRITE_FAILED, undefined, '读取存储失败') };
  }

  if (!result || result.success !== true || !Array.isArray(result.records)) {
    const code = result && typeof result.error === 'string'
      ? result.error
      : ERROR_CODES.STORAGE_WRITE_FAILED;
    return {
      ok: false,
      result: fail(code, result && result.field, result && result.message)
    };
  }

  const found = result.records.find((item) => item && item.id === recordId);
  if (!found) {
    return { ok: false, result: fail(ERROR_CODES.RECORD_NOT_FOUND, 'id', '记录不存在') };
  }

  return { ok: true, record: found };
}

/**
 * 修改单笔记录的日期，使其月份归属迁移到新日期所在月份。
 *
 * @param {string} recordId 记录编号
 * @param {string} newDate 新日期，格式 YYYY-MM-DD
 * @returns {Promise<{success: true, updated: true, record: object, from_month: string, to_month: string}
 *          | {success: false, updated: false, error: string, field?: string, message?: string}>}
 */
async function moveDate(recordId, newDate) {
  if (typeof recordId !== 'string' || recordId.trim() === '') {
    return fail(ERROR_CODES.INVALID_ID, 'id', '记录编号必须是非空字符串');
  }
  if (!isValidDate(newDate)) {
    return fail(ERROR_CODES.INVALID_DATE, 'date', '日期必须是合法的 YYYY-MM-DD');
  }

  const current = await readCurrent(recordId);
  if (!current.ok) {
    return current.result;
  }

  const fromMonth = monthOf(current.record.date);

  // 只改 date，其余字段原样保留；id 不变，不新增记录
  let result;
  try {
    result = await store.updateRecord(recordId, { date: newDate });
  } catch (err) {
    return fail(ERROR_CODES.STORAGE_WRITE_FAILED, undefined, '写入存储失败');
  }

  if (!result || result.success !== true) {
    const code = result && typeof result.error === 'string'
      ? result.error
      : ERROR_CODES.STORAGE_WRITE_FAILED;
    return fail(code, result && result.field, result && result.message);
  }

  const updated = toDetail(result.updated);
  return {
    success: true,
    updated: true,
    record: updated,
    from_month: fromMonth,
    to_month: monthOf(updated.date)
  };
}

module.exports = { moveDate, isValidDate, ERROR_CODES };
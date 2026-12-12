'use strict';

/**
 * 单笔详情数据加载（F-07 / M6）。
 *
 * 通过存储层（C1，src/record-store.js）按记录编号读取单笔记录，
 * 返回详情页所需的展示数据：日期、收支类型、金额（分整数）、分类编号、备注。
 *
 * 返回契约：
 *   命中 → { success: true, record: { id, date, type, amount_cents, category_id, note } }
 *   未命中 → { success: false, error: 'record_not_found', field: 'id', record: null }
 *   入参非法 → { success: false, error: 'invalid_id', field: 'id', record: null }
 *   读取异常 → { success: false, error: 'storage_write_failed', record: null }
 *
 * 说明：
 *   - 金额字段 amount_cents 原样透传，单位就是“分”，不做元/分换算；
 *   - 返回的是记录副本，调用方修改不会污染存储层数据；
 *   - 本模块只读存储，不写存储、不发起任何网络请求。
 */

const store = require('../record-store.js');

/** 错误码 */
const ERROR_CODES = {
  RECORD_NOT_FOUND: 'record_not_found',
  INVALID_ID: 'invalid_id',
  STORAGE_WRITE_FAILED: 'storage_write_failed'
};

/**
 * 构造失败结果。
 *
 * @param {string} code 错误码
 * @param {string} [field] 出错字段
 * @param {string} [message] 人类可读说明
 * @returns {{success: false, error: string, field?: string, message?: string, record: null}}
 */
function fail(code, field, message) {
  const result = { success: false, error: code, record: null };
  if (field !== undefined) result.field = field;
  if (message) result.message = message;
  return result;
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
 * 按记录编号加载单笔详情数据。
 *
 * @param {string} recordId 记录编号
 * @returns {Promise<{success: true, record: object} | {success: false, error: string, record: null}>}
 */
async function loadRecord(recordId) {
  if (typeof recordId !== 'string' || recordId.trim() === '') {
    return fail(ERROR_CODES.INVALID_ID, 'id', '记录编号必须是非空字符串');
  }

  let result;
  try {
    result = await store.queryRecords();
  } catch (err) {
    return fail(ERROR_CODES.STORAGE_WRITE_FAILED, undefined, '读取存储失败');
  }

  if (!result || result.success !== true || !Array.isArray(result.records)) {
    const code = result && typeof result.error === 'string'
      ? result.error
      : ERROR_CODES.STORAGE_WRITE_FAILED;
    return fail(code, result && result.field, result && result.message);
  }

  const found = result.records.find((item) => item && item.id === recordId);
  if (!found) {
    return fail(ERROR_CODES.RECORD_NOT_FOUND, 'id', '记录不存在');
  }

  return { success: true, record: toDetail(found) };
}

module.exports = { loadRecord, ERROR_CODES };
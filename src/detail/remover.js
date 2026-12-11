'use strict';

/**
 * 单笔记录删除（F-07 / M6）。
 *
 * 通过存储层（C1，src/record-store.js）删除指定编号的记录，并返回删除后的记录条数。
 *
 * 返回契约：
 *   成功 → { success: true, updated: true, count: <删除后剩余条数> }
 *   编号不存在 → { success: false, error: 'record_not_found', field: 'id', updated: false }
 *   入参非法 → { success: false, error: 'invalid_id', field: 'id', updated: false }
 *   写入失败 → { success: false, error: 'storage_write_failed', updated: false }
 *
 * 说明：
 *   - 删除后按编号查询将不再返回该记录；
 *   - 存储层返回的 storage_write_failed 原样透传，不做改写；
 *   - 本模块只调用本地存储层，不发起任何网络请求。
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
 * @returns {{success: false, error: string, updated: false, field?: string, message?: string}}
 */
function fail(code, field, message) {
  const result = { success: false, error: code, updated: false };
  if (field !== undefined) result.field = field;
  if (message) result.message = message;
  return result;
}

/**
 * 删除指定编号的单笔记录。
 *
 * @param {string} recordId 记录编号
 * @returns {Promise<{success: true, updated: true, count: number} | {success: false, error: string, updated: false}>}
 */
async function removeRecord(recordId) {
  if (typeof recordId !== 'string' || recordId.trim() === '') {
    return fail(ERROR_CODES.INVALID_ID, 'id', '记录编号必须是非空字符串');
  }

  let result;
  try {
    result = await store.deleteRecord(recordId);
  } catch (err) {
    return fail(ERROR_CODES.STORAGE_WRITE_FAILED, undefined, '写入存储失败');
  }

  if (!result || result.success !== true) {
    const code = result && typeof result.error === 'string'
      ? result.error
      : ERROR_CODES.STORAGE_WRITE_FAILED;
    return fail(code, result && result.field, result && result.message);
  }

  const records = Array.isArray(result.records) ? result.records : [];
  return { success: true, updated: true, count: records.length };
}

module.exports = { removeRecord, ERROR_CODES };
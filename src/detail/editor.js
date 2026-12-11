'use strict';

/**
 * 单笔详情字段修改（F-07 / M6 / C7）。
 *
 * 提供 updateFields(recordId, changes)：
 *   1. 先按记录编号读取当前记录（存储层 C1，src/record-store.js）；
 *   2. 把 changes 合并到当前记录上，得到“修改后的完整字段”；
 *   3. 调用 L3 校验（src/detail/validate.js）拦截非法金额 / 分类 / 备注；
 *   4. 校验通过后调用存储层更新金额、分类编号、备注（以及随附的日期 / 收支类型）；
 *   5. 返回 updated 布尔值。
 *
 * 允许修改的字段：amount_cents / category_id / note（本任务核心），
 * 以及 date / type（详情页同样可改，且分类归属校验依赖 type）。
 * id 不可修改。
 *
 * 返回契约：
 *   成功 → { success: true, updated: true, record: { id, date, type, amount_cents, category_id, note } }
 *   记录不存在 → { success: false, updated: false, error: 'record_not_found', field: 'id' }
 *   入参非法 → { success: false, updated: false, error: 'invalid_id' | 'invalid_input', field }
 *   校验失败 → { success: false, updated: false, error: <L3 错误码>, field, message? }
 *   写入失败 → { success: false, updated: false, error: 'storage_write_failed' }
 *
 * 说明：
 *   - 金额单位是“分”，原样透传，不做元/分换算；
 *   - 校验失败时不写存储，存储中数据保持原值；
 *   - 本模块只读写本地存储，不发起任何网络请求。
 */

const store = require('../record-store.js');
const { validateDetailFields } = require('./validate.js');

/** 错误码 */
const ERROR_CODES = {
  RECORD_NOT_FOUND: 'record_not_found',
  INVALID_ID: 'invalid_id',
  INVALID_INPUT: 'invalid_input',
  STORAGE_WRITE_FAILED: 'storage_write_failed'
};

/** 允许通过本接口修改的字段 */
const EDITABLE_KEYS = ['date', 'type', 'amount_cents', 'category_id', 'note'];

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
 * 修改单笔记录的金额、分类编号、备注等字段。
 *
 * @param {string} recordId 记录编号
 * @param {object} changes 变更字段（不会被修改）
 * @returns {Promise<{success: true, updated: true, record: object}
 *          | {success: false, updated: false, error: string, field?: string, message?: string}>}
 */
async function updateFields(recordId, changes) {
  if (typeof recordId !== 'string' || recordId.trim() === '') {
    return fail(ERROR_CODES.INVALID_ID, 'id', '记录编号必须是非空字符串');
  }
  if (changes === null || typeof changes !== 'object' || Array.isArray(changes)) {
    return fail(ERROR_CODES.INVALID_INPUT, 'changes', '变更内容必须是对象');
  }
  if (Object.prototype.hasOwnProperty.call(changes, 'id') && changes.id !== recordId) {
    return fail(ERROR_CODES.INVALID_ID, 'id', 'id 不可修改');
  }

  const current = await readCurrent(recordId);
  if (!current.ok) {
    return current.result;
  }

  // 合并：未提供的字段保持原值
  const merged = toDetail(current.record);
  for (const key of Object.keys(changes)) {
    if (key === 'id') continue;
    if (EDITABLE_KEYS.indexOf(key) === -1) continue;
    merged[key] = changes[key];
  }

  // 先校验（L3），校验失败不写存储
  const validated = validateDetailFields(merged);
  if (!validated.success) {
    return fail(validated.error, validated.field, validated.message);
  }

  // 再写存储（C1），写入失败透传 storage_write_failed
  let result;
  try {
    result = await store.updateRecord(recordId, {
      date: validated.record.date,
      type: validated.record.type,
      amount_cents: validated.record.amount_cents,
      category_id: validated.record.category_id,
      note: validated.record.note
    });
  } catch (err) {
    return fail(ERROR_CODES.STORAGE_WRITE_FAILED, undefined, '写入存储失败');
  }

  if (!result || result.success !== true) {
    const code = result && typeof result.error === 'string'
      ? result.error
      : ERROR_CODES.STORAGE_WRITE_FAILED;
    return fail(code, result && result.field, result && result.message);
  }

  return {
    success: true,
    updated: true,
    record: toDetail(result.updated)
  };
}

module.exports = { updateFields, ERROR_CODES };
'use strict';

/**
 * 记录存储 CRUD 接口（C1）与整体恢复接口（C2）。
 *
 * 基于 L5 本地存储适配器（src/storage/adapter.js）与 L6 记录模型（src/record.js），
 * 提供新增、修改、删除、查询四项能力，以及供导入/恢复场景使用的整体替换能力。
 * 只做存储与查询，不做汇总与导出。
 *
 * 存储布局：
 *   全部记录以数组形式保存在单个键 `records` 下（适配器会加 `ledger:` 前缀）。
 *
 * 写操作语义：
 *   每次写操作都先落盘、后返回；落盘失败不修改内存视图，直接返回 storage_write_failed。
 *
 * 返回契约（C1 四个接口统一）：
 *   成功 → { success: true, records: [...] }        // add / delete / query
 *          { success: true, updated: {...} }        // update
 *   失败 → { success: false, error, field?, message? }
 *
 * 返回契约（C2 restoreRecords）：
 *   成功 → { restored_count: number }
 *   失败 → { error: 'invalid_format' | 'storage_write_failed' }
 *
 * 错误码：
 *   record_not_found     记录不存在（update / delete）
 *   storage_write_failed 写盘异常
 *   invalid_format       恢复数据整体格式非法（restoreRecords）
 *   其余为记录模型校验错误（invalid_amount / invalid_date / invalid_type /
 *   invalid_category / invalid_id / invalid_note / note_too_long / invalid_input）
 *   以及查询参数错误 invalid_query。
 */

const adapter = require('./storage/adapter.js');
const { createRecord, ERROR_CODES } = require('./record.js');

/** 记录集合在适配器中的业务键名 */
const RECORDS_KEY = 'records';

/** 查询参数允许的键 */
const QUERY_KEYS = ['month', 'category_id', 'keyword', 'type'];

/** 月份格式 YYYY-MM */
const MONTH_PATTERN = /^(\d{4})-(\d{2})$/;

/** 恢复接口错误码 */
const RESTORE_ERRORS = {
  INVALID_FORMAT: 'invalid_format',
  STORAGE_WRITE_FAILED: 'storage_write_failed'
};

/**
 * 构造失败结果。
 *
 * @param {string} code 错误码
 * @param {string} [field] 出错字段
 * @param {string} [message] 人类可读说明
 * @returns {{success: false, error: string, field?: string, message?: string}}
 */
function fail(code, field, message) {
  const result = { success: false, error: code };
  if (field !== undefined) result.field = field;
  if (message) result.message = message;
  return result;
}

/**
 * 构造成功结果。
 *
 * @param {object} payload 附加字段（records 或 updated）
 * @returns {{success: true}}
 */
function ok(payload) {
  return Object.assign({ success: true }, payload);
}

/**
 * 读取全部记录（返回新数组，避免调用方改动内部视图）。
 *
 * @returns {Promise<Array<object>>}
 */
async function readAll() {
  const stored = await adapter.getItem(RECORDS_KEY);
  if (!Array.isArray(stored)) return [];
  return stored.slice();
}

/**
 * 将记录数组落盘。
 *
 * @param {Array<object>} records
 * @returns {Promise<void>}
 */
async function writeAll(records) {
  await adapter.setItem(RECORDS_KEY, records);
}

/**
 * 校验月份参数是否为合法的 YYYY-MM。
 *
 * @param {*} value
 * @returns {boolean}
 */
function isValidMonth(value) {
  if (typeof value !== 'string') return false;
  const match = MONTH_PATTERN.exec(value);
  if (!match) return false;
  const month = Number(match[2]);
  return month >= 1 && month <= 12;
}

/**
 * 新增一条记录并立即落盘。
 *
 * @param {object} record 原始记录输入（不会被修改）
 * @returns {Promise<{success: true, records: Array<object>} | {success: false, error: string}>}
 */
async function addRecord(record) {
  const created = createRecord(record);
  if (!created.record) {
    return fail(created.error, created.field, created.message);
  }

  let records;
  try {
    records = await readAll();
  } catch (err) {
    return fail(ERROR_CODES.STORAGE_WRITE_FAILED, undefined, '读取存储失败');
  }

  const next = records.concat([created.record]);

  try {
    await writeAll(next);
  } catch (err) {
    return fail(ERROR_CODES.STORAGE_WRITE_FAILED, undefined, '写入存储失败');
  }

  return ok({ records: next });
}

/**
 * 修改一条记录并立即落盘。
 *
 * changes 中允许出现的字段：date / type / amount_cents / category_id / note；
 * id 不可修改（出现即返回 invalid_id）。未提供的字段保持原值。
 *
 * @param {string} record_id 记录 id
 * @param {object} changes 变更字段
 * @returns {Promise<{success: true, updated: object} | {success: false, error: string}>}
 */
async function updateRecord(record_id, changes) {
  if (typeof record_id !== 'string' || record_id.trim() === '') {
    return fail(ERROR_CODES.INVALID_ID, 'id', 'id 必须是非空字符串');
  }
  if (changes === null || typeof changes !== 'object' || Array.isArray(changes)) {
    return fail(ERROR_CODES.INVALID_INPUT, 'changes', '变更内容必须是对象');
  }
  if (Object.prototype.hasOwnProperty.call(changes, 'id') && changes.id !== record_id) {
    return fail(ERROR_CODES.INVALID_ID, 'id', 'id 不可修改');
  }

  let records;
  try {
    records = await readAll();
  } catch (err) {
    return fail(ERROR_CODES.STORAGE_WRITE_FAILED, undefined, '读取存储失败');
  }

  const index = records.findIndex((item) => item && item.id === record_id);
  if (index === -1) {
    return fail(ERROR_CODES.RECORD_NOT_FOUND, 'id', '记录不存在');
  }

  const current = records[index];
  const merged = {
    id: current.id,
    date: current.date,
    type: current.type,
    amount_cents: current.amount_cents,
    category_id: current.category_id,
    note: current.note
  };
  for (const key of Object.keys(changes)) {
    if (key === 'id') continue;
    merged[key] = changes[key];
  }

  const validated = createRecord(merged);
  if (!validated.record) {
    return fail(validated.error, validated.field, validated.message);
  }

  const next = records.slice();
  next[index] = validated.record;

  try {
    await writeAll(next);
  } catch (err) {
    return fail(ERROR_CODES.STORAGE_WRITE_FAILED, undefined, '写入存储失败');
  }

  return ok({ updated: validated.record });
}

/**
 * 删除一条记录并立即落盘。
 *
 * @param {string} record_id 记录 id
 * @returns {Promise<{success: true, records: Array<object>} | {success: false, error: string}>}
 */
async function deleteRecord(record_id) {
  if (typeof record_id !== 'string' || record_id.trim() === '') {
    return fail(ERROR_CODES.INVALID_ID, 'id', 'id 必须是非空字符串');
  }

  let records;
  try {
    records = await readAll();
  } catch (err) {
    return fail(ERROR_CODES.STORAGE_WRITE_FAILED, undefined, '读取存储失败');
  }

  const index = records.findIndex((item) => item && item.id === record_id);
  if (index === -1) {
    return fail(ERROR_CODES.RECORD_NOT_FOUND, 'id', '记录不存在');
  }

  const next = records.slice(0, index).concat(records.slice(index + 1));

  try {
    await writeAll(next);
  } catch (err) {
    return fail(ERROR_CODES.STORAGE_WRITE_FAILED, undefined, '写入存储失败');
  }

  return ok({ records: next });
}

/**
 * 查询记录。
 *
 * 过滤条件（均可省略，省略即不过滤）：
 *   month       YYYY-MM，按记录 date 的月份匹配
 *   category_id 分类编号精确匹配
 *   keyword     备注包含该关键字（大小写不敏感）
 *   type        expense / income
 *
 * 结果按日期倒序、同日按 id 升序排列，保证输出稳定。
 *
 * @param {{month?: string, category_id?: string, keyword?: string, type?: string}} [query]
 * @returns {Promise<{success: true, records: Array<object>} | {success: false, error: string}>}
 */
async function queryRecords(query) {
  const filters = query === undefined || query === null ? {} : query;
  if (typeof filters !== 'object' || Array.isArray(filters)) {
    return fail(ERROR_CODES.INVALID_INPUT, 'query', '查询条件必须是对象');
  }

  for (const key of Object.keys(filters)) {
    if (QUERY_KEYS.indexOf(key) === -1) {
      return fail('invalid_query', key, '不支持的查询条件：' + key);
    }
  }

  const month = filters.month;
  if (month !== undefined && month !== null && !isValidMonth(month)) {
    return fail('invalid_query', 'month', '月份必须是合法的 YYYY-MM');
  }

  const categoryId = filters.category_id;
  if (
    categoryId !== undefined &&
    categoryId !== null &&
    (typeof categoryId !== 'string' || categoryId.trim() === '')
  ) {
    return fail('invalid_query', 'category_id', '分类编号必须是非空字符串');
  }

  const keyword = filters.keyword;
  if (keyword !== undefined && keyword !== null && typeof keyword !== 'string') {
    return fail('invalid_query', 'keyword', '关键字必须是字符串');
  }

  const type = filters.type;
  if (type !== undefined && type !== null && type !== 'expense' && type !== 'income') {
    return fail('invalid_query', 'type', '收支类型必须是 expense 或 income');
  }

  let records;
  try {
    records = await readAll();
  } catch (err) {
    return fail(ERROR_CODES.STORAGE_WRITE_FAILED, undefined, '读取存储失败');
  }

  const needle = typeof keyword === 'string' ? keyword.toLowerCase() : null;

  const matched = records.filter((item) => {
    if (!item || typeof item !== 'object') return false;
    if (month !== undefined && month !== null) {
      if (typeof item.date !== 'string' || item.date.slice(0, 7) !== month) return false;
    }
    if (categoryId !== undefined && categoryId !== null) {
      if (item.category_id !== categoryId) return false;
    }
    if (type !== undefined && type !== null) {
      if (item.type !== type) return false;
    }
    if (needle !== null) {
      const note = typeof item.note === 'string' ? item.note.toLowerCase() : '';
      if (note.indexOf(needle) === -1) return false;
    }
    return true;
  });

  matched.sort((a, b) => {
    const dateA = typeof a.date === 'string' ? a.date : '';
    const dateB = typeof b.date === 'string' ? b.date : '';
    if (dateA !== dateB) return dateA < dateB ? 1 : -1;
    const idA = typeof a.id === 'string' ? a.id : '';
    const idB = typeof b.id === 'string' ? b.id : '';
    if (idA === idB) return 0;
    return idA < idB ? -1 : 1;
  });

  return ok({ records: matched });
}

/**
 * 整体替换全部记录（C2，供导入 / 恢复场景使用）。
 *
 * 语义：
 *   1. 先按记录模型（createRecord）校验全量记录；任一条非法即整体失败，
 *      返回 { error: 'invalid_format' }，且不写入任何数据（避免部分覆盖）。
 *   2. 全部有效时，用原适配器与 RECORDS_KEY 一次性整体替换（单次 setItem），
 *      成功返回 { restored_count: records.length }。
 *   3. 写盘异常返回 { error: 'storage_write_failed' }，原有数据保持不变。
 *
 * 传入空数组是合法的，表示清空全部记录，返回 { restored_count: 0 }。
 *
 * @param {Array<object>} records 整体覆盖恢复的记录列表
 * @returns {Promise<{restored_count: number} | {error: string}>}
 */
async function restoreRecords(records) {
  if (!Array.isArray(records)) {
    return { error: RESTORE_ERRORS.INVALID_FORMAT };
  }

  // 先全量校验，全部通过后才落盘，保证不会部分覆盖
  const normalized = [];
  for (const item of records) {
    const created = createRecord(item);
    if (!created.record) {
      return { error: RESTORE_ERRORS.INVALID_FORMAT };
    }
    normalized.push(created.record);
  }

  try {
    await writeAll(normalized);
  } catch (err) {
    return { error: RESTORE_ERRORS.STORAGE_WRITE_FAILED };
  }

  return { restored_count: normalized.length };
}

module.exports = {
  addRecord,
  updateRecord,
  deleteRecord,
  queryRecords,
  restoreRecords,
  RECORDS_KEY,
  RESTORE_ERRORS
};

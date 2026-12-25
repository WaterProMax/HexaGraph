'use strict';

/**
 * 粘贴文本整体覆盖恢复（F-10 / C8）。
 *
 * 把用户粘贴的纯文本整体恢复为记录集合：
 *   1. 按换行符切行，丢弃末尾空行；
 *   2. 逐行调用 L5 的 parseLine 解析为记录；
 *   3. 任一行非法 → 整体失败，返回 { ok: false, error: 'invalid_format' }，
 *      且在写入前返回，不调用任何写入接口，保证不会出现半覆盖；
 *   4. 全部合法 → 调用 M1 的 C2 覆盖恢复接口一次性写入，
 *      返回 { ok: true, restoredCount }，restoredCount 等于记录条数。
 *
 * 边界：只做“整体覆盖恢复”，不实现 CSV、增量合并、去重等命令扩展格式。
 */

const { parseLine } = require('./line-parser');
const { LINE_SEPARATOR } = require('./export-format');
const { createRecord } = require('../record');
const defaultStore = require('../record-store');

/** 错误码：文本格式非法（任一行解析失败）。 */
const ERROR_INVALID_FORMAT = 'invalid_format';

/** 错误码：写入存储失败。 */
const ERROR_STORAGE_WRITE_FAILED = 'storage_write_failed';

/**
 * 构造失败结果。
 *
 * @param {string} error 错误码
 * @returns {{ok: false, error: string}}
 */
function fail(error) {
  return { ok: false, error };
}

/**
 * 把粘贴文本切分为行数组。
 *
 * 按 \n 切行；每行末尾的 \r 由 parseLine 统一处理。
 * 只丢弃末尾的空行（长度为 0 的行），中间的空行保留以便判为非法格式。
 *
 * @param {string} text 粘贴文本
 * @returns {Array<string>} 行数组
 */
function splitLines(text) {
  const lines = text.split(LINE_SEPARATOR);
  while (lines.length > 0 && lines[lines.length - 1] === '') {
    lines.pop();
  }
  return lines;
}

/**
 * 把 parseLine 的结果转换为记录模型（C1）所需的输入结构。
 *
 * parseLine 输出 { date, type, amountCents, categoryId, note }，
 * 其中 type 为“支出 / 收入”中文文本，需映射为记录模型的 expense / income。
 *
 * @param {{date: string, type: string, amountCents: number, categoryId: string, note: string}} parsed
 * @returns {object|null} 记录模型输入；收支文本无法映射时返回 null
 */
function toRecordInput(parsed) {
  let type;
  if (parsed.type === '支出') {
    type = 'expense';
  } else if (parsed.type === '收入') {
    type = 'income';
  } else {
    return null;
  }

  return {
    date: parsed.date,
    type,
    amount_cents: parsed.amountCents,
    category_id: parsed.categoryId,
    note: parsed.note
  };
}

/**
 * 解析 C2 覆盖恢复接口的返回值，判定是否成功。
 *
 * C2 契约：成功 → { restored_count: <integer> }；失败 → { error: <code> }。
 * 因此以“存在 error 或 restored_count 不是非负整数”判为失败，
 * 不依赖 C1 的 success 字段。
 *
 * @param {*} result C2 返回值
 * @returns {number|null} 成功时返回 restored_count，失败返回 null
 */
function readRestoredCount(result) {
  if (result === null || typeof result !== 'object') return null;
  if (result.error !== undefined && result.error !== null) return null;
  const count = result.restored_count;
  if (typeof count !== 'number' || !Number.isSafeInteger(count) || count < 0) return null;
  return count;
}

/**
 * 调用 M1 的 C2 覆盖恢复接口，用给定记录整体替换现有记录集合。
 *
 * 写入目标由调用方注入的 storage 决定：storage 提供 restoreRecords 时直接使用它，
 * 否则回退到默认记录存储模块（record-store）的 C2 接口。
 * 接口缺失或抛异常时按“写入失败”处理，避免绕过 C2 的错误语义。
 *
 * @param {object} storage 调用方注入的存储对象（需提供 C2 覆盖恢复接口）
 * @param {Array<object>} records 已校验的记录数组
 * @returns {Promise<{ok: true, restoredCount: number} | {ok: false, error: string}>}
 */
async function restoreAll(storage, records) {
  const target =
    storage && typeof storage.restoreRecords === 'function' ? storage : defaultStore;

  if (!target || typeof target.restoreRecords !== 'function') {
    return fail(ERROR_STORAGE_WRITE_FAILED);
  }

  let result;
  try {
    result = await target.restoreRecords(records);
  } catch (err) {
    return fail(ERROR_STORAGE_WRITE_FAILED);
  }

  const restoredCount = readRestoredCount(result);
  if (restoredCount === null) {
    return fail(ERROR_STORAGE_WRITE_FAILED);
  }

  return { ok: true, restoredCount };
}

/**
 * 粘贴文本整体覆盖恢复。
 *
 * @param {object} storage 存储对象（提供 C2 覆盖恢复接口 restoreRecords）
 * @param {string} text 粘贴的纯文本
 * @returns {Promise<{ok: true, restoredCount: number} | {ok: false, error: string}>}
 *   成功返回恢复的记录条数；任一行非法返回 { ok: false, error: 'invalid_format' }。
 */
async function importText(storage, text) {
  if (typeof text !== 'string') {
    return fail(ERROR_INVALID_FORMAT);
  }

  const lines = splitLines(text);
  if (lines.length === 0) {
    return fail(ERROR_INVALID_FORMAT);
  }

  const records = [];
  for (const line of lines) {
    const parsed = parseLine(line);
    if (!parsed.ok) {
      // 任一行非法：整体失败，此时尚未发生任何写入
      return fail(ERROR_INVALID_FORMAT);
    }

    const input = toRecordInput(parsed.record);
    if (input === null) {
      return fail(ERROR_INVALID_FORMAT);
    }

    const created = createRecord(input);
    if (!created.record) {
      return fail(ERROR_INVALID_FORMAT);
    }
    records.push(created.record);
  }

  // 全部合法后才进入写入阶段
  return restoreAll(storage, records);
}

module.exports = {
  importText,
  ERROR_INVALID_FORMAT,
  ERROR_STORAGE_WRITE_FAILED
};
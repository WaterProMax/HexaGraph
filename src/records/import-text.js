'use strict';

/**
 * 粘贴文本整体覆盖恢复（F-10 / C8）。
 *
 * 把用户粘贴的纯文本整体恢复为记录集合：
 *   1. 按换行符切行，丢弃末尾空行（以及空文本产生的空行）；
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
const recordStore = require('../record-store');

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
 * 把粘贴文本切分为非空行数组。
 *
 * 按 \n 切行；每行末尾的 \r 由 parseLine 统一处理。
 * 末尾的空行（含纯空白行）全部丢弃，中间的空行保留以便判为非法格式。
 *
 * @param {string} text 粘贴文本
 * @returns {Array<string>} 行数组
 */
function splitLines(text) {
  const lines = text.split(LINE_SEPARATOR);
  while (lines.length > 0 && lines[lines.length - 1].trim() === '') {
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
 * 覆盖恢复接口：用给定记录整体替换现有记录集合。
 *
 * 优先使用 M1 记录存储模块导出的覆盖恢复接口（restoreRecords）；
 * 若该接口尚未提供，则退化为“先校验全部记录、再一次性写入”的等价实现，
 * 仍然保证要么全部写入、要么完全不写。
 *
 * @param {Array<object>} records 已校验的记录数组
 * @returns {Promise<{ok: true, restoredCount: number} | {ok: false, error: string}>}
 */
async function restoreAll(records) {
  if (typeof recordStore.restoreRecords === 'function') {
    const result = await recordStore.restoreRecords(records);
    if (result && result.success === false) {
      return fail(result.error || ERROR_STORAGE_WRITE_FAILED);
    }
    return { ok: true, restoredCount: records.length };
  }

  // 退化路径：一次性写入全部记录（单次 setItem，不存在半覆盖）
  const adapter = require('../storage/adapter.js');
  try {
    await adapter.setItem(recordStore.RECORDS_KEY, records);
  } catch (err) {
    return fail(ERROR_STORAGE_WRITE_FAILED);
  }
  return { ok: true, restoredCount: records.length };
}

/**
 * 粘贴文本整体覆盖恢复。
 *
 * @param {object} storage 存储对象（保留参数位，实际写入经由记录存储模块）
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
  return restoreAll(records);
}

module.exports = {
  importText,
  ERROR_INVALID_FORMAT,
  ERROR_STORAGE_WRITE_FAILED
};
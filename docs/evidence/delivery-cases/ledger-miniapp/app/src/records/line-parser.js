'use strict';

/**
 * 单行文本解析（F-10 / C8）。
 *
 * 按 export-format 约定的行格式解析一行文本：
 *   - 字段之间用 DELIMITER（制表符）分隔；
 *   - 必须恰好 5 个字段：日期、收支、金额、分类、备注；
 *   - 金额用 amount-format 的 textToCents 转为整数分；
 *   - 收支只接受“支出”或“收入”；
 *   - 备注长度上限 50 字。
 *
 * 本模块只解析单行，不负责文本切行、不读写任何存储。
 */

const { DELIMITER, FIELD_COUNT } = require('./export-format');
const { textToCents } = require('./amount-format');

/** 允许的收支取值。 */
const TYPE_EXPENSE = '支出';
const TYPE_INCOME = '收入';
const ALLOWED_TYPES = Object.freeze([TYPE_EXPENSE, TYPE_INCOME]);

/** 备注最大长度（按字符计）。 */
const NOTE_MAX_LENGTH = 50;

/** 错误码。 */
const ERROR_INVALID_FORMAT = 'invalid_format';
const ERROR_NOTE_TOO_LONG = 'note_too_long';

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
 * 解析单行文本为记录对象。
 *
 * @param {string} line 单行文本（不含行分隔符）
 * @returns {{ok: true, record: {date: string, type: string, amountCents: number, categoryId: string, note: string}}
 *   | {ok: false, error: string}} 成功返回记录，失败返回错误码
 */
function parseLine(line) {
  if (typeof line !== 'string') return fail(ERROR_INVALID_FORMAT);

  // 容忍行尾的 \r（CRLF 文本），其余内容原样解析
  const normalized = line.endsWith('\r') ? line.slice(0, -1) : line;

  const fields = normalized.split(DELIMITER);
  if (fields.length !== FIELD_COUNT) return fail(ERROR_INVALID_FORMAT);

  const [date, type, amountText, categoryId, note] = fields;

  if (!ALLOWED_TYPES.includes(type)) return fail(ERROR_INVALID_FORMAT);

  const amountCents = textToCents(amountText);
  if (amountCents === null) return fail(ERROR_INVALID_FORMAT);

  if (note.length > NOTE_MAX_LENGTH) return fail(ERROR_NOTE_TOO_LONG);

  return {
    ok: true,
    record: {
      date,
      type,
      amountCents,
      categoryId,
      note
    }
  };
}

module.exports = {
  parseLine,
  ALLOWED_TYPES,
  NOTE_MAX_LENGTH,
  ERROR_INVALID_FORMAT,
  ERROR_NOTE_TOO_LONG
};
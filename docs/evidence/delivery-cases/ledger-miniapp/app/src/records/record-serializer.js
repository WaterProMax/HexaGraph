'use strict';

/**
 * 单笔记录序列化（F-10 / F-08）。
 *
 * 把一笔记录（date、type、amountCents、categoryId、note）按 L1 的 FIELD_ORDER
 * 拼成一行文本：日期、收支、金额、分类、备注，字段之间用制表符分隔。
 * 金额用 L2 的 centsToText 转成两位小数文本；备注为空时输出空字段。
 *
 * 边界：只处理单笔记录到单行文本，不遍历全部记录，也不读写任何存储。
 */

const { FIELD_ORDER, DELIMITER } = require('./export-format');
const { centsToText } = require('./amount-format');

/** 备注最大长度（字符数，按 Unicode 码点计）。 */
const NOTE_MAX_LENGTH = 50;

/**
 * 构造失败结果。
 *
 * @param {string} code 错误标识
 * @param {string} message 错误说明
 * @returns {{ok: false, error: {code: string, message: string}}}
 */
function failure(code, message) {
  return { ok: false, error: { code, message } };
}

/**
 * 把任意值转为字段文本；null / undefined 视为空字段。
 *
 * @param {*} value 原始值
 * @returns {string} 字段文本
 */
function toFieldText(value) {
  return value === undefined || value === null ? '' : String(value);
}

/**
 * 按 Unicode 码点统计字符数（避免 emoji 等增补平面字符被算成 2 个字）。
 *
 * @param {string} text 文本
 * @returns {number} 字符数
 */
function countChars(text) {
  let count = 0;
  for (const _ of text) {
    count += 1;
  }
  return count;
}

/**
 * 把单笔记录序列化为一行文本。
 *
 * @param {object} record 记录对象，字段：date、type、amountCents、categoryId、note
 * @returns {{ok: true, line: string} | {ok: false, error: {code: string, message: string}}}
 *   成功返回 { ok: true, line }；失败返回 { ok: false, error }，不输出半行内容。
 */
function serializeRecord(record) {
  if (record === null || typeof record !== 'object' || Array.isArray(record)) {
    return failure('invalid_record', '记录必须是对象');
  }

  const amountCents = record.amountCents;
  if (
    typeof amountCents !== 'number' ||
    !Number.isSafeInteger(amountCents) ||
    amountCents < 0
  ) {
    return failure('invalid_amount', '金额必须是非负整数分');
  }

  const note = toFieldText(record.note);
  if (countChars(note) > NOTE_MAX_LENGTH) {
    return failure('note_too_long', '备注长度不能超过 ' + NOTE_MAX_LENGTH + ' 字');
  }

  const values = {
    date: toFieldText(record.date),
    type: toFieldText(record.type),
    amount: centsToText(amountCents),
    category: toFieldText(record.categoryId),
    note
  };

  const line = FIELD_ORDER.map((field) => values[field]).join(DELIMITER);

  return { ok: true, line };
}

module.exports = { serializeRecord, NOTE_MAX_LENGTH };
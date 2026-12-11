'use strict';

/**
 * 单笔记录模型（D1）：字段校验与规范化。
 *
 * 记录结构：
 *   {
 *     id: string,             // 记录唯一标识
 *     date: string,           // YYYY-MM-DD
 *     type: 'expense'|'income',
 *     amount_cents: number,   // 正整数（分）
 *     category_id: string,    // 分类编号
 *     note: string            // 备注，≤50 字，可为空字符串
 *   }
 *
 * 金额契约（与 src/money.js 一致）：
 *   amount_cents 的输入一律按“元”解释，统一经 toCents 转为整数分。
 *   即 createRecord({ amount_cents: 100 }) 与
 *      createRecord({ amount_cents: '100' }) 都得到 10000 分。
 *
 * 错误码（C1 / C4 约定）：
 *   invalid_amount / note_too_long / record_not_found / storage_write_failed
 * 本模块只产生 invalid_amount 与 note_too_long：
 *   - 金额非法（含金额缺失、非正、无法解析）→ invalid_amount
 *   - 备注超过 50 字 → note_too_long
 * 其余字段（date/type/category_id/id）的非法输入同样归入 invalid_amount，
 * 以保证对外错误码不超出约定集合，具体出错字段通过 field 字段说明。
 */

const { toCents } = require('./money');

/** 备注最大长度（按字符计，含中文） */
const NOTE_MAX_LENGTH = 50;

/** 允许的收支类型 */
const RECORD_TYPES = ['expense', 'income'];

/** 约定错误码（C1 / C4） */
const ERROR_CODES = {
  INVALID_AMOUNT: 'invalid_amount',
  NOTE_TOO_LONG: 'note_too_long',
  RECORD_NOT_FOUND: 'record_not_found',
  STORAGE_WRITE_FAILED: 'storage_write_failed'
};

/**
 * 构造失败结果。
 *
 * @param {string} code 错误码
 * @param {string} message 人类可读说明
 * @param {string} [field] 出错字段
 * @returns {{error: string, message: string, field?: string}}
 */
function fail(code, message, field) {
  const result = { error: code, message };
  if (field) result.field = field;
  return result;
}

/**
 * 校验日期是否为合法的 YYYY-MM-DD（含真实日历校验）。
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
  const date = new Date(Date.UTC(year, month - 1, day));
  return (
    date.getUTCFullYear() === year &&
    date.getUTCMonth() === month - 1 &&
    date.getUTCDate() === day
  );
}

/**
 * 按字符（码点）计算字符串长度，避免代理对被算成两个字符。
 *
 * @param {string} text
 * @returns {number}
 */
function charLength(text) {
  return Array.from(text).length;
}

/**
 * 把金额输入规范化为正整数分。
 * 统一按“元”解释，经 toCents 转为整数分；金额必须为正。
 *
 * @param {*} input
 * @returns {number|null}
 */
function normalizeAmountCents(input) {
  const cents = toCents(input);
  if (cents === null || !Number.isSafeInteger(cents)) return null;
  if (cents <= 0) return null;
  return cents;
}

let idCounter = 0;

/**
 * 生成记录 id（时间戳 + 自增序号，避免同毫秒冲突）。
 *
 * @returns {string}
 */
function generateId() {
  idCounter = (idCounter + 1) % 1000000;
  return 'rec_' + Date.now().toString(36) + '_' + idCounter.toString(36);
}

/**
 * 创建并校验一条记录。
 *
 * 成功返回 { record }；失败返回 { error, message, field? }。
 * 错误码仅使用约定集合：invalid_amount / note_too_long。
 *
 * @param {object} input 原始输入
 * @returns {{record: object} | {error: string, message: string, field?: string}}
 */
function createRecord(input) {
  if (!input || typeof input !== 'object' || Array.isArray(input)) {
    return fail(ERROR_CODES.INVALID_AMOUNT, '记录必须是对象', 'amount_cents');
  }

  // id：可选，缺省时生成
  let id = input.id;
  if (id === undefined || id === null || id === '') {
    id = generateId();
  } else if (typeof id !== 'string' && typeof id !== 'number') {
    return fail(ERROR_CODES.INVALID_AMOUNT, 'id 必须是字符串或数字', 'id');
  } else {
    id = String(id);
  }

  // date：必填，YYYY-MM-DD
  if (!isValidDate(input.date)) {
    return fail(ERROR_CODES.INVALID_AMOUNT, '日期必须是合法的 YYYY-MM-DD', 'date');
  }
  const date = input.date;

  // type：必填，expense / income
  if (RECORD_TYPES.indexOf(input.type) === -1) {
    return fail(ERROR_CODES.INVALID_AMOUNT, '收支类型必须是 expense 或 income', 'type');
  }
  const type = input.type;

  // amount_cents：必填，正整数分（输入按元解释）
  const amountCents = normalizeAmountCents(input.amount_cents);
  if (amountCents === null) {
    return fail(ERROR_CODES.INVALID_AMOUNT, '金额必须是正整数（分）', 'amount_cents');
  }

  // category_id：必填，非空字符串
  const categoryId = input.category_id;
  if (
    categoryId === undefined ||
    categoryId === null ||
    (typeof categoryId !== 'string' && typeof categoryId !== 'number') ||
    String(categoryId).trim() === ''
  ) {
    return fail(ERROR_CODES.INVALID_AMOUNT, '分类编号不能为空', 'category_id');
  }

  // note：可选，≤50 字（基于原始输入长度判定，超长直接报错，不静默截断）
  let note = input.note;
  if (note === undefined || note === null) {
    note = '';
  } else if (typeof note !== 'string') {
    return fail(ERROR_CODES.NOTE_TOO_LONG, '备注必须是字符串', 'note');
  } else {
    if (charLength(note) > NOTE_MAX_LENGTH) {
      return fail(
        ERROR_CODES.NOTE_TOO_LONG,
        '备注不能超过 ' + NOTE_MAX_LENGTH + ' 字',
        'note'
      );
    }
    note = note.trim();
  }

  return {
    record: {
      id,
      date,
      type,
      amount_cents: amountCents,
      category_id: String(categoryId),
      note
    }
  };
}

module.exports = { createRecord };

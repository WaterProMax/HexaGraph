'use strict';

/**
 * 单笔记录模型（C1）：字段校验与规范化。
 *
 * 记录结构：
 *   {
 *     id: string,             // 记录唯一标识
 *     date: string,           // YYYY-MM-DD（真实日历日期）
 *     type: 'expense'|'income',
 *     amount_cents: number,   // 正整数（分），已是分，不再按元换算
 *     category_id: string,    // 分类编号（非空字符串）
 *     note: string            // 备注，≤50 个 Unicode 码点，可为空字符串
 *   }
 *
 * 金额契约：
 *   amount_cents 的输入单位就是“分”，必须满足 Number.isSafeInteger(v) && v > 0。
 *   createRecord({ amount_cents: 100 }) 得到 100 分（原样保留）。
 *   src/money.js 是上游金额工具（元→分），不代表本字段的输入单位是元，
 *   因此本模块不调用 toCents。
 *
 * 错误码：
 *   C1 持久化服务约定错误码为 invalid_amount / record_not_found / storage_write_failed。
 *   本模块是本地模型校验，只产生 invalid_amount（金额非法）与 note_too_long（备注超长），
 *   其余字段（date/type/category_id/id/note 类型/整体输入）使用本地模型错误码
 *   invalid_date / invalid_type / invalid_category / invalid_id / invalid_note / invalid_input，
 *   不扩大 C1 持久化服务接口的错误码定义；具体出错字段通过 field 明确指出。
 *
 * 返回契约：
 *   成功 → { record: { id, date, type, amount_cents, category_id, note } }
 *   失败 → { error, field, message? }
 *   两者互斥；本函数不写存储、不修改 input。
 */

const crypto = require('node:crypto');

/** 备注最大长度（按 Unicode 码点计） */
const NOTE_MAX_LENGTH = 50;

/** 允许的收支类型 */
const RECORD_TYPES = ['expense', 'income'];

/** 错误码 */
const ERROR_CODES = {
  INVALID_AMOUNT: 'invalid_amount',
  NOTE_TOO_LONG: 'note_too_long',
  INVALID_DATE: 'invalid_date',
  INVALID_TYPE: 'invalid_type',
  INVALID_CATEGORY: 'invalid_category',
  INVALID_ID: 'invalid_id',
  INVALID_NOTE: 'invalid_note',
  INVALID_INPUT: 'invalid_input',
  RECORD_NOT_FOUND: 'record_not_found',
  STORAGE_WRITE_FAILED: 'storage_write_failed'
};

/**
 * 构造失败结果。
 *
 * @param {string} code 错误码
 * @param {string} field 出错字段
 * @param {string} [message] 人类可读说明
 * @returns {{error: string, field: string, message?: string}}
 */
function fail(code, field, message) {
  const result = { error: code, field };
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
 * 按 Unicode 码点计算字符串长度（emoji 等代理对算 1 个）。
 *
 * @param {string} text
 * @returns {number}
 */
function charLength(text) {
  return Array.from(text).length;
}

/**
 * 校验金额：必须是安全整数且大于 0（单位：分）。
 *
 * @param {*} value
 * @returns {boolean}
 */
function isValidAmountCents(value) {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0;
}

/**
 * 生成记录 id（随机 UUID，跨进程/重启不冲突）。
 *
 * @returns {string}
 */
function generateId() {
  if (typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return crypto.randomBytes(16).toString('hex');
}

/**
 * 创建并校验一条记录。
 *
 * @param {object} input 原始输入（不会被修改）
 * @returns {{record: object} | {error: string, field: string, message?: string}}
 */
function createRecord(input) {
  // 整体输入必须是普通对象（null/数组/原始值不是记录）
  if (input === null || typeof input !== 'object' || Array.isArray(input)) {
    return fail(ERROR_CODES.INVALID_INPUT, 'input', '记录必须是对象');
  }

  // id：可选；仅 undefined（省略）时生成；显式提供时必须是非空字符串
  let id;
  if (input.id === undefined) {
    id = generateId();
  } else if (typeof input.id !== 'string' || input.id.trim() === '') {
    return fail(ERROR_CODES.INVALID_ID, 'id', 'id 必须是非空字符串');
  } else {
    id = input.id;
  }

  // date：必填，真实日历 YYYY-MM-DD
  if (!isValidDate(input.date)) {
    return fail(ERROR_CODES.INVALID_DATE, 'date', '日期必须是合法的 YYYY-MM-DD');
  }
  const date = input.date;

  // type：必填，expense / income
  if (RECORD_TYPES.indexOf(input.type) === -1) {
    return fail(ERROR_CODES.INVALID_TYPE, 'type', '收支类型必须是 expense 或 income');
  }
  const type = input.type;

  // amount_cents：必填，正整数分（已是分，不再换算）
  if (!isValidAmountCents(input.amount_cents)) {
    return fail(ERROR_CODES.INVALID_AMOUNT, 'amount_cents', '金额必须是正整数（分）');
  }
  const amountCents = input.amount_cents;

  // category_id：必填，非空字符串
  if (typeof input.category_id !== 'string' || input.category_id.trim() === '') {
    return fail(ERROR_CODES.INVALID_CATEGORY, 'category_id', '分类编号必须是非空字符串');
  }
  const categoryId = input.category_id;

  // note：可选（仅 undefined 视为省略），默认空字符串；
  // 提供时必须是字符串，≤50 码点，原样保留空白，不静默截断
  let note = '';
  if (input.note !== undefined) {
    if (typeof input.note !== 'string') {
      return fail(ERROR_CODES.INVALID_NOTE, 'note', '备注必须是字符串');
    }
    if (charLength(input.note) > NOTE_MAX_LENGTH) {
      return fail(
        ERROR_CODES.NOTE_TOO_LONG,
        'note',
        '备注不能超过 ' + NOTE_MAX_LENGTH + ' 字'
      );
    }
    note = input.note;
  }

  return {
    record: {
      id,
      date,
      type,
      amount_cents: amountCents,
      category_id: categoryId,
      note
    }
  };
}

module.exports = { createRecord, ERROR_CODES, NOTE_MAX_LENGTH };
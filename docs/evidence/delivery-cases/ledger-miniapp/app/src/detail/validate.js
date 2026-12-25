'use strict';

/**
 * 详情表单字段校验（F-07 / F-08 / M6 / C3）。
 *
 * 纯函数：不读写存储、不发起网络请求、不修改入参。
 * 对“修改后的字段”做校验，供详情页在提交前拦截非法输入。
 *
 * 校验规则：
 *   - amount_cents：必须是正整数（单位：分），否则 invalid_amount；
 *   - note：按 Unicode 码点计数，超过 50 字返回 note_too_long（不静默截断）；
 *   - category_id：必须属于所选收支类型（C3 分类归属），否则 invalid_category；
 *   - 全部合法返回 ok。
 *
 * 返回契约：
 *   成功 → { success: true, status: 'ok', record: { date, type, amount_cents, category_id, note } }
 *   失败 → { success: false, status: <错误码>, error: <错误码>, field: <字段>, message?: string }
 *   两者互斥。
 *
 * 错误码：
 *   invalid_amount   金额不是正整数分
 *   note_too_long    备注超过 50 字
 *   invalid_note     备注不是字符串
 *   invalid_category 分类编号不属于所选收支类型（或不存在）
 *   invalid_type     收支类型不是 expense / income
 *   invalid_input    入参不是对象
 */

const { isValidCategory } = require('../../miniprogram/services/categoryIndex.js');

/** 备注最大长度（按 Unicode 码点计） */
const NOTE_MAX_LENGTH = 50;

/** 允许的收支类型 */
const RECORD_TYPES = ['expense', 'income'];

/** 状态 / 错误码 */
const STATUS = {
  OK: 'ok',
  INVALID_AMOUNT: 'invalid_amount',
  NOTE_TOO_LONG: 'note_too_long',
  INVALID_NOTE: 'invalid_note',
  INVALID_CATEGORY: 'invalid_category',
  INVALID_TYPE: 'invalid_type',
  INVALID_INPUT: 'invalid_input'
};

/**
 * 构造失败结果。
 *
 * @param {string} code 错误码
 * @param {string} field 出错字段
 * @param {string} [message] 人类可读说明
 * @returns {{success: false, status: string, error: string, field: string, message?: string}}
 */
function fail(code, field, message) {
  const result = { success: false, status: code, error: code, field };
  if (message) result.message = message;
  return result;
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
 * 校验详情表单修改后的字段。
 *
 * @param {object} fields 修改后的字段（不会被修改）
 * @param {number} fields.amount_cents 金额（正整数分）
 * @param {string} fields.type 收支类型 expense / income
 * @param {string} fields.category_id 分类编号
 * @param {string} [fields.note] 备注（≤50 字，可省略）
 * @param {string} [fields.date] 日期（本模块不校验，原样透传）
 * @returns {{success: true, status: 'ok', record: object}
 *          | {success: false, status: string, error: string, field: string, message?: string}}
 */
function validateDetailFields(fields) {
  if (fields === null || typeof fields !== 'object' || Array.isArray(fields)) {
    return fail(STATUS.INVALID_INPUT, 'input', '待校验字段必须是对象');
  }

  // 收支类型：分类归属校验依赖它，先校验
  const type = fields.type;
  if (RECORD_TYPES.indexOf(type) === -1) {
    return fail(STATUS.INVALID_TYPE, 'type', '收支类型必须是 expense 或 income');
  }

  // 金额：正整数分
  const amountCents = fields.amount_cents;
  if (!isValidAmountCents(amountCents)) {
    return fail(STATUS.INVALID_AMOUNT, 'amount_cents', '金额必须是正整数（分）');
  }

  // 备注：可选（仅 undefined 视为省略），默认空字符串；≤50 码点
  let note = '';
  if (fields.note !== undefined) {
    if (typeof fields.note !== 'string') {
      return fail(STATUS.INVALID_NOTE, 'note', '备注必须是字符串');
    }
    if (charLength(fields.note) > NOTE_MAX_LENGTH) {
      return fail(
        STATUS.NOTE_TOO_LONG,
        'note',
        '备注不能超过 ' + NOTE_MAX_LENGTH + ' 字'
      );
    }
    note = fields.note;
  }

  // 分类归属：必须属于所选收支类型（C3）
  const categoryId = fields.category_id;
  if (typeof categoryId !== 'string' || categoryId.trim() === '') {
    return fail(STATUS.INVALID_CATEGORY, 'category_id', '分类编号必须是非空字符串');
  }
  if (!isValidCategory(categoryId, type)) {
    return fail(
      STATUS.INVALID_CATEGORY,
      'category_id',
      '分类编号不属于所选收支类型'
    );
  }

  const record = {
    date: fields.date,
    type,
    amount_cents: amountCents,
    category_id: categoryId,
    note
  };

  return { success: true, status: STATUS.OK, record };
}

module.exports = {
  validateDetailFields,
  STATUS,
  NOTE_MAX_LENGTH
};
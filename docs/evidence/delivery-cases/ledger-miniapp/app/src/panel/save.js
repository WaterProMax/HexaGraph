'use strict';

/**
 * 记账面板保存组装（W3-07 / F-01 / F-03 / F-04 / F-08 / C4）
 *
 * 职责：
 *   把面板上的输入（金额分、分类、收支类型、日期、备注）组装成一条记录，
 *   调用存储接口 C1（src/record-store.js 的 addRecord）写入，并在成功后
 *   返回 saved=true 与重置后的面板状态。
 *
 * 校验顺序（任一失败即返回错误，且绝不写入存储）：
 *   1. 金额：必须是正整数分（Number.isSafeInteger 且 > 0），否则 invalid_amount；
 *   2. 分类：必须已选且属于当前收支类型，否则 invalid_category；
 *   3. 收支类型：expense / income，否则 invalid_type；
 *   4. 日期：合法 YYYY-MM-DD 且不晚于今天，否则 invalid_date / future_date；
 *   5. 备注：字符串且 ≤50 字，否则 invalid_note / note_too_long。
 *
 * 返回契约：
 *   成功 → { saved: true, record, records, state }
 *   失败 → { saved: false, error, field?, message?, state }
 *   state 始终是“面板状态”：成功时为重置后的初始状态，失败时为原状态（不重置）。
 *
 * 本模块不直接依赖小程序运行时；存储接口通过参数注入（默认使用 C1），
 * 便于在 Node 中单测。
 */

const defaultStore = require('../record-store.js');
const { createCategoryState, normalizeType, isValidCategoryForType } = require('./categories.js');
const { initDate, isValidDate, isFutureDate } = require('./date.js');
const { setNote, NOTE_MAX_LENGTH } = require('./note.js');

/** 错误码 */
const ERROR_CODES = {
  INVALID_AMOUNT: 'invalid_amount',
  INVALID_CATEGORY: 'invalid_category',
  INVALID_TYPE: 'invalid_type',
  INVALID_DATE: 'invalid_date',
  FUTURE_DATE: 'future_date',
  INVALID_NOTE: 'invalid_note',
  NOTE_TOO_LONG: 'note_too_long',
  STORAGE_WRITE_FAILED: 'storage_write_failed',
  INVALID_INPUT: 'invalid_input'
};

/**
 * 构造失败结果。
 *
 * @param {string} code 错误码
 * @param {string} field 出错字段
 * @param {object} state 面板状态（失败时保持原状态）
 * @param {string} [message] 人类可读说明
 * @returns {{saved: false, error: string, field: string, message?: string, state: object}}
 */
function fail(code, field, state, message) {
  const result = { saved: false, error: code, field, state };
  if (message) result.message = message;
  return result;
}

/**
 * 创建面板初始状态（保存成功后重置到该状态）。
 *
 * 字段：
 *   - amountText:        金额输入串（元），重置为空串
 *   - amount_cents:      金额（分），重置为 null
 *   - type:              收支类型，默认 expense
 *   - categories:        当前类型的分类列表
 *   - selectedCategoryId: 已选分类，重置为 null
 *   - date:              记账日期，默认今天
 *   - month:             日期所属月份 YYYY-MM
 *   - note:              备注，重置为空串
 *
 * @param {Date|number} [now] 可注入的当前时间（测试用）
 * @returns {object}
 */
function createPanelState(now) {
  const initial = initDate(now);
  const categoryState = createCategoryState();
  return {
    amountText: '',
    amount_cents: null,
    type: categoryState.type,
    categories: categoryState.categories,
    selectedCategoryId: null,
    date: initial.date,
    month: initial.month,
    note: ''
  };
}

/**
 * 校验金额（分）。
 *
 * @param {*} amountCents
 * @returns {boolean}
 */
function isValidAmountCents(amountCents) {
  return typeof amountCents === 'number' && Number.isSafeInteger(amountCents) && amountCents > 0;
}

/**
 * 从面板状态中取出待保存的原始输入。
 *
 * @param {object} state
 * @returns {object}
 */
function pickInput(state) {
  return {
    amount_cents: state.amount_cents,
    category_id: state.selectedCategoryId,
    type: state.type,
    date: state.date,
    note: state.note
  };
}

/**
 * 校验面板输入，返回规范化后的记录字段或错误。
 *
 * @param {object} input
 * @param {Date|number} [now]
 * @returns {{fields: object} | {error: string, field: string, message?: string}}
 */
function validateInput(input, now) {
  // 1. 金额：正整数分
  if (!isValidAmountCents(input.amount_cents)) {
    return {
      error: ERROR_CODES.INVALID_AMOUNT,
      field: 'amount_cents',
      message: '金额必须是大于 0 的整数分'
    };
  }

  // 2. 收支类型
  if (input.type !== 'expense' && input.type !== 'income') {
    return {
      error: ERROR_CODES.INVALID_TYPE,
      field: 'type',
      message: '收支类型必须是 expense 或 income'
    };
  }
  const type = normalizeType(input.type);

  // 3. 分类：必须已选且属于当前收支类型
  if (typeof input.category_id !== 'string' || input.category_id.trim() === '') {
    return {
      error: ERROR_CODES.INVALID_CATEGORY,
      field: 'category_id',
      message: '请选择分类'
    };
  }
  if (!isValidCategoryForType(input.category_id, type)) {
    return {
      error: ERROR_CODES.INVALID_CATEGORY,
      field: 'category_id',
      message: '分类不属于当前收支类型'
    };
  }

  // 4. 日期：合法且不晚于今天
  if (!isValidDate(input.date)) {
    return {
      error: ERROR_CODES.INVALID_DATE,
      field: 'date',
      message: '日期必须是合法的 YYYY-MM-DD'
    };
  }
  if (isFutureDate(input.date, now)) {
    return {
      error: ERROR_CODES.FUTURE_DATE,
      field: 'date',
      message: '不能选择未来日期'
    };
  }

  // 5. 备注：字符串且 ≤50 字（不静默截断，超长直接报错）
  if (input.note !== undefined && input.note !== null && typeof input.note !== 'string') {
    return {
      error: ERROR_CODES.INVALID_NOTE,
      field: 'note',
      message: '备注必须是字符串'
    };
  }
  const noteResult = setNote(input.note);
  if (noteResult.note_too_long) {
    return {
      error: ERROR_CODES.NOTE_TOO_LONG,
      field: 'note',
      message: '备注不能超过 ' + NOTE_MAX_LENGTH + ' 字'
    };
  }

  return {
    fields: {
      date: input.date,
      type,
      amount_cents: input.amount_cents,
      category_id: input.category_id,
      note: noteResult.note
    }
  };
}

/**
 * 保存一笔记录。
 *
 * @param {object} state 面板状态（不会被修改）
 * @param {{store?: object, now?: Date|number}} [options]
 *        store：存储接口（默认 C1 record-store），需提供 addRecord(record)
 *        now：可注入的当前时间（测试用）
 * @returns {Promise<object>} 见文件头返回契约
 */
async function saveRecord(state, options) {
  const opts = options && typeof options === 'object' ? options : {};
  const store = opts.store || defaultStore;
  const now = opts.now;

  if (state === null || typeof state !== 'object' || Array.isArray(state)) {
    return fail(ERROR_CODES.INVALID_INPUT, 'state', createPanelState(now), '面板状态必须是对象');
  }

  const validated = validateInput(pickInput(state), now);
  if (!validated.fields) {
    return fail(validated.error, validated.field, state, validated.message);
  }

  if (!store || typeof store.addRecord !== 'function') {
    return fail(ERROR_CODES.STORAGE_WRITE_FAILED, undefined, state, '存储接口不可用');
  }

  let result;
  try {
    result = await store.addRecord(validated.fields);
  } catch (err) {
    return fail(ERROR_CODES.STORAGE_WRITE_FAILED, undefined, state, '写入存储失败');
  }

  if (!result || result.success !== true) {
    const code = result && result.error ? result.error : ERROR_CODES.STORAGE_WRITE_FAILED;
    return fail(code, result && result.field, state, result && result.message);
  }

  const records = Array.isArray(result.records) ? result.records : [];
  const record = records.length > 0 ? records[records.length - 1] : null;

  return {
    saved: true,
    record,
    records,
    state: createPanelState(now)
  };
}

module.exports = {
  ERROR_CODES,
  createPanelState,
  isValidAmountCents,
  validateInput,
  saveRecord
};
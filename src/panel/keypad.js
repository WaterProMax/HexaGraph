'use strict';

/**
 * 金额键盘输入逻辑（W3-03）
 *
 * 职责：
 *   1. 按顺序接收按键（数字 0-9、小数点 '.'、退格 'backspace'、清空 'clear'），
 *      拼装出金额输入字符串（元）。
 *   2. 对外输出以「分」为单位的整数 amount_cents（N-03：金额一律以分为整数存储）。
 *
 * 规则：
 *   - 小数点最多一个，小数位最多两位；超过两位的按键被忽略（不进入输入串）。
 *   - 前导零处理：'0' 后直接输入数字时替换掉前导零（'0' -> '5' 得到 '5'），
 *     但 '0.' 形式保留（'0.5' 合法）。
 *   - 空输入、只有小数点、非法按键序列等无法得到合法金额时，amount_cents 为 null，
 *     状态标记为 'invalid_amount'。
 *   - 金额上限受 Number.MAX_SAFE_INTEGER 约束：超出上限的输入串仍可拼装，
 *     但解析结果视为非法（amount_cents 为 null，状态 invalid_amount）。
 *
 * 本模块为纯逻辑，不依赖小程序运行时，可直接在 Node 中测试。
 */

const INVALID_AMOUNT = 'invalid_amount';
const OK = 'ok';

const MAX_CENTS = Number.MAX_SAFE_INTEGER;
const MAX_CENTS_TEXT = String(MAX_CENTS);

const DIGITS = '0123456789';

/**
 * 判断十进制数字串（无符号）是否超出安全整数上限。
 * 用字符串长度 + 字典序比较，避免 Number() 转换时的精度丢失。
 *
 * @param {string} digitsText
 * @returns {boolean} true 表示超出上限
 */
function exceedsMaxCents(digitsText) {
  const normalized = digitsText.replace(/^0+(?=\d)/, '');
  if (normalized.length !== MAX_CENTS_TEXT.length) {
    return normalized.length > MAX_CENTS_TEXT.length;
  }
  return normalized > MAX_CENTS_TEXT;
}

/**
 * 把金额输入串（元）解析为整数分。
 * 空串、只有小数点、小数位超过两位、非数字字符、超出安全整数范围一律返回 null。
 *
 * @param {string} text
 * @returns {number|null}
 */
function parseAmountText(text) {
  if (typeof text !== 'string') return null;
  if (text === '') return null;
  if (!/^\d*(\.\d{0,2})?$/.test(text)) return null;
  if (text === '.') return null;

  const dotIndex = text.indexOf('.');
  const intPart = dotIndex === -1 ? text : text.slice(0, dotIndex);
  const fracPart = dotIndex === -1 ? '' : text.slice(dotIndex + 1);

  if (intPart === '' && fracPart === '') return null;

  const paddedFrac = (fracPart + '00').slice(0, 2);
  const centsText = (intPart === '' ? '0' : intPart) + paddedFrac;

  if (exceedsMaxCents(centsText)) return null;

  const cents = Number(centsText);
  if (!Number.isSafeInteger(cents) || cents > MAX_CENTS) return null;
  return cents === 0 ? 0 : cents;
}

/**
 * 内部：把按键追加到输入串（不做合法性校验，调用方需先 canAcceptKey）。
 *
 * @param {string} text
 * @param {string} key
 * @returns {string}
 */
function appendKey(text, key) {
  if (text === '0' && DIGITS.includes(key)) {
    return key;
  }
  if (text === '' && key === '.') {
    return '0.';
  }
  return text + key;
}

/**
 * 判断某个按键是否可被接受（用于 UI 高亮/禁用等）。
 * 只校验格式（数字、小数点唯一、小数位最多两位），不校验金额上限；
 * 超出上限的输入串由 parseAmountText 判为非法金额。
 *
 * @param {string} text 当前输入串
 * @param {string} key 按键
 * @returns {boolean}
 */
function canAcceptKey(text, key) {
  const current = typeof text === 'string' ? text : '';
  if (key === 'backspace' || key === 'clear') return true;
  if (key === '.') {
    return !current.includes('.');
  }
  if (typeof key !== 'string' || key.length !== 1 || !DIGITS.includes(key)) {
    return false;
  }
  const dotIndex = current.indexOf('.');
  if (dotIndex !== -1 && current.length - dotIndex - 1 >= 2) {
    // 小数位已满两位
    return false;
  }
  return true;
}

/**
 * 应用一次按键，返回新的输入串。
 * 非法按键（重复小数点、小数位已满、非数字字符）被忽略，返回原串。
 *
 * @param {string} text 当前输入串
 * @param {string} key 按键：'0'-'9' | '.' | 'backspace' | 'clear'
 * @returns {string} 新的输入串
 */
function applyKey(text, key) {
  const current = typeof text === 'string' ? text : '';

  if (key === 'clear') return '';
  if (key === 'backspace') return current.slice(0, -1);

  if (!canAcceptKey(current, key)) return current;
  return appendKey(current, key);
}

/**
 * 金额键盘状态机。
 */
class Keypad {
  constructor() {
    this.text = '';
  }

  /** 当前输入串（元） */
  getText() {
    return this.text;
  }

  /** 当前金额（整数分），非法/空输入返回 null */
  getAmountCents() {
    return parseAmountText(this.text);
  }

  /** 状态：'ok' 或 'invalid_amount' */
  getStatus() {
    return this.getAmountCents() === null ? INVALID_AMOUNT : OK;
  }

  /** 是否可保存（金额合法且大于 0） */
  isSubmittable() {
    const cents = this.getAmountCents();
    return cents !== null && cents > 0;
  }

  /**
   * 按下按键，返回当前状态快照。
   *
   * @param {string} key
   * @returns {{text: string, amount_cents: number|null, status: string}}
   */
  press(key) {
    this.text = applyKey(this.text, key);
    return this.snapshot();
  }

  /** 清空输入 */
  clear() {
    this.text = '';
    return this.snapshot();
  }

  /** 退格 */
  backspace() {
    return this.press('backspace');
  }

  /** 状态快照 */
  snapshot() {
    const cents = this.getAmountCents();
    return {
      text: this.text,
      amount_cents: cents,
      status: cents === null ? INVALID_AMOUNT : OK,
    };
  }
}

/**
 * 便捷函数：把一串按键依次应用，返回最终状态快照。
 *
 * @param {Array<string>|string} keys 按键序列（字符串时按字符拆分）
 * @returns {{text: string, amount_cents: number|null, status: string}}
 */
function pressKeys(keys) {
  const list = typeof keys === 'string' ? keys.split('') : keys || [];
  const keypad = new Keypad();
  let snapshot = keypad.snapshot();
  for (const key of list) {
    snapshot = keypad.press(key);
  }
  return snapshot;
}

/**
 * 便捷函数：把输入串直接解析为整数分，非法返回 null。
 *
 * @param {string} text
 * @returns {number|null}
 */
function toAmountCents(text) {
  return parseAmountText(text);
}

module.exports = {
  INVALID_AMOUNT,
  OK,
  Keypad,
  applyKey,
  canAcceptKey,
  parseAmountText,
  pressKeys,
  toAmountCents,
};
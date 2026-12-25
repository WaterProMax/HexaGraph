'use strict';

/**
 * 金额文本与“分”整数互转工具。
 *
 * 约定：金额一律以“分”为整数存储，展示时格式化为两位小数字符串。
 * 本模块只做字符串与整数分之间的无损转换，不涉及记录存储、不做统计求和，
 * 且全程使用整数除法与补零，不依赖浮点运算。
 */

/**
 * 把“分”整数转换为两位小数字符串，例如 3500 -> '35.00'。
 *
 * @param {number} cents 整数分（可为负）
 * @returns {string} 形如 '-35.00' / '0.05' 的两位小数字符串
 * @throws {TypeError} 入参不是安全整数时抛出
 */
function centsToText(cents) {
  if (typeof cents !== 'number' || !Number.isSafeInteger(cents)) {
    throw new TypeError('centsToText 需要整数分');
  }

  const sign = cents < 0 ? '-' : '';
  const abs = Math.abs(cents);
  const intPart = Math.floor(abs / 100);
  const fracPart = abs % 100;

  return sign + String(intPart) + '.' + String(fracPart).padStart(2, '0');
}

/**
 * 把两位小数的金额文本解析为整数分，例如 '35.00' -> 3500。
 * 非法输入（空串、非数字、小数位超过 2 位、负数）返回 null。
 *
 * @param {string} text 金额文本
 * @returns {number|null} 整数分，非法输入返回 null
 */
function textToCents(text) {
  if (typeof text !== 'string') return null;

  const trimmed = text.trim();
  if (trimmed === '') return null;

  // 只接受非负十进制数字，可带 1~2 位小数；不接受符号、千分位、科学计数法
  const match = /^(\d+)(?:\.(\d{1,2}))?$/.exec(trimmed);
  if (!match) return null;

  const intPart = match[1];
  const fracPart = match[2] === undefined ? '' : match[2];
  const paddedFrac = (fracPart + '00').slice(0, 2);

  const cents = Number(intPart + paddedFrac);
  if (!Number.isSafeInteger(cents)) return null;

  return cents === 0 ? 0 : cents;
}

module.exports = { centsToText, textToCents };
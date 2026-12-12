'use strict';

/**
 * 金额工具模块：金额一律以“分”为整数存储，显示时格式化为两位小数。
 * 所有运算均为整数运算，禁止 parseFloat 后累加浮点。
 */

const MAX_SAFE = Number.MAX_SAFE_INTEGER;

/**
 * 把用户输入的元（字符串或数字）解析为整数分。
 * 无法解析返回 null；小数位超过两位判为非法（返回 null）。
 *
 * @param {string|number} yuanInput
 * @returns {number|null} 整数分
 */
function toCents(yuanInput) {
  if (yuanInput === null || yuanInput === undefined) return null;

  let text;
  if (typeof yuanInput === 'number') {
    if (!Number.isFinite(yuanInput)) return null;
    // 用字符串表示避免浮点误差（如 0.1 + 0.2）
    text = String(yuanInput);
    if (/e/i.test(text)) {
      // 科学计数法：转成定点字符串
      text = yuanInput.toFixed(20).replace(/0+$/, '').replace(/\.$/, '');
    }
  } else if (typeof yuanInput === 'string') {
    text = yuanInput;
  } else {
    return null;
  }

  text = text.trim();
  if (text === '') return null;

  // 允许前导正负号、千分位逗号、货币符号与空白
  text = text.replace(/[\s,]/g, '').replace(/^[¥￥]/, '');

  const match = /^([+-]?)(\d*)(?:\.(\d*))?$/.exec(text);
  if (!match) return null;

  const sign = match[1] === '-' ? -1 : 1;
  const intPart = match[2] || '';
  const fracPart = match[3] === undefined ? '' : match[3];

  if (intPart === '' && fracPart === '') return null;
  if (fracPart.length > 2) return null;

  const paddedFrac = (fracPart + '00').slice(0, 2);
  const centsText = (intPart === '' ? '0' : intPart) + paddedFrac;

  const cents = Number(centsText);
  if (!Number.isSafeInteger(cents)) return null;

  const result = sign * cents;
  if (!Number.isSafeInteger(result)) return null;
  return result === 0 ? 0 : result;
}

/**
 * 把整数分格式化为两位小数字符串。
 *
 * @param {number} cents
 * @returns {string}
 */
function formatYuan(cents) {
  if (typeof cents !== 'number' || !Number.isSafeInteger(cents)) {
    throw new TypeError('formatYuan 需要整数分');
  }
  const sign = cents < 0 ? '-' : '';
  const abs = Math.abs(cents);
  const intPart = Math.floor(abs / 100);
  const fracPart = abs % 100;
  return sign + String(intPart) + '.' + String(fracPart).padStart(2, '0');
}

/**
 * 整数分求和。
 *
 * @param {Array<number>} list
 * @returns {number} 整数分合计
 */
function sumCents(list) {
  if (!Array.isArray(list)) {
    throw new TypeError('sumCents 需要数组');
  }
  let total = 0;
  for (const item of list) {
    if (typeof item !== 'number' || !Number.isSafeInteger(item)) {
      throw new TypeError('sumCents 的元素必须是整数分');
    }
    total += item;
    if (!Number.isSafeInteger(total)) {
      throw new RangeError('sumCents 合计超出安全整数范围');
    }
  }
  return total === 0 ? 0 : total;
}

module.exports = { toCents, formatYuan, sumCents };
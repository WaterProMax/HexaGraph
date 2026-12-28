'use strict';

/**
 * 概览金额工具：金额一律以“分”为整数存储与计算。
 *
 * 提供三个纯函数：
 *   - toCents(输入金额字符串或数字) -> 整数分（非法输入返回 null，绝不返回 NaN）
 *   - sumCents(分数组)             -> 整数分合计（整数累加，禁止浮点累加）
 *   - formatCents(分)              -> 两位小数字符串
 *
 * 全部计算只走整数，因此概览合计与逐笔求和在分位完全相等。
 */

/**
 * 把用户输入的元（字符串或数字）解析为整数分。
 * 无法解析返回 null；小数位超过两位判为非法（返回 null）。
 *
 * @param {string|number} input 金额（元）
 * @returns {number|null} 整数分
 */
function toCents(input) {
  if (input === null || input === undefined) return null;

  let text;
  if (typeof input === 'number') {
    if (!Number.isFinite(input)) return null;
    // 用字符串表示避免浮点误差（如 0.1 + 0.2）
    text = String(input);
    if (/e/i.test(text)) {
      // 科学计数法：转成定点字符串
      text = input.toFixed(20).replace(/0+$/, '').replace(/\.$/, '');
    }
  } else if (typeof input === 'string') {
    text = input;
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
 * 整数分求和。只做整数累加，绝不引入浮点误差。
 *
 * @param {Array<number>} list 整数分数组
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

/**
 * 把整数分格式化为两位小数字符串。
 *
 * @param {number} cents 整数分
 * @returns {string} 形如 "30.50" 的字符串
 */
function formatCents(cents) {
  if (typeof cents !== 'number' || !Number.isSafeInteger(cents)) {
    throw new TypeError('formatCents 需要整数分');
  }
  const sign = cents < 0 ? '-' : '';
  const abs = Math.abs(cents);
  const intPart = Math.floor(abs / 100);
  const fracPart = abs % 100;
  return sign + String(intPart) + '.' + String(fracPart).padStart(2, '0');
}

module.exports = { toCents, sumCents, formatCents };
'use strict';

/**
 * 手机号与学号脱敏工具（F-10 / N-07）。
 *
 * 按最小必要原则默认脱敏：
 * - 手机号保留前 3 位与后 4 位，中间以 * 替换；
 * - 学号保留前 2 位与后 2 位，中间以 * 替换；
 * - 空值（null / undefined / 空串）返回空串，任何输入都不抛异常。
 */

/**
 * 将输入规范化为字符串；空值返回空串。
 * @param {*} value
 * @returns {string}
 */
function toText(value) {
  if (value === null || value === undefined) {
    return '';
  }
  if (typeof value === 'string') {
    return value;
  }
  if (typeof value === 'number' || typeof value === 'bigint') {
    return String(value);
  }
  return '';
}

/**
 * 通用掩码：保留前 head 位与后 tail 位，中间以 * 替换。
 * 长度不足以同时保留前后部分时，整体以 * 替换（保持原长度）。
 * @param {*} value
 * @param {number} head
 * @param {number} tail
 * @returns {string}
 */
function maskMiddle(value, head, tail) {
  const text = toText(value);
  if (text === '') {
    return '';
  }
  const length = text.length;
  if (length <= head + tail) {
    return '*'.repeat(length);
  }
  return text.slice(0, head) + '*'.repeat(length - head - tail) + text.slice(length - tail);
}

/**
 * 手机号脱敏：保留前 3 后 4。
 * @param {*} phone
 * @returns {string}
 */
function maskPhone(phone) {
  return maskMiddle(phone, 3, 4);
}

/**
 * 学号脱敏：保留前 2 后 2。
 * @param {*} studentNo
 * @returns {string}
 */
function maskStudentNo(studentNo) {
  return maskMiddle(studentNo, 2, 2);
}

module.exports = {
  maskPhone,
  maskStudentNo,
};

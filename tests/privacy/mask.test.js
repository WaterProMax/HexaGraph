'use strict';

const test = require('node:test');
const assert = require('node:assert');

const { maskPhone, maskStudentNo } = require('../../src/privacy/mask.js');

/**
 * 断言掩码结果中不包含原始字符串的中间位片段。
 * 中间位片段（原始值去掉保留的前 head 位与后 tail 位）不应作为连续子串出现在掩码结果中。
 * @param {string} original
 * @param {string} masked
 * @param {number} head 保留的前缀位数
 * @param {number} tail 保留的后缀位数
 */
function assertNoMiddleDigits(original, masked, head, tail) {
  const middle = original.slice(head, original.length - tail);
  if (middle === '') {
    return;
  }
  assert.ok(
    !masked.includes(middle),
    `掩码结果 "${masked}" 不应包含原始中间位片段 "${middle}"（原始值 "${original}"）`,
  );
}

test('maskPhone 正常 11 位手机号：保留前 3 后 4，中间以 * 替换', () => {
  const phone = '13812345678';
  const masked = maskPhone(phone);
  assert.strictEqual(masked, '138****5678');
  assert.strictEqual(masked.length, phone.length);
  assert.notStrictEqual(masked, phone);
  assert.ok(!masked.includes(phone), '掩码输出不应包含完整手机号');
  assertNoMiddleDigits(phone, masked, 3, 4);
});

test('maskPhone 正常值：不同号码均不含原始中间位片段', () => {
  const cases = ['13900001111', '18699998888', '15012345678'];
  for (const phone of cases) {
    const masked = maskPhone(phone);
    assert.strictEqual(masked.slice(0, 3), phone.slice(0, 3));
    assert.strictEqual(masked.slice(-4), phone.slice(-4));
    assert.ok(!masked.includes(phone), `掩码输出不应包含完整手机号 ${phone}`);
    assertNoMiddleDigits(phone, masked, 3, 4);
  }
});

test('maskPhone 短值：长度不足以保留前后部分时整体掩码', () => {
  const cases = ['1', '12', '123', '1234', '12345', '1234567'];
  for (const phone of cases) {
    const masked = maskPhone(phone);
    assert.strictEqual(masked, '*'.repeat(phone.length));
    assert.ok(!masked.includes(phone), `掩码输出不应包含原始短值 ${phone}`);
    assert.ok(!/\d/.test(masked), `短值掩码不应残留数字：${masked}`);
  }
});

test('maskPhone 空值：null / undefined / 空串返回空串且不抛异常', () => {
  assert.strictEqual(maskPhone(null), '');
  assert.strictEqual(maskPhone(undefined), '');
  assert.strictEqual(maskPhone(''), '');
});

test('maskStudentNo 正常学号：保留前 2 后 2，中间以 * 替换', () => {
  const studentNo = '2023123456';
  const masked = maskStudentNo(studentNo);
  assert.strictEqual(masked, '20******56');
  assert.strictEqual(masked.length, studentNo.length);
  assert.notStrictEqual(masked, studentNo);
  assert.ok(!masked.includes(studentNo), '掩码输出不应包含完整学号');
  assertNoMiddleDigits(studentNo, masked, 2, 2);
});

test('maskStudentNo 正常值：不同学号均不含原始中间位片段', () => {
  const cases = ['20230001', 'S2023123456', '2021999999'];
  for (const studentNo of cases) {
    const masked = maskStudentNo(studentNo);
    assert.strictEqual(masked.slice(0, 2), studentNo.slice(0, 2));
    assert.strictEqual(masked.slice(-2), studentNo.slice(-2));
    assert.ok(!masked.includes(studentNo), `掩码输出不应包含完整学号 ${studentNo}`);
    assertNoMiddleDigits(studentNo, masked, 2, 2);
  }
});

test('maskStudentNo 短值：长度不足以保留前后部分时整体掩码', () => {
  const cases = ['1', '12', '123', '1234'];
  for (const studentNo of cases) {
    const masked = maskStudentNo(studentNo);
    assert.strictEqual(masked, '*'.repeat(studentNo.length));
    assert.ok(!masked.includes(studentNo), `掩码输出不应包含原始短值 ${studentNo}`);
    assert.ok(!/\d/.test(masked), `短值掩码不应残留数字：${masked}`);
  }
});

test('maskStudentNo 空值：null / undefined / 空串返回空串且不抛异常', () => {
  assert.strictEqual(maskStudentNo(null), '');
  assert.strictEqual(maskStudentNo(undefined), '');
  assert.strictEqual(maskStudentNo(''), '');
});

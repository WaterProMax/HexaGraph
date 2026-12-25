'use strict';

const test = require('node:test');
const assert = require('node:assert');

const {
  INVALID_AMOUNT,
  OK,
  Keypad,
  applyKey,
  canAcceptKey,
  parseAmountText,
  pressKeys,
  toAmountCents,
} = require('../src/panel/keypad.js');

test('输入 35 输出 3500 分', () => {
  const result = pressKeys(['3', '5']);
  assert.strictEqual(result.text, '35');
  assert.strictEqual(result.amount_cents, 3500);
  assert.strictEqual(result.status, OK);
});

test('输入 35.5 输出 3550 分', () => {
  const result = pressKeys(['3', '5', '.', '5']);
  assert.strictEqual(result.text, '35.5');
  assert.strictEqual(result.amount_cents, 3550);
  assert.strictEqual(result.status, OK);
});

test('输入 35.55 输出 3555 分', () => {
  const result = pressKeys('35.55');
  assert.strictEqual(result.amount_cents, 3555);
});

test('超过两位小数被拒绝：第三位小数按键被忽略', () => {
  const result = pressKeys(['1', '2', '.', '3', '4', '5']);
  assert.strictEqual(result.text, '12.34');
  assert.strictEqual(result.amount_cents, 1234);
  assert.strictEqual(canAcceptKey('12.34', '5'), false);
  assert.strictEqual(applyKey('12.34', '5'), '12.34');
});

test('直接解析超过两位小数的字符串返回 null', () => {
  assert.strictEqual(parseAmountText('1.234'), null);
  assert.strictEqual(toAmountCents('0.001'), null);
  assert.strictEqual(toAmountCents('35.555'), null);
});

test('空输入被拒绝，状态为 invalid_amount', () => {
  const keypad = new Keypad();
  const snapshot = keypad.snapshot();
  assert.strictEqual(snapshot.text, '');
  assert.strictEqual(snapshot.amount_cents, null);
  assert.strictEqual(snapshot.status, INVALID_AMOUNT);
  assert.strictEqual(keypad.getStatus(), INVALID_AMOUNT);
  assert.strictEqual(keypad.isSubmittable(), false);

  assert.strictEqual(parseAmountText(''), null);
  assert.strictEqual(toAmountCents(''), null);
  assert.strictEqual(pressKeys([]).status, INVALID_AMOUNT);
});

test('只有小数点时视为非法金额', () => {
  assert.strictEqual(parseAmountText('.'), null);
  assert.strictEqual(toAmountCents('.'), null);
  // 空输入按小数点自动补前导零
  assert.strictEqual(applyKey('', '.'), '0.');
  assert.strictEqual(toAmountCents('0.'), 0);
});

test('重复小数点被忽略', () => {
  assert.strictEqual(applyKey('3.5', '.'), '3.5');
  assert.strictEqual(pressKeys(['3', '.', '.', '5']).text, '3.5');
});

test('前导零处理：0 后输入数字替换前导零', () => {
  assert.strictEqual(applyKey('0', '5'), '5');
  assert.strictEqual(pressKeys(['0', '0', '7']).text, '7');
  assert.strictEqual(pressKeys(['0', '0', '7']).amount_cents, 700);
  // 0. 之后保留
  assert.strictEqual(applyKey('0.', '5'), '0.5');
  assert.strictEqual(pressKeys(['0', '.', '5']).amount_cents, 50);
  // 单个 0 合法
  assert.strictEqual(toAmountCents('0'), 0);
});

test('退格与清空', () => {
  const keypad = new Keypad();
  keypad.press('3');
  keypad.press('5');
  keypad.press('.');
  keypad.press('5');
  assert.strictEqual(keypad.getAmountCents(), 3550);
  keypad.backspace();
  assert.strictEqual(keypad.getText(), '35.');
  assert.strictEqual(keypad.getAmountCents(), 3500);
  keypad.backspace();
  assert.strictEqual(keypad.getText(), '35');
  keypad.clear();
  assert.strictEqual(keypad.getText(), '');
  assert.strictEqual(keypad.getAmountCents(), null);
  assert.strictEqual(keypad.getStatus(), INVALID_AMOUNT);
});

test('非法按键被忽略', () => {
  assert.strictEqual(applyKey('35', 'a'), '35');
  assert.strictEqual(applyKey('35', '-'), '35');
  assert.strictEqual(applyKey('35', ' '), '35');
  assert.strictEqual(applyKey('35', ''), '35');
  assert.strictEqual(applyKey('35', null), '35');
  assert.strictEqual(applyKey('35', undefined), '35');
  assert.strictEqual(canAcceptKey('35', 'x'), false);
});

test('非字符串输入串按空串处理', () => {
  assert.strictEqual(applyKey(null, '5'), '5');
  assert.strictEqual(applyKey(undefined, '5'), '5');
  assert.strictEqual(applyKey(123, '5'), '5');
});

test('金额始终是整数分，无浮点误差', () => {
  const cases = [
    ['0.1', 10],
    ['0.2', 20],
    ['0.01', 1],
    ['99.99', 9999],
    ['1234.56', 123456],
    ['7.5', 750],
  ];
  for (const [text, cents] of cases) {
    const value = toAmountCents(text);
    assert.strictEqual(value, cents, text);
    assert.ok(Number.isSafeInteger(value), text);
  }
  const sum = toAmountCents('0.1') + toAmountCents('0.2');
  assert.strictEqual(sum, 30);
});

test('isSubmittable 要求金额大于 0', () => {
  const keypad = new Keypad();
  assert.strictEqual(keypad.isSubmittable(), false);
  keypad.press('0');
  assert.strictEqual(keypad.getAmountCents(), 0);
  assert.strictEqual(keypad.isSubmittable(), false);
  keypad.press('5');
  assert.strictEqual(keypad.getAmountCents(), 500);
  assert.strictEqual(keypad.isSubmittable(), true);
});

test('超出安全整数范围的金额被拒绝', () => {
  const huge = '9'.repeat(20);
  assert.strictEqual(parseAmountText(huge), null);
  const keypad = new Keypad();
  for (const ch of huge) keypad.press(ch);
  assert.strictEqual(keypad.getAmountCents(), null);
  assert.strictEqual(keypad.getStatus(), INVALID_AMOUNT);
});

test('pressKeys 支持字符串与数组两种入参', () => {
  assert.deepStrictEqual(pressKeys('35'), pressKeys(['3', '5']));
  assert.strictEqual(pressKeys('35').amount_cents, 3500);
});
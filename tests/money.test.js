'use strict';

const test = require('node:test');
const assert = require('node:assert');

const { toCents, formatYuan, sumCents } = require('../src/money.js');

test('35 元解析为 3500 分', () => {
  assert.strictEqual(toCents('35'), 3500);
  assert.strictEqual(toCents(35), 3500);
  assert.strictEqual(toCents('35.00'), 3500);
});

test('0.1 元 + 0.2 元求和等于 30 分（无浮点误差）', () => {
  const a = toCents('0.1');
  const b = toCents('0.2');
  assert.strictEqual(a, 10);
  assert.strictEqual(b, 20);
  assert.strictEqual(a + b, 30);
  assert.strictEqual(sumCents([a, b]), 30);
  // 直接对浮点求和会得到 0.30000000000000004，这里必须严格等于 30
  assert.strictEqual(sumCents([toCents(0.1), toCents(0.2)]), 30);
  assert.strictEqual(formatYuan(sumCents([a, b])), '0.30');
});

test('formatYuan(3500) 返回 "35.00"', () => {
  assert.strictEqual(formatYuan(3500), '35.00');
  assert.strictEqual(formatYuan(0), '0.00');
  assert.strictEqual(formatYuan(5), '0.05');
  assert.strictEqual(formatYuan(123456), '1234.56');
  assert.strictEqual(formatYuan(-3500), '-35.00');
});

test('非法输入返回 null', () => {
  assert.strictEqual(toCents(''), null);
  assert.strictEqual(toCents('   '), null);
  assert.strictEqual(toCents('abc'), null);
  assert.strictEqual(toCents('1.234'), null);
  assert.strictEqual(toCents('0.001'), null);
  assert.strictEqual(toCents(null), null);
  assert.strictEqual(toCents(undefined), null);
  assert.strictEqual(toCents(NaN), null);
  assert.strictEqual(toCents(Infinity), null);
  assert.strictEqual(toCents({}), null);
});

test('解析与格式化往返一致，逐笔求和与合计在分位完全相等', () => {
  const inputs = ['0.01', '0.1', '0.2', '35', '35.00', '99.99', '1234.56', '7.5'];
  const cents = inputs.map((v) => toCents(v));
  for (const c of cents) {
    assert.ok(Number.isSafeInteger(c), '解析结果必须是整数分');
  }
  const total = sumCents(cents);
  assert.strictEqual(total, 1 + 10 + 20 + 3500 + 3500 + 9999 + 123456 + 750);
  assert.strictEqual(formatYuan(total), '1412.36');
  // 逐笔格式化后再解析，合计仍相等
  const roundTrip = sumCents(cents.map((c) => toCents(formatYuan(c))));
  assert.strictEqual(roundTrip, total);
});
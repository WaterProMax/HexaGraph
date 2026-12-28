'use strict';

const test = require('node:test');
const assert = require('node:assert');

const { toCents, sumCents, formatCents } = require('../src/summary/money.js');

test('导出 toCents / sumCents / formatCents 三个纯函数', () => {
  assert.strictEqual(typeof toCents, 'function');
  assert.strictEqual(typeof sumCents, 'function');
  assert.strictEqual(typeof formatCents, 'function');
});

test('toCents 把元解析为整数分', () => {
  assert.strictEqual(toCents('35'), 3500);
  assert.strictEqual(toCents(35), 3500);
  assert.strictEqual(toCents('35.00'), 3500);
  assert.strictEqual(toCents('0.01'), 1);
  assert.strictEqual(toCents('0.1'), 10);
  assert.strictEqual(toCents(0.2), 20);
  assert.strictEqual(toCents('99.99'), 9999);
  assert.strictEqual(toCents('1234.56'), 123456);
  assert.strictEqual(toCents('7.5'), 750);
  assert.strictEqual(toCents('.5'), 50);
  assert.strictEqual(toCents('¥12.30'), 1230);
  assert.strictEqual(toCents('1,234.56'), 123456);
  assert.strictEqual(toCents('-3.05'), -305);
  assert.ok(Number.isSafeInteger(toCents('1234.56')));
});

test('0.1 + 0.2 类场景：分位求和严格等于 30，无浮点误差', () => {
  const a = toCents('0.1');
  const b = toCents('0.2');
  assert.strictEqual(a, 10);
  assert.strictEqual(b, 20);
  assert.strictEqual(sumCents([a, b]), 30);
  // 直接对浮点求和会得到 0.30000000000000004，这里必须严格等于 30
  assert.strictEqual(sumCents([toCents(0.1), toCents(0.2)]), 30);
  assert.strictEqual(formatCents(sumCents([a, b])), '0.30');
  // 0.1 累加十次仍是 1.00，而不是 0.9999999999999999
  const ten = new Array(10).fill(toCents('0.1'));
  assert.strictEqual(sumCents(ten), 100);
  assert.strictEqual(formatCents(sumCents(ten)), '1.00');
});

test('sumCents([10, 20]) 返回 30', () => {
  assert.strictEqual(sumCents([10, 20]), 30);
  assert.strictEqual(sumCents([]), 0);
  assert.strictEqual(sumCents([0]), 0);
  assert.strictEqual(sumCents([-100, 100]), 0);
  assert.strictEqual(sumCents([5, -3]), 2);
});

test('零值：toCents / sumCents / formatCents 均正确处理 0', () => {
  assert.strictEqual(toCents('0'), 0);
  assert.strictEqual(toCents(0), 0);
  assert.strictEqual(toCents('0.00'), 0);
  assert.strictEqual(toCents('-0.00'), 0);
  assert.strictEqual(Object.is(toCents('-0.00'), -0), false);
  assert.strictEqual(sumCents([0, 0, 0]), 0);
  assert.strictEqual(formatCents(0), '0.00');
});

test('formatCents(3050) 返回 "30.50"', () => {
  assert.strictEqual(formatCents(3050), '30.50');
  assert.strictEqual(formatCents(3500), '35.00');
  assert.strictEqual(formatCents(5), '0.05');
  assert.strictEqual(formatCents(50), '0.50');
  assert.strictEqual(formatCents(123456), '1234.56');
  assert.strictEqual(formatCents(-3050), '-30.50');
  assert.strictEqual(formatCents(-5), '-0.05');
});

test('大额：安全整数上限附近仍精确', () => {
  const big = 9007199254740991; // Number.MAX_SAFE_INTEGER
  assert.strictEqual(toCents('90071992547409.91'), big);
  assert.strictEqual(formatCents(big), '90071992547409.91');
  assert.strictEqual(sumCents([big - 1, 1]), big);
  // 超出安全整数范围应被拒绝
  assert.strictEqual(toCents('90071992547409.92'), null);
  assert.throws(() => sumCents([big, 1]), RangeError);
  // 大额多笔相加与逐笔分位相加完全一致
  const parts = ['1000000.01', '2000000.02', '3000000.03', '0.94'];
  const cents = parts.map((v) => toCents(v));
  assert.deepStrictEqual(cents, [100000001, 200000002, 300000003, 94]);
  assert.strictEqual(sumCents(cents), 600000100);
  assert.strictEqual(formatCents(sumCents(cents)), '6000001.00');
});

test('非法金额输入被拒绝（返回 null，而不是 NaN）', () => {
  const bad = [
    '',
    '   ',
    'abc',
    '1.234',
    '0.001',
    '1.2.3',
    '--1',
    '1e3',
    null,
    undefined,
    NaN,
    Infinity,
    -Infinity,
    {},
    [],
    true,
    () => 1,
  ];
  for (const value of bad) {
    const result = toCents(value);
    assert.strictEqual(result, null, `toCents(${String(value)}) 应为 null`);
    assert.strictEqual(Number.isNaN(result), false, '不得返回 NaN');
  }
});

test('sumCents 拒绝非整数分元素与非数组输入', () => {
  assert.throws(() => sumCents('10'), TypeError);
  assert.throws(() => sumCents(null), TypeError);
  assert.throws(() => sumCents([1.5]), TypeError);
  assert.throws(() => sumCents([NaN]), TypeError);
  assert.throws(() => sumCents(['10']), TypeError);
  assert.throws(() => sumCents([Infinity]), TypeError);
});

test('formatCents 拒绝非整数分输入', () => {
  assert.throws(() => formatCents(1.5), TypeError);
  assert.throws(() => formatCents('3050'), TypeError);
  assert.throws(() => formatCents(NaN), TypeError);
  assert.throws(() => formatCents(null), TypeError);
});

test('多笔相加结果与逐笔分位相加完全一致', () => {
  const inputs = ['0.01', '0.1', '0.2', '35', '35.00', '99.99', '1234.56', '7.5'];
  const cents = inputs.map((v) => toCents(v));
  for (const c of cents) {
    assert.ok(Number.isSafeInteger(c), '解析结果必须是整数分');
  }
  const total = sumCents(cents);
  assert.strictEqual(total, 1 + 10 + 20 + 3500 + 3500 + 9999 + 123456 + 750);
  assert.strictEqual(formatCents(total), '1412.36');

  // 逐笔分位相加（手工累加）与 sumCents 完全相等
  let manual = 0;
  for (const c of cents) manual += c;
  assert.strictEqual(total, manual);

  // 逐笔格式化后再解析，合计仍相等
  const roundTrip = sumCents(cents.map((c) => toCents(formatCents(c))));
  assert.strictEqual(roundTrip, total);

  // 概览合计与逐笔求和在分位完全相等
  assert.strictEqual(formatCents(sumCents(cents)), formatCents(manual));
});

test('随机多笔金额：整数求和与逐笔分位累加恒等', () => {
  let seed = 42;
  const next = () => {
    seed = (seed * 1103515245 + 12345) % 2147483648;
    return seed;
  };
  for (let round = 0; round < 50; round += 1) {
    const count = 1 + (next() % 20);
    const cents = [];
    for (let i = 0; i < count; i += 1) {
      cents.push(next() % 1000000);
    }
    let manual = 0;
    for (const c of cents) manual += c;
    assert.strictEqual(sumCents(cents), manual);
    assert.strictEqual(formatCents(sumCents(cents)), formatCents(manual));
  }
});
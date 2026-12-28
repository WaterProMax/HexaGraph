'use strict';

const test = require('node:test');
const assert = require('node:assert');

const {
  today,
  initDate,
  setDate,
  monthOf,
  isValidDate,
  isFutureDate,
  ERROR_CODES
} = require('../src/panel/date.js');

/** 固定“当前时间”：2024-03-20 12:00 本地时间 */
const NOW = new Date(2024, 2, 20, 12, 0, 0);

test('初始化默认返回今天（YYYY-MM-DD）', () => {
  const real = new Date();
  const expected =
    String(real.getFullYear()).padStart(4, '0') +
    '-' +
    String(real.getMonth() + 1).padStart(2, '0') +
    '-' +
    String(real.getDate()).padStart(2, '0');
  assert.strictEqual(today(), expected);
  assert.match(today(), /^\d{4}-\d{2}-\d{2}$/);

  const init = initDate();
  assert.strictEqual(init.date, expected);
  assert.strictEqual(init.month, expected.slice(0, 7));
});

test('注入当前时间时初始化返回该天', () => {
  assert.strictEqual(today(NOW), '2024-03-20');
  assert.deepStrictEqual(initDate(NOW), { date: '2024-03-20', month: '2024-03' });
  // 毫秒时间戳同样可用
  assert.strictEqual(today(NOW.getTime()), '2024-03-20');
});

test('上月 15 日回选后归入上一月 YYYY-MM', () => {
  assert.deepStrictEqual(setDate('2024-02-15', NOW), {
    date: '2024-02-15',
    month: '2024-02'
  });
  // 跨年回选
  assert.deepStrictEqual(setDate('2023-12-15', NOW), {
    date: '2023-12-15',
    month: '2023-12'
  });
  // 今天本身允许
  assert.deepStrictEqual(setDate('2024-03-20', NOW), {
    date: '2024-03-20',
    month: '2024-03'
  });
});

test('过去任意日期都被接受并归入所属月份', () => {
  const cases = [
    ['2024-03-01', '2024-03'],
    ['2024-01-31', '2024-01'],
    ['2020-02-29', '2020-02'],
    ['1999-12-31', '1999-12'],
    ['1970-01-01', '1970-01']
  ];
  for (const [date, month] of cases) {
    const result = setDate(date, NOW);
    assert.deepStrictEqual(result, { date, month }, date + ' 应归入 ' + month);
  }
});

test('未来日期被拒绝', () => {
  const tomorrow = setDate('2024-03-21', NOW);
  assert.strictEqual(tomorrow.error, ERROR_CODES.FUTURE_DATE);
  assert.strictEqual(tomorrow.field, 'date');
  assert.strictEqual(tomorrow.date, undefined);
  assert.strictEqual(tomorrow.month, undefined);

  assert.strictEqual(setDate('2024-04-01', NOW).error, ERROR_CODES.FUTURE_DATE);
  assert.strictEqual(setDate('2025-01-01', NOW).error, ERROR_CODES.FUTURE_DATE);
  assert.strictEqual(isFutureDate('2024-03-21', NOW), true);
  assert.strictEqual(isFutureDate('2024-03-20', NOW), false);
});

test('非法日期被拒绝', () => {
  const bad = ['', '2024-3-1', '2024-13-01', '2024-02-30', '2023-02-29', 'abc', null, undefined, 20240320];
  for (const value of bad) {
    const result = setDate(value, NOW);
    assert.strictEqual(result.error, ERROR_CODES.INVALID_DATE, String(value));
    assert.strictEqual(result.field, 'date');
  }
  assert.strictEqual(isValidDate('2024-02-29'), true);
  assert.strictEqual(isValidDate('2023-02-29'), false);
  assert.strictEqual(monthOf('2024-02-15'), '2024-02');
  assert.strictEqual(monthOf('bad'), null);
});

test('月份格式恒为 YYYY-MM 且与日期前缀一致', () => {
  const result = setDate('2024-02-15', NOW);
  assert.match(result.month, /^\d{4}-\d{2}$/);
  assert.strictEqual(result.month, result.date.slice(0, 7));
});
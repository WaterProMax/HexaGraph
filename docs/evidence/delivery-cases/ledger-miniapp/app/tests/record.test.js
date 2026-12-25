'use strict';

const test = require('node:test');
const assert = require('node:assert');

const { createRecord } = require('../src/record.js');

/** 构造一份合法输入 */
function baseInput(overrides) {
  return Object.assign(
    {
      date: '2024-02-29',
      type: 'expense',
      amount_cents: 100,
      category_id: 'food',
      note: '午餐'
    },
    overrides
  );
}

/** 断言是失败结构（error/field 存在，且不含 record） */
function assertFailure(result, expectedError, expectedField) {
  assert.ok(result && typeof result === 'object', '失败结果必须是对象');
  assert.strictEqual(result.record, undefined, '失败结果不能包含 record');
  assert.strictEqual(result.error, expectedError);
  assert.strictEqual(result.field, expectedField);
}

/** 断言是成功结构（只有 record，无 error） */
function assertSuccess(result) {
  assert.ok(result && typeof result === 'object', '成功结果必须是对象');
  assert.strictEqual(result.error, undefined, '成功结果不能包含 error');
  assert.ok(result.record && typeof result.record === 'object', '成功结果必须包含 record');
  return result.record;
}

test('100 分原样返回 100（不再按元换算）', () => {
  const record = assertSuccess(createRecord(baseInput({ amount_cents: 100 })));
  assert.strictEqual(record.amount_cents, 100);
});

test('合法金额：1 分与安全整数上限均通过', () => {
  assert.strictEqual(assertSuccess(createRecord(baseInput({ amount_cents: 1 }))).amount_cents, 1);
  const big = Number.MAX_SAFE_INTEGER;
  assert.strictEqual(
    assertSuccess(createRecord(baseInput({ amount_cents: big }))).amount_cents,
    big
  );
});

test('非法金额返回 invalid_amount 且 field=amount_cents', () => {
  const badAmounts = [
    '100',
    'abc',
    100.5,
    0.5,
    0,
    -1,
    -100,
    NaN,
    Infinity,
    -Infinity,
    Number.MAX_SAFE_INTEGER + 1,
    undefined,
    null,
    {},
    [],
    true
  ];
  for (const amount of badAmounts) {
    const result = createRecord(baseInput({ amount_cents: amount }));
    assertFailure(result, 'invalid_amount', 'amount_cents');
  }
});

test('合法日期：普通日期与闰日', () => {
  for (const date of ['2024-02-29', '2023-01-01', '2023-12-31', '2000-02-29']) {
    const record = assertSuccess(createRecord(baseInput({ date })));
    assert.strictEqual(record.date, date);
  }
});

test('非法日期返回 invalid_date 且 field=date', () => {
  const badDates = [
    '2023-02-29', // 非闰年
    '1900-02-29', // 世纪非闰年
    '2023-13-01',
    '2023-00-10',
    '2023-04-31',
    '2023-1-1',
    '2023/01/01',
    '20230101',
    '',
    '2023-01-01T00:00:00Z',
    20230101,
    null,
    undefined
  ];
  for (const date of badDates) {
    const result = createRecord(baseInput({ date }));
    assertFailure(result, 'invalid_date', 'date');
  }
});

test('合法 type：expense / income', () => {
  assert.strictEqual(assertSuccess(createRecord(baseInput({ type: 'expense' }))).type, 'expense');
  assert.strictEqual(assertSuccess(createRecord(baseInput({ type: 'income' }))).type, 'income');
});

test('非法 type 返回 invalid_type 且 field=type', () => {
  for (const type of ['EXPENSE', 'transfer', '', null, undefined, 1, {}]) {
    const result = createRecord(baseInput({ type }));
    assertFailure(result, 'invalid_type', 'type');
  }
});

test('非法 category_id 返回 invalid_category 且 field=category_id', () => {
  for (const category_id of ['', '   ', null, undefined, 123, {}, []]) {
    const result = createRecord(baseInput({ category_id }));
    assertFailure(result, 'invalid_category', 'category_id');
  }
});

test('省略 id 时生成非空字符串，连续创建不冲突', () => {
  const ids = new Set();
  for (let i = 0; i < 200; i += 1) {
    const record = assertSuccess(createRecord(baseInput()));
    assert.strictEqual(typeof record.id, 'string');
    assert.ok(record.id.length > 0);
    ids.add(record.id);
  }
  assert.strictEqual(ids.size, 200, '连续创建的 id 必须互不相同');
});

test('有效显式 id 原样保留', () => {
  const record = assertSuccess(createRecord(baseInput({ id: 'rec-abc-123' })));
  assert.strictEqual(record.id, 'rec-abc-123');
});

test('非法显式 id 返回 invalid_id 且 field=id', () => {
  for (const id of ['', '   ', 123, {}, [], true, null]) {
    const result = createRecord(baseInput({ id }));
    assertFailure(result, 'invalid_id', 'id');
  }
});

test('省略 note 时为空字符串', () => {
  const input = baseInput();
  delete input.note;
  const record = assertSuccess(createRecord(input));
  assert.strictEqual(record.note, '');
});

test('note 恰好 50 个中文通过，51 个返回 note_too_long', () => {
  const ok = '字'.repeat(50);
  assert.strictEqual(assertSuccess(createRecord(baseInput({ note: ok }))).note, ok);

  const tooLong = '字'.repeat(51);
  assertFailure(createRecord(baseInput({ note: tooLong })), 'note_too_long', 'note');
});

test('note 按码点计数：50 个 emoji 通过，51 个返回 note_too_long', () => {
  const emoji = '😀';
  const ok = emoji.repeat(50);
  assert.strictEqual(assertSuccess(createRecord(baseInput({ note: ok }))).note, ok);

  const tooLong = emoji.repeat(51);
  assertFailure(createRecord(baseInput({ note: tooLong })), 'note_too_long', 'note');
});

test('note 原样保留空白，不静默截断', () => {
  const note = '  前后有空格  ';
  assert.strictEqual(assertSuccess(createRecord(baseInput({ note }))).note, note);
});

test('非字符串 note 返回 invalid_note 且 field=note', () => {
  for (const note of [123, {}, [], true, null]) {
    assertFailure(createRecord(baseInput({ note })), 'invalid_note', 'note');
  }
});

test('不修改输入对象', () => {
  const input = baseInput({ note: '  保留  ' });
  const snapshot = JSON.parse(JSON.stringify(input));
  createRecord(input);
  assert.deepStrictEqual(input, snapshot);
});

test('成功结构只含约定字段', () => {
  const record = assertSuccess(createRecord(baseInput()));
  assert.deepStrictEqual(Object.keys(record).sort(), [
    'amount_cents',
    'category_id',
    'date',
    'id',
    'note',
    'type'
  ]);
});

test('非对象输入返回 invalid_input 失败结构', () => {
  for (const input of [null, undefined, 42, 'str', [], true]) {
    const result = createRecord(input);
    assert.ok(result && typeof result === 'object');
    assert.strictEqual(result.record, undefined);
    assert.strictEqual(result.error, 'invalid_input');
    assert.strictEqual(typeof result.field, 'string');
  }
});
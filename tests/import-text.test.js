'use strict';

/**
 * 粘贴文本整体覆盖恢复（F-10 / C8 / C2）行为测试。
 *
 * 覆盖点：
 *   1. 全部合法：restoredCount 等于记录条数，C2 只被调用一次，
 *      且写入内容与原文逐字段一致（日期、收支、金额分、分类、备注）；
 *   2. 字段缺失 / 金额非法 / 备注超 50 字 / 收支取值非法 / 中间空行 / 空文本：
 *      返回 invalid_format，且不调用任何写入（存储条数保持不变）；
 *   3. C2 返回 error 或抛异常：返回 storage_write_failed；
 *   4. 注入存储路径：写入目标就是调用方注入的 storage（C2 由它执行）；
 *   5. 默认存储回退路径：未注入 storage 时回退到 src/record-store.js 的 restoreRecords，
 *      真实落盘后可用 queryRecords 读回，且非法文本不改变已有记录条数；
 *   6. 末尾空行被丢弃（含 CRLF 文本），不影响恢复条数。
 *
 * 说明：全部断言针对真实业务模块 src/records/import-text.js；
 * 存储对象通过参数注入，用例之间用 adapter.removeItem('records') 隔离数据。
 */

const test = require('node:test');
const assert = require('node:assert');

const { importText } = require('../src/records/import-text.js');
const { DELIMITER, LINE_SEPARATOR } = require('../src/records/export-format.js');

const STORE_PATH = require.resolve('../src/record-store.js');
const ADAPTER_PATH = require.resolve('../src/storage/adapter.js');

/**
 * 构造一行合法文本：日期、收支、金额、分类、备注。
 *
 * @param {object} fields 字段
 * @returns {string}
 */
function makeLine(fields) {
  const f = Object.assign(
    {
      date: '2024-03-01',
      type: '支出',
      amount: '12.34',
      category: 'food',
      note: '午餐'
    },
    fields
  );
  return [f.date, f.type, f.amount, f.category, f.note].join(DELIMITER);
}

/**
 * 构造一个记录 C2 调用情况的假存储。
 *
 * @param {*} result restoreRecords 的返回值（或抛出的异常）
 * @param {boolean} [shouldThrow] 是否抛出 result
 * @returns {{storage: object, calls: Array<Array<object>>}}
 */
function makeStorage(result, shouldThrow) {
  const calls = [];
  const storage = {
    restoreRecords: async (records) => {
      calls.push(records);
      if (shouldThrow) throw result;
      return result;
    }
  };
  return { storage, calls };
}

/** 清空底层存储，保证用例之间互不影响。 */
async function resetStorage() {
  const adapter = require(ADAPTER_PATH);
  await adapter.removeItem('records');
}

test('全部合法时 restoredCount 等于记录条数且 C2 只被调用一次', async () => {
  const text = [
    makeLine({ date: '2024-03-01', type: '支出', amount: '12.34', category: 'food', note: '午餐' }),
    makeLine({ date: '2024-03-02', type: '收入', amount: '5000.00', category: 'salary', note: '工资' }),
    makeLine({ date: '2024-03-03', type: '支出', amount: '0.01', category: 'snack', note: '' })
  ].join(LINE_SEPARATOR);

  const { storage, calls } = makeStorage({ restored_count: 3 });

  const result = await importText(storage, text);

  assert.deepStrictEqual(result, { ok: true, restoredCount: 3 }, '成功结果必须只含 ok 与 restoredCount');
  assert.strictEqual(calls.length, 1, 'C2 覆盖恢复接口只能被调用一次');

  const written = calls[0];
  assert.ok(Array.isArray(written), 'C2 入参必须是记录数组');
  assert.strictEqual(written.length, 3, '写入条数必须等于记录条数');

  // 逐条核对字段映射：中文收支 → expense / income，金额文本 → 整数分
  assert.strictEqual(written[0].date, '2024-03-01');
  assert.strictEqual(written[0].type, 'expense');
  assert.strictEqual(written[0].amount_cents, 1234);
  assert.strictEqual(written[0].category_id, 'food');
  assert.strictEqual(written[0].note, '午餐');

  assert.strictEqual(written[1].date, '2024-03-02');
  assert.strictEqual(written[1].type, 'income');
  assert.strictEqual(written[1].amount_cents, 500000);
  assert.strictEqual(written[1].category_id, 'salary');
  assert.strictEqual(written[1].note, '工资');

  assert.strictEqual(written[2].date, '2024-03-03');
  assert.strictEqual(written[2].type, 'expense');
  assert.strictEqual(written[2].amount_cents, 1);
  assert.strictEqual(written[2].category_id, 'snack');
  assert.strictEqual(written[2].note, '');
});

test('恢复后各字段与原数据完全一致（含 50 字备注边界）', async () => {
  const note50 = '备'.repeat(50);
  const original = [
    { date: '2024-07-15', type: '支出', amount: '0.99', category: 'c1', note: note50 },
    { date: '2024-07-16', type: '收入', amount: '123456.78', category: 'c2', note: '含空格 的备注' }
  ];
  const text = original.map((o) => makeLine(o)).join(LINE_SEPARATOR);

  const { storage, calls } = makeStorage({ restored_count: original.length });
  const result = await importText(storage, text);

  assert.deepStrictEqual(result, { ok: true, restoredCount: original.length });
  assert.strictEqual(calls.length, 1);

  const written = calls[0];
  assert.strictEqual(written.length, original.length, '恢复后记录条数必须与原数据一致');

  const expected = [
    { date: '2024-07-15', type: 'expense', amount_cents: 99, category_id: 'c1', note: note50 },
    { date: '2024-07-16', type: 'income', amount_cents: 12345678, category_id: 'c2', note: '含空格 的备注' }
  ];

  for (let i = 0; i < expected.length; i += 1) {
    const actual = written[i];
    const exp = expected[i];
    assert.strictEqual(actual.date, exp.date, '第 ' + i + ' 条日期必须一致');
    assert.strictEqual(actual.type, exp.type, '第 ' + i + ' 条收支必须一致');
    assert.strictEqual(actual.amount_cents, exp.amount_cents, '第 ' + i + ' 条金额（分）必须一致');
    assert.strictEqual(actual.category_id, exp.category_id, '第 ' + i + ' 条分类必须一致');
    assert.strictEqual(actual.note, exp.note, '第 ' + i + ' 条备注必须一致');
    assert.strictEqual(typeof actual.id, 'string', '记录必须带 id');
    assert.ok(actual.id.length > 0, '记录 id 不能为空');
  }
});

test('末尾空行被丢弃，不影响恢复条数', async () => {
  const text =
    makeLine({ date: '2024-04-01', note: 'A' }) +
    LINE_SEPARATOR +
    makeLine({ date: '2024-04-02', note: 'B' }) +
    LINE_SEPARATOR +
    LINE_SEPARATOR;

  const { storage, calls } = makeStorage({ restored_count: 2 });
  const result = await importText(storage, text);

  assert.strictEqual(result.ok, true);
  assert.strictEqual(result.restoredCount, 2);
  assert.strictEqual(calls.length, 1);
  assert.strictEqual(calls[0].length, 2, '末尾空行不能被当作记录');
});

test('CRLF 文本可正常恢复', async () => {
  const text =
    makeLine({ date: '2024-05-01', note: 'A' }) +
    '\r\n' +
    makeLine({ date: '2024-05-02', note: 'B' }) +
    '\r\n';

  const { storage, calls } = makeStorage({ restored_count: 2 });
  const result = await importText(storage, text);

  assert.strictEqual(result.ok, true);
  assert.strictEqual(result.restoredCount, 2);
  assert.strictEqual(calls[0].length, 2);
  assert.strictEqual(calls[0][1].note, 'B');
});

test('字段缺失时返回 invalid_format 且不调用任何写入', async () => {
  const cases = [
    // 只有 4 个字段（缺备注）
    ['2024-03-01', '支出', '1.00', 'food'].join(DELIMITER),
    // 只有 3 个字段（缺分类与备注）
    ['2024-03-01', '支出', '1.00'].join(DELIMITER),
    // 只有 1 个字段
    '2024-03-01',
    // 6 个字段（多出字段）
    ['2024-03-01', '支出', '1.00', 'food', '备注', '多余'].join(DELIMITER)
  ];

  for (const line of cases) {
    const { storage, calls } = makeStorage({ restored_count: 1 });
    const result = await importText(storage, line);

    assert.deepStrictEqual(
      result,
      { ok: false, error: 'invalid_format' },
      '字段缺失/多余必须返回 invalid_format：' + JSON.stringify(line)
    );
    assert.strictEqual(calls.length, 0, '非法文本不能调用任何写入接口');
  }
});

test('金额非法时返回 invalid_format 且不调用任何写入', async () => {
  const badAmounts = ['abc', '', '1.234', '-1.00', '1,000.00', '1e3', '  ', '12.3.4'];

  for (const amount of badAmounts) {
    const { storage, calls } = makeStorage({ restored_count: 1 });
    const result = await importText(storage, makeLine({ amount }));

    assert.deepStrictEqual(
      result,
      { ok: false, error: 'invalid_format' },
      '金额非法必须返回 invalid_format：' + JSON.stringify(amount)
    );
    assert.strictEqual(calls.length, 0, '金额非法不能调用任何写入接口');
  }
});

test('备注超 50 字时返回 invalid_format 且不调用任何写入', async () => {
  const tooLongNotes = ['备'.repeat(51), '备'.repeat(80), '😀'.repeat(51)];

  for (const note of tooLongNotes) {
    const { storage, calls } = makeStorage({ restored_count: 1 });
    const result = await importText(storage, makeLine({ note }));

    assert.deepStrictEqual(
      result,
      { ok: false, error: 'invalid_format' },
      '备注超 50 字必须返回 invalid_format（长度 ' + Array.from(note).length + '）'
    );
    assert.strictEqual(calls.length, 0, '备注超长不能调用任何写入接口');
  }
});

test('收支取值非法时返回 invalid_format 且不调用任何写入', async () => {
  const badTypes = ['转账', 'expense', 'income', '支出 ', '', '收'];

  for (const type of badTypes) {
    const { storage, calls } = makeStorage({ restored_count: 1 });
    const result = await importText(storage, makeLine({ type }));

    assert.deepStrictEqual(
      result,
      { ok: false, error: 'invalid_format' },
      '收支取值非法必须返回 invalid_format：' + JSON.stringify(type)
    );
    assert.strictEqual(calls.length, 0, '收支非法不能调用任何写入接口');
  }
});

test('任一行非法时返回 invalid_format 且不调用任何写入', async () => {
  const invalidTexts = [
    // 第二行字段数不足
    makeLine({ note: 'A' }) + LINE_SEPARATOR + ['2024-03-02', '支出', '1.00'].join(DELIMITER),
    // 第二行收支非法
    makeLine({ note: 'A' }) + LINE_SEPARATOR + makeLine({ type: '转账', note: 'B' }),
    // 第二行金额非法
    makeLine({ note: 'A' }) + LINE_SEPARATOR + makeLine({ amount: 'abc', note: 'B' }),
    // 第二行备注超 50 字
    makeLine({ note: 'A' }) + LINE_SEPARATOR + makeLine({ note: '备'.repeat(51) }),
    // 第二行日期非法（记录模型校验失败）
    makeLine({ note: 'A' }) + LINE_SEPARATOR + makeLine({ date: '2024-02-30', note: 'B' }),
    // 第二行分类为空（记录模型校验失败）
    makeLine({ note: 'A' }) + LINE_SEPARATOR + makeLine({ category: '', note: 'B' }),
    // 中间空行
    makeLine({ note: 'A' }) + LINE_SEPARATOR + '' + LINE_SEPARATOR + makeLine({ note: 'B' }),
    // 空文本
    '',
    // 只有换行
    LINE_SEPARATOR,
    // 非字符串
    null,
    undefined,
    123
  ];

  for (const text of invalidTexts) {
    const { storage, calls } = makeStorage({ restored_count: 1 });
    const result = await importText(storage, text);

    assert.deepStrictEqual(
      result,
      { ok: false, error: 'invalid_format' },
      '非法文本必须返回 invalid_format：' + JSON.stringify(text)
    );
    assert.strictEqual(calls.length, 0, '非法文本不能调用任何写入接口（避免半覆盖）');
  }
});

test('C2 返回 error 时返回 storage_write_failed', async () => {
  const text = makeLine({ note: 'A' }) + LINE_SEPARATOR + makeLine({ note: 'B' });

  const cases = [
    { error: 'storage_write_failed' },
    { error: 'invalid_format' },
    { restored_count: 'not-a-number' },
    null,
    undefined
  ];

  for (const c2Result of cases) {
    const { storage, calls } = makeStorage(c2Result);
    const result = await importText(storage, text);

    assert.deepStrictEqual(
      result,
      { ok: false, error: 'storage_write_failed' },
      'C2 失败必须映射为 storage_write_failed：' + JSON.stringify(c2Result)
    );
    assert.strictEqual(calls.length, 1, 'C2 应被调用一次后才判定失败');
  }
});

test('C2 抛异常时返回 storage_write_failed', async () => {
  const text = makeLine({ note: 'A' });
  const { storage, calls } = makeStorage(new Error('模拟写盘异常'), true);

  const result = await importText(storage, text);

  assert.deepStrictEqual(result, { ok: false, error: 'storage_write_failed' });
  assert.strictEqual(calls.length, 1);
});

test('注入存储路径：写入目标就是调用方注入的 storage', async () => {
  const text = makeLine({ note: '注入' });
  const { storage, calls } = makeStorage({ restored_count: 1 });

  const result = await importText(storage, text);

  assert.strictEqual(result.ok, true);
  assert.strictEqual(calls.length, 1, '必须调用注入 storage 的 C2 接口');
  assert.strictEqual(calls[0][0].note, '注入');
});

test('默认存储回退路径：未注入 storage 时使用 record-store 的 C2 并真实落盘', async () => {
  await resetStorage();

  const store = require(STORE_PATH);

  // 先写入一笔旧记录，验证整体覆盖语义
  const added = await store.addRecord({
    date: '2024-01-01',
    type: 'expense',
    amount_cents: 999,
    category_id: 'food',
    note: '旧记录'
  });
  assert.strictEqual(added.success, true);

  const text = [
    makeLine({ date: '2024-06-01', type: '支出', amount: '10.00', category: 'food', note: '新A' }),
    makeLine({ date: '2024-06-02', type: '收入', amount: '20.50', category: 'salary', note: '新B' })
  ].join(LINE_SEPARATOR);

  // 不注入 storage：回退到默认记录存储模块
  const result = await importText(undefined, text);

  assert.deepStrictEqual(result, { ok: true, restoredCount: 2 });

  const queried = await store.queryRecords();
  assert.strictEqual(queried.success, true);
  assert.strictEqual(queried.records.length, 2, '旧记录必须被整体覆盖');

  const notes = queried.records.map((r) => r.note).sort();
  assert.deepStrictEqual(notes, ['新A', '新B']);

  const byNote = new Map(queried.records.map((r) => [r.note, r]));
  assert.strictEqual(byNote.get('新A').date, '2024-06-01');
  assert.strictEqual(byNote.get('新A').amount_cents, 1000);
  assert.strictEqual(byNote.get('新A').type, 'expense');
  assert.strictEqual(byNote.get('新A').category_id, 'food');
  assert.strictEqual(byNote.get('新B').date, '2024-06-02');
  assert.strictEqual(byNote.get('新B').amount_cents, 2050);
  assert.strictEqual(byNote.get('新B').type, 'income');
  assert.strictEqual(byNote.get('新B').category_id, 'salary');

  await resetStorage();
});

test('默认存储回退路径：非法文本不写入任何数据（条数保持不变）', async () => {
  await resetStorage();

  const store = require(STORE_PATH);
  await store.addRecord({
    date: '2024-01-01',
    type: 'expense',
    amount_cents: 777,
    category_id: 'food',
    note: '保留'
  });

  const before = await store.queryRecords();
  assert.strictEqual(before.records.length, 1);

  const invalidTexts = [
    makeLine({ note: 'A' }) + LINE_SEPARATOR + makeLine({ amount: 'x', note: 'B' }),
    makeLine({ note: 'A' }) + LINE_SEPARATOR + makeLine({ note: '备'.repeat(51) }),
    makeLine({ note: 'A' }) + LINE_SEPARATOR + makeLine({ type: '转账', note: 'B' }),
    ['2024-03-01', '支出', '1.00'].join(DELIMITER)
  ];

  for (const text of invalidTexts) {
    const result = await importText(undefined, text);
    assert.deepStrictEqual(result, { ok: false, error: 'invalid_format' });

    const queried = await store.queryRecords();
    assert.strictEqual(queried.records.length, 1, '非法文本不能改变已有记录条数');
    assert.strictEqual(queried.records[0].note, '保留', '非法文本不能覆盖原有数据');
    assert.strictEqual(queried.records[0].amount_cents, 777);
  }

  await resetStorage();
});
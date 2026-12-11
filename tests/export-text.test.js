'use strict';

/**
 * 全量导出纯文本行为测试（F-10 / N-05 / N-06 / C1 / C8）。
 *
 * 覆盖点：
 *   1. N = 0 时返回空字符串 ''（纯字符串，不是对象）；
 *   2. N > 1 时行数恰等于记录条数，末尾无多余空行；
 *   3. M1 下划线字段（amount_cents / category_id）正确映射为 L3 驼峰字段
 *      （amountCents / categoryId），金额格式化为两位小数；
 *   4. 序列化失败分支抛出 Error，err.code === 'serialize_failed'；
 *   5. 存储非法 / 查询失败分别抛出 invalid_storage / query_failed；
 *   6. 与真实 M1 存储（src/record-store.js）联调，导出条数与查询条数一致。
 *
 * 说明：全部断言针对真实业务模块 src/records/export-text.js，
 * 存储对象通过参数注入，不写文件、不发起网络请求。
 */

const test = require('node:test');
const assert = require('node:assert');

const { exportText } = require('../src/records/export-text.js');
const { DELIMITER, LINE_SEPARATOR, FIELD_COUNT } = require('../src/records/export-format.js');

const STORE_PATH = require.resolve('../src/record-store.js');
const ADAPTER_PATH = require.resolve('../src/storage/adapter.js');

/**
 * 构造一个返回固定记录的假存储（模拟 M1 queryRecords 的异步返回契约）。
 *
 * @param {Array<object>} records 记录数组
 * @returns {{queryRecords: function(): Promise<{success: true, records: Array<object>}>}}
 */
function makeStorage(records) {
  return {
    queryRecords: async () => ({ success: true, records })
  };
}

/**
 * 构造一笔 M1 形态的记录（下划线字段）。
 *
 * @param {object} overrides 覆盖字段
 * @returns {object}
 */
function makeRecord(overrides) {
  return Object.assign(
    {
      id: 'r1',
      date: '2024-03-01',
      type: 'expense',
      amount_cents: 1234,
      category_id: 'food',
      note: '午餐'
    },
    overrides
  );
}

/** 清空底层存储，保证与真实 store 联调的用例互不影响。 */
async function resetStorage() {
  const adapter = require(ADAPTER_PATH);
  await adapter.removeItem('records');
}

test('N = 0 时返回空字符串', async () => {
  const text = await exportText(makeStorage([]));
  assert.strictEqual(typeof text, 'string', '成功路径必须返回纯字符串');
  assert.strictEqual(text, '', '无记录时必须返回空字符串');
});

test('N > 1 时行数恰等于记录条数且末尾无多余空行', async () => {
  const records = [
    makeRecord({ id: 'r1', date: '2024-03-01', amount_cents: 100, note: '早餐' }),
    makeRecord({ id: 'r2', date: '2024-03-02', amount_cents: 250, note: '午餐' }),
    makeRecord({ id: 'r3', date: '2024-03-03', amount_cents: 999, note: '晚餐' })
  ];

  const text = await exportText(makeStorage(records));

  assert.strictEqual(typeof text, 'string', '成功路径必须返回纯字符串');
  assert.ok(!text.endsWith(LINE_SEPARATOR), '末尾不能有多余空行');
  assert.ok(!text.startsWith(LINE_SEPARATOR), '开头不能有空行');

  const lines = text.split(LINE_SEPARATOR);
  assert.strictEqual(lines.length, records.length, '行数必须等于记录条数 N');
  for (const line of lines) {
    assert.notStrictEqual(line, '', '不能出现空行');
    assert.strictEqual(line.split(DELIMITER).length, FIELD_COUNT, '每行字段数必须固定');
  }
});

test('M1 下划线字段映射为 L3 驼峰字段并按字段顺序输出', async () => {
  const records = [
    makeRecord({
      id: 'r1',
      date: '2024-03-05',
      type: 'income',
      amount_cents: 3500,
      category_id: 'salary',
      note: '工资'
    }),
    makeRecord({
      id: 'r2',
      date: '2024-03-06',
      type: 'expense',
      amount_cents: 5,
      category_id: 'transport',
      note: ''
    })
  ];

  const text = await exportText(makeStorage(records));
  const lines = text.split(LINE_SEPARATOR);

  assert.strictEqual(lines.length, 2);
  // 日期、收支、金额（两位小数）、分类、备注
  assert.strictEqual(lines[0], ['2024-03-05', 'income', '35.00', 'salary', '工资'].join(DELIMITER));
  assert.strictEqual(lines[1], ['2024-03-06', 'expense', '0.05', 'transport', ''].join(DELIMITER));
});

test('序列化失败时抛出 Error 且 err.code 为 serialize_failed', async () => {
  const records = [
    makeRecord({ id: 'r1', amount_cents: 100 }),
    // 金额不是整数分，L3 序列化会失败
    makeRecord({ id: 'r2', amount_cents: 'not-a-number' })
  ];

  await assert.rejects(
    () => exportText(makeStorage(records)),
    (err) => {
      assert.ok(err instanceof Error, '失败必须抛出 Error');
      assert.strictEqual(err.code, 'serialize_failed');
      return true;
    }
  );
});

test('存储对象非法时抛出 invalid_storage', async () => {
  await assert.rejects(
    () => exportText(null),
    (err) => {
      assert.ok(err instanceof Error);
      assert.strictEqual(err.code, 'invalid_storage');
      return true;
    }
  );

  await assert.rejects(
    () => exportText({}),
    (err) => {
      assert.ok(err instanceof Error);
      assert.strictEqual(err.code, 'invalid_storage');
      return true;
    }
  );
});

test('查询失败时抛出 query_failed', async () => {
  const storage = {
    queryRecords: async () => ({ success: false, error: 'storage_write_failed' })
  };

  await assert.rejects(
    () => exportText(storage),
    (err) => {
      assert.ok(err instanceof Error);
      assert.strictEqual(err.code, 'query_failed');
      return true;
    }
  );
});

test('与真实 M1 存储联调：导出行数等于查询到的记录条数', async () => {
  await resetStorage();

  const store = require(STORE_PATH);
  const inputs = [
    { date: '2024-04-01', type: 'expense', amount_cents: 1234, category_id: 'food', note: '早餐' },
    { date: '2024-04-02', type: 'income', amount_cents: 500000, category_id: 'salary', note: '工资' },
    { date: '2024-04-03', type: 'expense', amount_cents: 90, category_id: 'transport', note: '公交' }
  ];

  for (const input of inputs) {
    const added = await store.addRecord(input);
    assert.strictEqual(added.success, true, '写入记录必须成功');
  }

  const queried = await store.queryRecords();
  assert.strictEqual(queried.success, true);
  const n = queried.records.length;
  assert.strictEqual(n, inputs.length);

  const text = await exportText(store);
  assert.strictEqual(typeof text, 'string');
  assert.ok(!text.endsWith(LINE_SEPARATOR), '末尾不能有多余空行');

  const lines = text.split(LINE_SEPARATOR);
  assert.strictEqual(lines.length, n, '导出行数必须等于记录条数');

  // 每条记录都能在导出文本中找到对应行（按日期 + 金额 + 分类对齐）
  for (const input of inputs) {
    const expectedAmount =
      String(Math.floor(input.amount_cents / 100)) +
      '.' +
      String(input.amount_cents % 100).padStart(2, '0');
    const expectedLine = [
      input.date,
      input.type,
      expectedAmount,
      input.category_id,
      input.note
    ].join(DELIMITER);
    assert.ok(lines.includes(expectedLine), '导出文本必须包含记录行：' + expectedLine);
  }

  await resetStorage();
});
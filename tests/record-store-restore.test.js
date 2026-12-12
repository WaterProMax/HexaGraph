'use strict';

/**
 * 整体恢复接口 restoreRecords（C2）测试。
 *
 * 覆盖点：
 *   1. 真实模块整体替换：原有记录被完全替换为恢复数据，条数与字段一致；
 *   2. 非法数据返回 invalid_format 且不写入（原有数据保持不变）；
 *   3. 写盘失败返回 storage_write_failed 且不部分覆盖；
 *   4. 空数组合法，清空全部记录；
 *   5. C1 查询回归：恢复后 queryRecords 过滤 / 排序仍正常，add/update/delete 仍可用。
 *
 * 说明：适配器在 Node 环境下回退到进程内 Map，用例之间通过 removeItem('records') 隔离数据。
 */

const test = require('node:test');
const assert = require('node:assert');

const STORE_PATH = require.resolve('../src/record-store.js');
const ADAPTER_PATH = require.resolve('../src/storage/adapter.js');

/**
 * 重新加载 record-store 模块（模拟应用重启后重新加载业务代码，存储仍在）。
 *
 * @returns {object} 新的 record-store 模块实例
 */
function reloadStore() {
  delete require.cache[STORE_PATH];
  return require(STORE_PATH);
}

/**
 * 清空底层存储，保证用例之间互不影响。
 *
 * @returns {Promise<void>}
 */
async function resetStorage() {
  const adapter = require(ADAPTER_PATH);
  await adapter.removeItem('records');
}

/** 构造一笔合法记录输入 */
function makeInput(overrides) {
  return Object.assign(
    {
      date: '2024-03-01',
      type: 'expense',
      amount_cents: 100,
      category_id: 'food',
      note: '午餐'
    },
    overrides
  );
}

/** 断言恢复成功结构 */
function assertRestored(result, expectedCount) {
  assert.ok(result && typeof result === 'object', '结果必须是对象');
  assert.strictEqual(result.error, undefined, '成功结果不能包含 error');
  assert.strictEqual(result.restored_count, expectedCount);
  return result;
}

/** 断言恢复失败结构 */
function assertRestoreFail(result, expectedError) {
  assert.ok(result && typeof result === 'object', '结果必须是对象');
  assert.strictEqual(result.error, expectedError);
  assert.strictEqual(result.restored_count, undefined, '失败结果不能包含 restored_count');
  return result;
}

test('restoreRecords 整体替换原有记录，条数与字段一致', async () => {
  await resetStorage();

  const store = reloadStore();

  // 先写入 2 笔旧记录
  await store.addRecord(makeInput({ amount_cents: 111, note: '旧A' }));
  await store.addRecord(makeInput({ amount_cents: 222, note: '旧B' }));
  const before = await store.queryRecords();
  assert.strictEqual(before.records.length, 2);

  const incoming = [
    {
      id: 'r-1',
      date: '2024-05-01',
      type: 'expense',
      amount_cents: 1234,
      category_id: 'food',
      note: '恢复A'
    },
    {
      id: 'r-2',
      date: '2024-05-02',
      type: 'income',
      amount_cents: 5678,
      category_id: 'salary',
      note: '恢复B'
    },
    {
      id: 'r-3',
      date: '2024-05-03',
      type: 'expense',
      amount_cents: 90,
      category_id: 'transport',
      note: ''
    }
  ];

  const result = await store.restoreRecords(incoming);
  assertRestored(result, 3);

  // 重启后读回，旧记录被完全替换
  const restarted = reloadStore();
  const queried = await restarted.queryRecords();
  assert.strictEqual(queried.success, true);
  assert.strictEqual(queried.records.length, 3, '恢复后条数必须等于恢复数据条数');

  const byId = new Map(queried.records.map((r) => [r.id, r]));
  assert.strictEqual(byId.size, 3, 'id 不能重复');
  for (const expected of incoming) {
    const stored = byId.get(expected.id);
    assert.ok(stored, '必须能按 id 找回恢复的记录：' + expected.id);
    assert.strictEqual(stored.date, expected.date);
    assert.strictEqual(stored.type, expected.type);
    assert.strictEqual(stored.amount_cents, expected.amount_cents);
    assert.strictEqual(stored.category_id, expected.category_id);
    assert.strictEqual(stored.note, expected.note);
  }

  // 旧记录不再存在
  const ids = queried.records.map((r) => r.id);
  for (const old of before.records) {
    assert.ok(!ids.includes(old.id), '旧记录必须被整体替换掉');
  }

  // 底层存储只有恢复数据
  const adapter = require(ADAPTER_PATH);
  const raw = await adapter.getItem('records');
  assert.ok(Array.isArray(raw));
  assert.strictEqual(raw.length, 3);
});

test('restoreRecords 非法数据返回 invalid_format 且不写入', async () => {
  await resetStorage();

  const store = reloadStore();
  await store.addRecord(makeInput({ amount_cents: 777, note: '原有记录' }));
  const before = await store.queryRecords();
  assert.strictEqual(before.records.length, 1);
  const originalId = before.records[0].id;

  const invalidCases = [
    // 非数组
    null,
    undefined,
    'not-an-array',
    { records: [] },
    // 数组内含非法记录（金额非法）
    [
      makeInput({ id: 'ok-1', amount_cents: 100 }),
      makeInput({ id: 'bad-1', amount_cents: 0 })
    ],
    // 数组内含非法记录（日期非法）
    [makeInput({ id: 'bad-2', date: '2024-02-30' })],
    // 数组内含非法记录（类型非法）
    [makeInput({ id: 'bad-3', type: 'transfer' })],
    // 数组内含非对象元素
    [makeInput({ id: 'ok-2' }), null],
    // 数组内含空对象
    [{}]
  ];

  for (const invalid of invalidCases) {
    const result = await store.restoreRecords(invalid);
    assertRestoreFail(result, 'invalid_format');
  }

  // 原有数据完全不受影响
  const restarted = reloadStore();
  const after = await restarted.queryRecords();
  assert.strictEqual(after.records.length, 1, '非法恢复不能写入任何数据');
  assert.strictEqual(after.records[0].id, originalId);
  assert.strictEqual(after.records[0].amount_cents, 777);
});

test('restoreRecords 写盘失败返回 storage_write_failed 且不部分覆盖', async () => {
  await resetStorage();

  const adapter = require(ADAPTER_PATH);
  const store = reloadStore();

  await store.addRecord(makeInput({ amount_cents: 555, note: '已落盘' }));
  const before = await store.queryRecords();
  assert.strictEqual(before.records.length, 1);
  const originalId = before.records[0].id;

  const originalSetItem = adapter.setItem;
  adapter.setItem = async () => {
    throw new Error('模拟写盘失败');
  };

  try {
    const result = await store.restoreRecords([
      makeInput({ id: 'n-1', amount_cents: 1000 }),
      makeInput({ id: 'n-2', amount_cents: 2000 })
    ]);
    assertRestoreFail(result, 'storage_write_failed');
  } finally {
    adapter.setItem = originalSetItem;
  }

  // 原有数据保持原样，没有被部分覆盖
  const restarted = reloadStore();
  const after = await restarted.queryRecords();
  assert.strictEqual(after.records.length, 1, '写失败不能改变记录条数');
  assert.strictEqual(after.records[0].id, originalId);
  assert.strictEqual(after.records[0].amount_cents, 555);
});

test('restoreRecords 空数组合法并清空全部记录', async () => {
  await resetStorage();

  const store = reloadStore();
  await store.addRecord(makeInput({ amount_cents: 100 }));
  await store.addRecord(makeInput({ amount_cents: 200 }));

  const result = await store.restoreRecords([]);
  assertRestored(result, 0);

  const restarted = reloadStore();
  const after = await restarted.queryRecords();
  assert.strictEqual(after.success, true);
  assert.strictEqual(after.records.length, 0);
});

test('C1 查询回归：恢复后过滤与排序仍正常', async () => {
  await resetStorage();

  const store = reloadStore();
  const incoming = [
    {
      id: 'a-1',
      date: '2024-06-01',
      type: 'expense',
      amount_cents: 100,
      category_id: 'food',
      note: '早餐'
    },
    {
      id: 'a-2',
      date: '2024-06-03',
      type: 'income',
      amount_cents: 200,
      category_id: 'salary',
      note: '工资'
    },
    {
      id: 'a-3',
      date: '2024-07-01',
      type: 'expense',
      amount_cents: 300,
      category_id: 'food',
      note: '晚餐'
    }
  ];

  assertRestored(await store.restoreRecords(incoming), 3);

  const restarted = reloadStore();

  // 无条件查询：按日期倒序
  const all = await restarted.queryRecords();
  assert.strictEqual(all.success, true);
  assert.deepStrictEqual(
    all.records.map((r) => r.id),
    ['a-3', 'a-2', 'a-1']
  );

  // 按月份过滤
  const june = await restarted.queryRecords({ month: '2024-06' });
  assert.strictEqual(june.success, true);
  assert.deepStrictEqual(june.records.map((r) => r.id), ['a-2', 'a-1']);

  // 按分类过滤
  const food = await restarted.queryRecords({ category_id: 'food' });
  assert.deepStrictEqual(food.records.map((r) => r.id), ['a-3', 'a-1']);

  // 按类型过滤
  const income = await restarted.queryRecords({ type: 'income' });
  assert.deepStrictEqual(income.records.map((r) => r.id), ['a-2']);

  // 按关键字过滤
  const keyword = await restarted.queryRecords({ keyword: '晚' });
  assert.deepStrictEqual(keyword.records.map((r) => r.id), ['a-3']);

  // 非法查询条件仍返回 invalid_query
  const badQuery = await restarted.queryRecords({ month: '2024-13' });
  assert.strictEqual(badQuery.success, false);
  assert.strictEqual(badQuery.error, 'invalid_query');
});

test('C1 增删改回归：恢复后 add / update / delete 仍可用', async () => {
  await resetStorage();

  const store = reloadStore();
  assertRestored(
    await store.restoreRecords([
      {
        id: 'b-1',
        date: '2024-08-01',
        type: 'expense',
        amount_cents: 100,
        category_id: 'food',
        note: '恢复'
      }
    ]),
    1
  );

  // 新增
  const added = await store.addRecord(makeInput({ amount_cents: 400, note: '新增' }));
  assert.strictEqual(added.success, true);
  assert.strictEqual(added.records.length, 2);

  // 修改
  const updated = await store.updateRecord('b-1', { amount_cents: 150 });
  assert.strictEqual(updated.success, true);
  assert.strictEqual(updated.updated.amount_cents, 150);

  // 删除
  const deleted = await store.deleteRecord('b-1');
  assert.strictEqual(deleted.success, true);
  assert.strictEqual(deleted.records.length, 1);

  const restarted = reloadStore();
  const after = await restarted.queryRecords();
  assert.strictEqual(after.records.length, 1);
  assert.strictEqual(after.records[0].note, '新增');
});

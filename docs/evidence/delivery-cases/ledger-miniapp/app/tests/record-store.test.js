'use strict';

/**
 * 存储持久化与异常退出回归测试（F-09 / C1 / N-03）。
 *
 * 覆盖点：
 *   1. 新增 3 笔后重建 store 实例（模拟应用重启 / 异常退出）读回条数与各笔金额分完全一致，
 *      且不存在空白半条记录；
 *   2. updateRecord 不存在的 id 返回 record_not_found；
 *   3. deleteRecord 后记录不再出现在 queryRecords；
 *   4. 金额总和用整数分求和与逐笔一致；
 *   5. 适配器写失败时返回 storage_write_failed。
 *
 * 说明：适配器在 Node 环境下回退到进程内 Map，因此“重建实例”通过清空 require 缓存后
 * 重新 require 业务模块实现——内存 Map 属于适配器模块，若一并清缓存会丢失数据，
 * 故只清业务模块缓存，模拟“应用重启后重新加载业务代码、存储仍在”的场景。
 */

const test = require('node:test');
const assert = require('node:assert');

const STORE_PATH = require.resolve('../src/record-store.js');
const ADAPTER_PATH = require.resolve('../src/storage/adapter.js');

/**
 * 重新加载 record-store 模块（模拟应用重启 / 异常退出后重新启动）。
 * 适配器模块保持同一实例，代表“已落盘的本地存储”。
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

/** 断言成功结构 */
function assertOk(result) {
  assert.ok(result && typeof result === 'object', '结果必须是对象');
  assert.strictEqual(result.success, true, 'success 必须为 true');
  assert.strictEqual(result.error, undefined, '成功结果不能包含 error');
  return result;
}

/** 断言失败结构 */
function assertFail(result, expectedError) {
  assert.ok(result && typeof result === 'object', '结果必须是对象');
  assert.strictEqual(result.success, false, 'success 必须为 false');
  assert.strictEqual(result.error, expectedError);
  return result;
}

test('新增 3 笔后重建实例，条数与各笔金额分完全一致且无空白半条记录', async () => {
  await resetStorage();

  const store = reloadStore();
  const inputs = [
    makeInput({ date: '2024-03-01', amount_cents: 1234, note: '早餐' }),
    makeInput({ date: '2024-03-02', amount_cents: 5678, type: 'income', note: '工资' }),
    makeInput({ date: '2024-03-03', amount_cents: 90, note: '公交' })
  ];

  const addedIds = [];
  for (const input of inputs) {
    const result = assertOk(await store.addRecord(input));
    assert.strictEqual(result.records.length, addedIds.length + 1);
    addedIds.push(result.records[result.records.length - 1].id);
  }

  // 模拟应用重启 / 异常退出后重新加载业务模块
  const restarted = reloadStore();
  const queried = assertOk(await restarted.queryRecords());
  const records = queried.records;

  assert.strictEqual(records.length, 3, '重启后记录条数必须与退出前一致');

  // 无空白半条记录：每条都是完整对象，字段齐全且类型正确
  for (const record of records) {
    assert.ok(record && typeof record === 'object', '不能存在空记录');
    assert.strictEqual(typeof record.id, 'string');
    assert.ok(record.id.length > 0, 'id 不能为空');
    assert.strictEqual(typeof record.date, 'string');
    assert.strictEqual(typeof record.type, 'string');
    assert.strictEqual(typeof record.amount_cents, 'number');
    assert.ok(Number.isSafeInteger(record.amount_cents), '金额必须是整数分');
    assert.strictEqual(typeof record.category_id, 'string');
    assert.strictEqual(typeof record.note, 'string');
  }

  // 各笔金额分与写入时完全一致（按 id 对齐，不依赖排序）
  const byId = new Map(records.map((r) => [r.id, r]));
  assert.strictEqual(byId.size, 3, 'id 不能重复');
  for (let i = 0; i < inputs.length; i += 1) {
    const stored = byId.get(addedIds[i]);
    assert.ok(stored, '重启后必须能按 id 找回第 ' + (i + 1) + ' 笔记录');
    assert.strictEqual(stored.amount_cents, inputs[i].amount_cents);
    assert.strictEqual(stored.date, inputs[i].date);
    assert.strictEqual(stored.type, inputs[i].type);
    assert.strictEqual(stored.category_id, inputs[i].category_id);
    assert.strictEqual(stored.note, inputs[i].note);
  }

  // 底层存储中也不存在空洞 / 空元素
  const adapter = require(ADAPTER_PATH);
  const raw = await adapter.getItem('records');
  assert.ok(Array.isArray(raw), '底层存储必须是数组');
  assert.strictEqual(raw.length, 3);
  for (const item of raw) {
    assert.ok(item && typeof item === 'object' && !Array.isArray(item), '底层不能有空白半条记录');
  }
});

test('updateRecord 不存在的 id 返回 record_not_found', async () => {
  await resetStorage();

  const store = reloadStore();
  assertOk(await store.addRecord(makeInput({ amount_cents: 500 })));

  const result = await store.updateRecord('not-exist-id', { amount_cents: 800 });
  assertFail(result, 'record_not_found');

  // 失败后原有记录不受影响
  const queried = assertOk(await store.queryRecords());
  assert.strictEqual(queried.records.length, 1);
  assert.strictEqual(queried.records[0].amount_cents, 500);
});

test('updateRecord 成功后重建实例仍读到新金额', async () => {
  await resetStorage();

  const store = reloadStore();
  const added = assertOk(await store.addRecord(makeInput({ amount_cents: 500 })));
  const id = added.records[0].id;

  const updated = assertOk(await store.updateRecord(id, { amount_cents: 999 }));
  assert.strictEqual(updated.updated.amount_cents, 999);

  const restarted = reloadStore();
  const queried = assertOk(await restarted.queryRecords());
  assert.strictEqual(queried.records.length, 1);
  assert.strictEqual(queried.records[0].amount_cents, 999);
});

test('deleteRecord 后记录不再出现在 queryRecords', async () => {
  await resetStorage();

  const store = reloadStore();
  const first = assertOk(await store.addRecord(makeInput({ amount_cents: 111, note: '保留A' })));
  const second = assertOk(await store.addRecord(makeInput({ amount_cents: 222, note: '删除B' })));
  const third = assertOk(await store.addRecord(makeInput({ amount_cents: 333, note: '保留C' })));

  const keepIds = [first.records[0].id, third.records[2].id];
  const removeId = second.records[1].id;

  const deleted = assertOk(await store.deleteRecord(removeId));
  assert.strictEqual(deleted.records.length, 2);

  const queried = assertOk(await store.queryRecords());
  assert.strictEqual(queried.records.length, 2);
  const ids = queried.records.map((r) => r.id);
  assert.ok(!ids.includes(removeId), '被删除的记录不能出现在 queryRecords 中');
  for (const keepId of keepIds) {
    assert.ok(ids.includes(keepId), '未删除的记录必须保留');
  }

  // 重启后删除结果依然生效
  const restarted = reloadStore();
  const afterRestart = assertOk(await restarted.queryRecords());
  assert.strictEqual(afterRestart.records.length, 2);
  assert.ok(!afterRestart.records.map((r) => r.id).includes(removeId));

  // 重复删除同一 id 返回 record_not_found
  assertFail(await restarted.deleteRecord(removeId), 'record_not_found');
});

test('金额总和用整数分求和与逐笔一致', async () => {
  await resetStorage();

  const store = reloadStore();
  const amounts = [1, 99, 12345, 678901, 1000000];
  for (const amount of amounts) {
    assertOk(await store.addRecord(makeInput({ amount_cents: amount })));
  }

  const restarted = reloadStore();
  const records = assertOk(await restarted.queryRecords()).records;
  assert.strictEqual(records.length, amounts.length);

  const perRecordSum = records.reduce((acc, r) => acc + r.amount_cents, 0);
  const expected = amounts.reduce((acc, n) => acc + n, 0);

  assert.strictEqual(perRecordSum, expected, '整数分求和必须与逐笔金额一致');
  assert.ok(Number.isSafeInteger(perRecordSum), '总和必须是安全整数分');
  assert.strictEqual(perRecordSum, 1691346);
});

test('适配器写失败时返回 storage_write_failed 且不破坏已存数据', async () => {
  await resetStorage();

  const adapter = require(ADAPTER_PATH);
  const store = reloadStore();

  // 先正常写入一笔，作为“已落盘数据”
  const added = assertOk(await store.addRecord(makeInput({ amount_cents: 777 })));
  const existingId = added.records[0].id;

  const originalSetItem = adapter.setItem;
  adapter.setItem = async () => {
    throw new Error('模拟写盘失败');
  };

  try {
    // 新增失败
    const addResult = await store.addRecord(makeInput({ amount_cents: 888 }));
    assertFail(addResult, 'storage_write_failed');

    // 修改失败
    const updateResult = await store.updateRecord(existingId, { amount_cents: 999 });
    assertFail(updateResult, 'storage_write_failed');

    // 删除失败
    const deleteResult = await store.deleteRecord(existingId);
    assertFail(deleteResult, 'storage_write_failed');
  } finally {
    adapter.setItem = originalSetItem;
  }

  // 写失败后已存数据保持原样
  const restarted = reloadStore();
  const records = assertOk(await restarted.queryRecords()).records;
  assert.strictEqual(records.length, 1, '写失败不能新增或删除记录');
  assert.strictEqual(records[0].id, existingId);
  assert.strictEqual(records[0].amount_cents, 777, '写失败不能修改已存金额');
});
'use strict';

/**
 * 单笔记录删除测试（F-07 / M6）。
 *
 * 覆盖点：
 *   1. 删除已存在编号：updated 为 true，条数减一，删除后按编号查询返回 null；
 *   2. 多笔记录中只删除目标那一笔，其余记录保持不变；
 *   3. 删除不存在编号：返回 record_not_found，存储内容不变；
 *   4. 写入失败：透传 storage_write_failed；
 *   5. 入参非法：返回 invalid_id。
 */

const test = require('node:test');
const assert = require('node:assert');

const ADAPTER_PATH = require.resolve('../src/storage/adapter.js');
const STORE_PATH = require.resolve('../src/record-store.js');
const LOADER_PATH = require.resolve('../src/detail/loader.js');
const REMOVER_PATH = require.resolve('../src/detail/remover.js');

/**
 * 重新加载业务模块（模拟应用重启后重新加载业务代码，存储仍在）。
 *
 * @returns {{store: object, loader: object, remover: object}}
 */
function reloadModules() {
  delete require.cache[STORE_PATH];
  delete require.cache[LOADER_PATH];
  delete require.cache[REMOVER_PATH];
  return {
    store: require(STORE_PATH),
    loader: require(LOADER_PATH),
    remover: require(REMOVER_PATH)
  };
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

test('删除已存在编号后按编号查询返回 null 且 updated 为 true，条数减一', async () => {
  await resetStorage();

  const { store, loader, remover } = reloadModules();
  const added = await store.addRecord(makeInput({ amount_cents: 1234, note: '待删除' }));
  assert.strictEqual(added.success, true, '前置写入必须成功');
  const id = added.records[0].id;

  const before = await loader.loadRecord(id);
  assert.strictEqual(before.success, true, '删除前应能查到该记录');

  const result = await remover.removeRecord(id);

  assert.ok(result && typeof result === 'object', '结果必须是对象');
  assert.strictEqual(result.success, true, '删除成功时 success 必须为 true');
  assert.strictEqual(result.updated, true, '删除成功时 updated 必须为 true');
  assert.strictEqual(result.count, 0, '删除唯一一笔后条数应为 0');
  assert.strictEqual(result.error, undefined, '成功时不能带 error');

  const after = await loader.loadRecord(id);
  assert.strictEqual(after.success, false, '删除后不应再查到该记录');
  assert.strictEqual(after.error, 'record_not_found', '删除后查询应返回 record_not_found');
  assert.strictEqual(after.record, null, '删除后查询记录必须为 null');

  const all = await store.queryRecords();
  assert.strictEqual(all.success, true);
  assert.strictEqual(all.records.length, 0, '存储层不应再返回该编号');
});

test('多笔记录中只删除目标那一笔，条数减一且其余记录保留', async () => {
  await resetStorage();

  const { store, loader, remover } = reloadModules();
  const first = await store.addRecord(makeInput({ amount_cents: 111, note: '第一笔' }));
  const second = await store.addRecord(makeInput({ amount_cents: 222, note: '第二笔' }));
  const third = await store.addRecord(makeInput({ amount_cents: 333, note: '第三笔' }));
  assert.strictEqual(first.success, true);
  assert.strictEqual(second.success, true);
  assert.strictEqual(third.success, true);

  const targetId = second.records[1].id;
  const result = await remover.removeRecord(targetId);

  assert.strictEqual(result.success, true);
  assert.strictEqual(result.updated, true);
  assert.strictEqual(result.count, 2, '三笔删一笔后条数应为 2');

  const removed = await loader.loadRecord(targetId);
  assert.strictEqual(removed.success, false);
  assert.strictEqual(removed.error, 'record_not_found');

  const keptFirst = await loader.loadRecord(first.records[0].id);
  const keptThird = await loader.loadRecord(third.records[2].id);
  assert.strictEqual(keptFirst.success, true, '第一笔应保留');
  assert.strictEqual(keptFirst.record.amount_cents, 111);
  assert.strictEqual(keptThird.success, true, '第三笔应保留');
  assert.strictEqual(keptThird.record.amount_cents, 333);

  const all = await store.queryRecords();
  assert.strictEqual(all.records.length, 2);
  assert.ok(
    all.records.every((item) => item.id !== targetId),
    '存储层不应再返回被删除的编号'
  );
});

test('删除不存在编号返回 record_not_found 且存储不变', async () => {
  await resetStorage();

  const { store, remover } = reloadModules();
  const added = await store.addRecord(makeInput({ amount_cents: 500 }));
  assert.strictEqual(added.success, true);

  const result = await remover.removeRecord('not-exist-id');

  assert.ok(result && typeof result === 'object', '结果必须是对象');
  assert.strictEqual(result.success, false, '编号不存在时 success 必须为 false');
  assert.strictEqual(result.error, 'record_not_found', '编号不存在必须标记 record_not_found');
  assert.strictEqual(result.updated, false, '编号不存在时 updated 必须为 false');

  const all = await store.queryRecords();
  assert.strictEqual(all.records.length, 1, '删除失败不应改变存储内容');
});

test('空存储时删除任意编号返回 record_not_found', async () => {
  await resetStorage();

  const { remover } = reloadModules();
  const result = await remover.removeRecord('any-id');

  assert.strictEqual(result.success, false);
  assert.strictEqual(result.error, 'record_not_found');
  assert.strictEqual(result.updated, false);
});

test('写入失败时透传 storage_write_failed', async () => {
  await resetStorage();

  const { store, remover } = reloadModules();
  const added = await store.addRecord(makeInput({ amount_cents: 900 }));
  assert.strictEqual(added.success, true);
  const id = added.records[0].id;

  const adapter = require(ADAPTER_PATH);
  const originalSetItem = adapter.setItem;
  adapter.setItem = async () => {
    throw new Error('disk full');
  };

  let result;
  try {
    result = await remover.removeRecord(id);
  } finally {
    adapter.setItem = originalSetItem;
  }

  assert.strictEqual(result.success, false, '写入失败时 success 必须为 false');
  assert.strictEqual(result.error, 'storage_write_failed', '写入失败必须透传 storage_write_failed');
  assert.strictEqual(result.updated, false);

  const still = await store.queryRecords();
  assert.strictEqual(still.records.length, 1, '写入失败不应删除记录');
});

test('入参非法返回 invalid_id', async () => {
  await resetStorage();

  const { remover } = reloadModules();

  for (const bad of ['', '   ', null, undefined, 123, {}]) {
    const result = await remover.removeRecord(bad);
    assert.strictEqual(result.success, false, '非法入参必须失败');
    assert.strictEqual(result.error, 'invalid_id', '非法入参必须标记 invalid_id');
    assert.strictEqual(result.updated, false);
  }
});
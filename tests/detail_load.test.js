'use strict';

/**
 * 单笔详情数据加载测试（F-07 / M6）。
 *
 * 覆盖点：
 *   1. 已存在编号：返回完整字段（日期、收支类型、金额分整数、分类编号、备注），
 *      金额为分整数且与写入值完全一致；
 *   2. 不存在编号：返回 null 记录并带 record_not_found 标记；
 *   3. 只读语义：返回副本，修改不影响存储层数据。
 */

const test = require('node:test');
const assert = require('node:assert');

const ADAPTER_PATH = require.resolve('../src/storage/adapter.js');
const STORE_PATH = require.resolve('../src/record-store.js');
const LOADER_PATH = require.resolve('../src/detail/loader.js');

/**
 * 重新加载业务模块（模拟应用重启后重新加载业务代码，存储仍在）。
 *
 * @returns {{store: object, loader: object}}
 */
function reloadModules() {
  delete require.cache[STORE_PATH];
  delete require.cache[LOADER_PATH];
  return {
    store: require(STORE_PATH),
    loader: require(LOADER_PATH)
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

test('已存在编号返回完整字段且金额为分整数', async () => {
  await resetStorage();

  const { store, loader } = reloadModules();
  const added = await store.addRecord(
    makeInput({
      date: '2024-02-29',
      type: 'income',
      amount_cents: 12345,
      category_id: 'salary',
      note: '二月工资'
    })
  );
  assert.strictEqual(added.success, true, '前置写入必须成功');
  const id = added.records[0].id;

  const result = await loader.loadRecord(id);

  assert.ok(result && typeof result === 'object', '结果必须是对象');
  assert.strictEqual(result.success, true, '命中时 success 必须为 true');
  assert.strictEqual(result.error, undefined, '命中时不能带 error');

  const record = result.record;
  assert.ok(record && typeof record === 'object', '命中时必须返回记录对象');
  assert.strictEqual(record.id, id);
  assert.strictEqual(record.date, '2024-02-29', '日期必须原样返回');
  assert.strictEqual(record.type, 'income', '收支类型必须原样返回');
  assert.strictEqual(record.amount_cents, 12345, '金额必须原样返回');
  assert.strictEqual(typeof record.amount_cents, 'number', '金额必须是数字');
  assert.ok(Number.isSafeInteger(record.amount_cents), '金额必须是整数分');
  assert.strictEqual(record.category_id, 'salary', '分类编号必须原样返回');
  assert.strictEqual(record.note, '二月工资', '备注必须原样返回');

  // 详情字段齐全：日期、收支类型、金额、分类编号、备注
  for (const key of ['date', 'type', 'amount_cents', 'category_id', 'note']) {
    assert.ok(Object.prototype.hasOwnProperty.call(record, key), '详情必须包含字段 ' + key);
  }
});

test('多笔记录中按编号只取对应那一笔', async () => {
  await resetStorage();

  const { store, loader } = reloadModules();
  const first = await store.addRecord(makeInput({ amount_cents: 111, note: '第一笔' }));
  const second = await store.addRecord(makeInput({ amount_cents: 222, note: '第二笔' }));
  assert.strictEqual(first.success, true);
  assert.strictEqual(second.success, true);

  const targetId = second.records[1].id;
  const result = await loader.loadRecord(targetId);

  assert.strictEqual(result.success, true);
  assert.strictEqual(result.record.id, targetId);
  assert.strictEqual(result.record.amount_cents, 222);
  assert.strictEqual(result.record.note, '第二笔');
});

test('不存在编号返回 null 记录并带 record_not_found 标记', async () => {
  await resetStorage();

  const { store, loader } = reloadModules();
  const added = await store.addRecord(makeInput({ amount_cents: 500 }));
  assert.strictEqual(added.success, true);

  const result = await loader.loadRecord('not-exist-id');

  assert.ok(result && typeof result === 'object', '结果必须是对象');
  assert.strictEqual(result.success, false, '未命中时 success 必须为 false');
  assert.strictEqual(result.error, 'record_not_found', '未命中必须标记 record_not_found');
  assert.strictEqual(result.record, null, '未命中时记录必须为 null');
});

test('空存储时任意编号均返回 record_not_found', async () => {
  await resetStorage();

  const { loader } = reloadModules();
  const result = await loader.loadRecord('any-id');

  assert.strictEqual(result.success, false);
  assert.strictEqual(result.error, 'record_not_found');
  assert.strictEqual(result.record, null);
});

test('返回的是副本，修改详情不影响存储层数据', async () => {
  await resetStorage();

  const { store, loader } = reloadModules();
  const added = await store.addRecord(makeInput({ amount_cents: 777, note: '原始备注' }));
  const id = added.records[0].id;

  const first = await loader.loadRecord(id);
  assert.strictEqual(first.success, true);
  first.record.amount_cents = 1;
  first.record.note = '被改坏';

  const second = await loader.loadRecord(id);
  assert.strictEqual(second.success, true);
  assert.strictEqual(second.record.amount_cents, 777, '存储层金额不能被详情修改影响');
  assert.strictEqual(second.record.note, '原始备注', '存储层备注不能被详情修改影响');
});
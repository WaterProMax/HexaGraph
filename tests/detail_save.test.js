'use strict';

/**
 * 单笔详情字段修改测试（F-07 / M6 / C7）。
 *
 * 覆盖点：
 *   1. 金额由 3500 分改为 4500 分（原值加 10 元），存储中金额为新值且 updated 为 true；
 *   2. 分类编号与备注同时更新成功，存储中为新值；
 *   3. 只改部分字段时其余字段保持原值；
 *   4. 不存在的编号返回 record_not_found；
 *   5. 校验失败（非法金额 / 超长备注 / 分类不属于类型）不写存储；
 *   6. 写入失败透传 storage_write_failed。
 */

const test = require('node:test');
const assert = require('node:assert');

const ADAPTER_PATH = require.resolve('../src/storage/adapter.js');
const STORE_PATH = require.resolve('../src/record-store.js');
const EDITOR_PATH = require.resolve('../src/detail/editor.js');

/**
 * 重新加载业务模块（模拟应用重启后重新加载业务代码，存储仍在）。
 *
 * @returns {{store: object, editor: object}}
 */
function reloadModules() {
  delete require.cache[STORE_PATH];
  delete require.cache[EDITOR_PATH];
  return {
    store: require(STORE_PATH),
    editor: require(EDITOR_PATH)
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
      amount_cents: 3500,
      category_id: 'expense_food',
      note: '午餐'
    },
    overrides
  );
}

/**
 * 从存储层读取指定编号的记录（绕过编辑器，直接看落盘结果）。
 *
 * @param {object} store 存储层
 * @param {string} id 记录编号
 * @returns {Promise<object|null>}
 */
async function readStored(store, id) {
  const result = await store.queryRecords();
  assert.strictEqual(result.success, true, '读取存储必须成功');
  return result.records.find((item) => item.id === id) || null;
}

test('金额由 3500 分改为 4500 分后存储为新值且 updated 为 true', async () => {
  await resetStorage();

  const { store, editor } = reloadModules();
  const added = await store.addRecord(makeInput({ amount_cents: 3500 }));
  assert.strictEqual(added.success, true, '前置写入必须成功');
  const id = added.records[0].id;

  const result = await editor.updateFields(id, { amount_cents: 4500 });

  assert.ok(result && typeof result === 'object', '结果必须是对象');
  assert.strictEqual(result.success, true, '修改成功时 success 必须为 true');
  assert.strictEqual(result.updated, true, '修改成功时 updated 必须为 true');
  assert.strictEqual(result.error, undefined, '成功时不能带 error');

  const stored = await readStored(store, id);
  assert.ok(stored, '记录必须仍然存在');
  assert.strictEqual(stored.amount_cents, 4500, '存储中金额必须是 4500 分');
  assert.strictEqual(typeof stored.amount_cents, 'number', '金额必须是数字');
  assert.ok(Number.isSafeInteger(stored.amount_cents), '金额必须是整数分');
  // 未修改的字段保持原值
  assert.strictEqual(stored.category_id, 'expense_food');
  assert.strictEqual(stored.note, '午餐');
  assert.strictEqual(stored.date, '2024-03-01');
  assert.strictEqual(stored.type, 'expense');
});

test('分类编号与备注同时更新成功', async () => {
  await resetStorage();

  const { store, editor } = reloadModules();
  const added = await store.addRecord(
    makeInput({ amount_cents: 3500, category_id: 'expense_food', note: '午餐' })
  );
  assert.strictEqual(added.success, true);
  const id = added.records[0].id;

  const result = await editor.updateFields(id, {
    amount_cents: 4500,
    category_id: 'expense_transport',
    note: '打车回家'
  });

  assert.strictEqual(result.success, true);
  assert.strictEqual(result.updated, true);

  const stored = await readStored(store, id);
  assert.ok(stored);
  assert.strictEqual(stored.amount_cents, 4500, '金额必须为新值');
  assert.strictEqual(stored.category_id, 'expense_transport', '分类编号必须为新值');
  assert.strictEqual(stored.note, '打车回家', '备注必须为新值');

  // 返回的 record 也是新值
  assert.strictEqual(result.record.amount_cents, 4500);
  assert.strictEqual(result.record.category_id, 'expense_transport');
  assert.strictEqual(result.record.note, '打车回家');
});

test('只改备注时金额与分类保持原值', async () => {
  await resetStorage();

  const { store, editor } = reloadModules();
  const added = await store.addRecord(makeInput({ amount_cents: 3500 }));
  const id = added.records[0].id;

  const result = await editor.updateFields(id, { note: '改成晚饭' });
  assert.strictEqual(result.success, true);
  assert.strictEqual(result.updated, true);

  const stored = await readStored(store, id);
  assert.strictEqual(stored.note, '改成晚饭');
  assert.strictEqual(stored.amount_cents, 3500, '未提供的金额保持原值');
  assert.strictEqual(stored.category_id, 'expense_food', '未提供的分类保持原值');
});

test('不存在的编号返回 record_not_found 且 updated 为 false', async () => {
  await resetStorage();

  const { store, editor } = reloadModules();
  const added = await store.addRecord(makeInput());
  assert.strictEqual(added.success, true);

  const result = await editor.updateFields('not-exist-id', { amount_cents: 4500 });

  assert.ok(result && typeof result === 'object');
  assert.strictEqual(result.success, false);
  assert.strictEqual(result.updated, false);
  assert.strictEqual(result.error, 'record_not_found', '必须标记 record_not_found');
});

test('空存储时任意编号均返回 record_not_found', async () => {
  await resetStorage();

  const { editor } = reloadModules();
  const result = await editor.updateFields('any-id', { amount_cents: 4500 });

  assert.strictEqual(result.success, false);
  assert.strictEqual(result.updated, false);
  assert.strictEqual(result.error, 'record_not_found');
});

test('非法金额校验失败且不写存储', async () => {
  await resetStorage();

  const { store, editor } = reloadModules();
  const added = await store.addRecord(makeInput({ amount_cents: 3500 }));
  const id = added.records[0].id;

  for (const bad of [0, -100, 12.5, '4500', null]) {
    const result = await editor.updateFields(id, { amount_cents: bad });
    assert.strictEqual(result.success, false, '非法金额必须失败：' + String(bad));
    assert.strictEqual(result.updated, false);
    assert.strictEqual(result.error, 'invalid_amount');
    assert.strictEqual(result.field, 'amount_cents');
  }

  const stored = await readStored(store, id);
  assert.strictEqual(stored.amount_cents, 3500, '校验失败时存储金额不能被改动');
});

test('超长备注校验失败且不写存储', async () => {
  await resetStorage();

  const { store, editor } = reloadModules();
  const added = await store.addRecord(makeInput({ note: '原始备注' }));
  const id = added.records[0].id;

  const result = await editor.updateFields(id, { note: 'a'.repeat(51) });
  assert.strictEqual(result.success, false);
  assert.strictEqual(result.updated, false);
  assert.strictEqual(result.error, 'note_too_long');
  assert.strictEqual(result.field, 'note');

  const stored = await readStored(store, id);
  assert.strictEqual(stored.note, '原始备注', '校验失败时存储备注不能被改动');
});

test('分类不属于所选收支类型时校验失败且不写存储', async () => {
  await resetStorage();

  const { store, editor } = reloadModules();
  const added = await store.addRecord(makeInput({ type: 'expense' }));
  const id = added.records[0].id;

  const result = await editor.updateFields(id, { category_id: 'income_salary' });
  assert.strictEqual(result.success, false);
  assert.strictEqual(result.updated, false);
  assert.strictEqual(result.error, 'invalid_category');
  assert.strictEqual(result.field, 'category_id');

  const stored = await readStored(store, id);
  assert.strictEqual(stored.category_id, 'expense_food', '校验失败时存储分类不能被改动');
});

test('写入失败透传 storage_write_failed', async () => {
  await resetStorage();

  const { store, editor } = reloadModules();
  const added = await store.addRecord(makeInput({ amount_cents: 3500 }));
  const id = added.records[0].id;

  const original = store.updateRecord;
  store.updateRecord = async () => ({ success: false, error: 'storage_write_failed' });
  try {
    const result = await editor.updateFields(id, { amount_cents: 4500 });
    assert.strictEqual(result.success, false);
    assert.strictEqual(result.updated, false);
    assert.strictEqual(result.error, 'storage_write_failed');
  } finally {
    store.updateRecord = original;
  }
});

test('非法入参返回 invalid_id / invalid_input', async () => {
  await resetStorage();

  const { editor } = reloadModules();

  const emptyId = await editor.updateFields('', { amount_cents: 4500 });
  assert.strictEqual(emptyId.success, false);
  assert.strictEqual(emptyId.error, 'invalid_id');

  const badChanges = await editor.updateFields('some-id', null);
  assert.strictEqual(badChanges.success, false);
  assert.strictEqual(badChanges.error, 'invalid_input');
});
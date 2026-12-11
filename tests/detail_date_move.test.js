'use strict';

/**
 * 修改日期后的月份归属迁移测试（F-07 / F-03 / M6 / C7）。
 *
 * 覆盖点：
 *   1. 2025-03-20 改到 2025-02-15：按 2025-02 查询命中该笔，按 2025-03 不再命中；
 *   2. 记录编号不变、记录总数不增加（不产生副本）；
 *   3. 除日期外的字段（类型 / 金额 / 分类 / 备注）保持原值；
 *   4. 多笔记录时只迁移目标那一笔，其余记录的月份归属不变；
 *   5. 日期格式非法返回 invalid_date 且存储不变；
 *   6. 编号不存在返回 record_not_found；编号非法返回 invalid_id；
 *   7. 写入失败透传 storage_write_failed 且存储不变。
 */

const test = require('node:test');
const assert = require('node:assert');

const ADAPTER_PATH = require.resolve('../src/storage/adapter.js');
const STORE_PATH = require.resolve('../src/record-store.js');
const LOADER_PATH = require.resolve('../src/detail/loader.js');
const MOVER_PATH = require.resolve('../src/detail/dateMover.js');

/**
 * 重新加载业务模块（模拟应用重启后重新加载业务代码，存储仍在）。
 *
 * @returns {{store: object, loader: object, mover: object}}
 */
function reloadModules() {
  delete require.cache[STORE_PATH];
  delete require.cache[LOADER_PATH];
  delete require.cache[MOVER_PATH];
  return {
    store: require(STORE_PATH),
    loader: require(LOADER_PATH),
    mover: require(MOVER_PATH)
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
      date: '2025-03-20',
      type: 'expense',
      amount_cents: 100,
      category_id: 'food',
      note: '午餐'
    },
    overrides
  );
}

test('从 2025-03-20 改到 2025-02-15 后按 2025-02 命中、按 2025-03 不再命中', async () => {
  await resetStorage();

  const { store, mover } = reloadModules();
  const added = await store.addRecord(makeInput({ amount_cents: 2580, note: '迁移目标' }));
  assert.strictEqual(added.success, true, '前置写入必须成功');
  const id = added.records[0].id;

  const beforeFeb = await store.queryRecords({ month: '2025-02' });
  const beforeMar = await store.queryRecords({ month: '2025-03' });
  assert.strictEqual(beforeFeb.records.length, 0, '改日期前 2025-02 不应命中');
  assert.strictEqual(beforeMar.records.length, 1, '改日期前 2025-03 应命中');

  const result = await mover.moveDate(id, '2025-02-15');

  assert.ok(result && typeof result === 'object', '结果必须是对象');
  assert.strictEqual(result.success, true, '迁移成功时 success 必须为 true');
  assert.strictEqual(result.updated, true, '迁移成功时 updated 必须为 true');
  assert.strictEqual(result.error, undefined, '成功时不能带 error');
  assert.strictEqual(result.from_month, '2025-03', 'from_month 应为原月份');
  assert.strictEqual(result.to_month, '2025-02', 'to_month 应为新月份');
  assert.strictEqual(result.record.id, id, '返回记录的编号必须不变');
  assert.strictEqual(result.record.date, '2025-02-15', '返回记录的日期必须是新日期');

  const afterFeb = await store.queryRecords({ month: '2025-02' });
  const afterMar = await store.queryRecords({ month: '2025-03' });

  assert.strictEqual(afterFeb.success, true);
  assert.strictEqual(afterFeb.records.length, 1, '改日期后 2025-02 应命中该笔');
  assert.strictEqual(afterFeb.records[0].id, id, '2025-02 命中的必须是同一编号');
  assert.strictEqual(afterFeb.records[0].date, '2025-02-15');

  assert.strictEqual(afterMar.success, true);
  assert.strictEqual(afterMar.records.length, 0, '改日期后 2025-03 不应再命中该笔');
  assert.ok(
    afterMar.records.every((item) => item.id !== id),
    '2025-03 结果中不能出现该编号'
  );
});

test('迁移后记录编号不变、总数不增加且其余字段保持原值', async () => {
  await resetStorage();

  const { store, mover } = reloadModules();
  const added = await store.addRecord(
    makeInput({ amount_cents: 4321, category_id: 'food', note: '保持原值' })
  );
  assert.strictEqual(added.success, true);
  const id = added.records[0].id;

  const beforeAll = await store.queryRecords();
  assert.strictEqual(beforeAll.records.length, 1, '迁移前总数为 1');

  const result = await mover.moveDate(id, '2025-02-15');
  assert.strictEqual(result.success, true);

  const afterAll = await store.queryRecords();
  assert.strictEqual(afterAll.records.length, 1, '迁移后总数仍为 1，不产生副本');
  assert.strictEqual(afterAll.records[0].id, id, '记录编号必须不变');
  assert.strictEqual(afterAll.records[0].date, '2025-02-15', '日期必须已更新');
  assert.strictEqual(afterAll.records[0].type, 'expense', '收支类型保持原值');
  assert.strictEqual(afterAll.records[0].amount_cents, 4321, '金额保持原值（分）');
  assert.strictEqual(afterAll.records[0].category_id, 'food', '分类保持原值');
  assert.strictEqual(afterAll.records[0].note, '保持原值', '备注保持原值');
});

test('多笔记录时只迁移目标那一笔，其余记录月份归属不变', async () => {
  await resetStorage();

  const { store, mover } = reloadModules();
  const first = await store.addRecord(makeInput({ date: '2025-03-05', amount_cents: 111 }));
  const second = await store.addRecord(makeInput({ date: '2025-03-20', amount_cents: 222 }));
  const third = await store.addRecord(makeInput({ date: '2025-04-01', amount_cents: 333 }));
  assert.strictEqual(first.success, true);
  assert.strictEqual(second.success, true);
  assert.strictEqual(third.success, true);

  const targetId = second.records[1].id;
  const result = await mover.moveDate(targetId, '2025-02-15');
  assert.strictEqual(result.success, true);

  const feb = await store.queryRecords({ month: '2025-02' });
  assert.strictEqual(feb.records.length, 1, '2025-02 只应命中被迁移的那一笔');
  assert.strictEqual(feb.records[0].id, targetId);

  const mar = await store.queryRecords({ month: '2025-03' });
  assert.strictEqual(mar.records.length, 1, '2025-03 只剩未被迁移的那一笔');
  assert.strictEqual(mar.records[0].id, first.records[0].id);

  const apr = await store.queryRecords({ month: '2025-04' });
  assert.strictEqual(apr.records.length, 1, '2025-04 不受影响');
  assert.strictEqual(apr.records[0].id, third.records[2].id);

  const all = await store.queryRecords();
  assert.strictEqual(all.records.length, 3, '总数不变');
});

test('日期格式非法返回 invalid_date 且存储不变', async () => {
  await resetStorage();

  const { store, mover } = reloadModules();
  const added = await store.addRecord(makeInput({ date: '2025-03-20' }));
  assert.strictEqual(added.success, true);
  const id = added.records[0].id;

  const badDates = [
    '',
    '2025-2-15',
    '2025/02/15',
    '20250215',
    '2025-13-01',
    '2025-02-30',
    '2025-02-15 ',
    null,
    undefined,
    20250215,
    {}
  ];

  for (const bad of badDates) {
    const result = await mover.moveDate(id, bad);
    assert.strictEqual(result.success, false, '非法日期必须失败：' + String(bad));
    assert.strictEqual(result.error, 'invalid_date', '非法日期必须标记 invalid_date');
    assert.strictEqual(result.updated, false);
    assert.strictEqual(result.field, 'date');
  }

  const all = await store.queryRecords();
  assert.strictEqual(all.records.length, 1);
  assert.strictEqual(all.records[0].date, '2025-03-20', '校验失败不应改动存储中的日期');
});

test('编号不存在返回 record_not_found，编号非法返回 invalid_id', async () => {
  await resetStorage();

  const { store, mover } = reloadModules();
  const added = await store.addRecord(makeInput({ date: '2025-03-20' }));
  assert.strictEqual(added.success, true);

  const missing = await mover.moveDate('not-exist-id', '2025-02-15');
  assert.strictEqual(missing.success, false);
  assert.strictEqual(missing.error, 'record_not_found');
  assert.strictEqual(missing.updated, false);

  for (const bad of ['', '   ', null, undefined, 123, {}]) {
    const result = await mover.moveDate(bad, '2025-02-15');
    assert.strictEqual(result.success, false, '非法编号必须失败');
    assert.strictEqual(result.error, 'invalid_id', '非法编号必须标记 invalid_id');
    assert.strictEqual(result.updated, false);
  }

  const all = await store.queryRecords();
  assert.strictEqual(all.records.length, 1, '失败调用不应改变存储内容');
  assert.strictEqual(all.records[0].date, '2025-03-20');
});

test('写入失败时透传 storage_write_failed 且存储不变', async () => {
  await resetStorage();

  const { store, mover } = reloadModules();
  const added = await store.addRecord(makeInput({ date: '2025-03-20' }));
  assert.strictEqual(added.success, true);
  const id = added.records[0].id;

  const adapter = require(ADAPTER_PATH);
  const originalSetItem = adapter.setItem;
  adapter.setItem = async () => {
    throw new Error('disk full');
  };

  let result;
  try {
    result = await mover.moveDate(id, '2025-02-15');
  } finally {
    adapter.setItem = originalSetItem;
  }

  assert.strictEqual(result.success, false, '写入失败时 success 必须为 false');
  assert.strictEqual(result.error, 'storage_write_failed', '写入失败必须透传 storage_write_failed');
  assert.strictEqual(result.updated, false);

  const mar = await store.queryRecords({ month: '2025-03' });
  assert.strictEqual(mar.records.length, 1, '写入失败后仍归属原月份');
  const feb = await store.queryRecords({ month: '2025-02' });
  assert.strictEqual(feb.records.length, 0, '写入失败后不应出现在新月份');
});
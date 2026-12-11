'use strict';

/**
 * 修改 / 删除后的列表、搜索与汇总同步刷新测试（F-07 / F-05 / F-06 / M6 / C7）。
 *
 * 覆盖点：
 *   1. 保存修改金额后：月度汇总合计与列表查询结果都读到新值，缓存不再返回旧值；
 *   2. 改日期后：原月份列表 / 汇总不再包含该笔，新月份列表 / 汇总包含该笔；
 *   3. 删除后：列表、搜索结果与月度汇总都不再包含该笔；
 *   4. 修改备注后：搜索结果读到新备注，旧关键词不再命中；
 *   5. 写操作失败（记录不存在 / 校验失败）时不失效缓存，缓存内容保持有效；
 *   6. invalidateAll 清空三个分区并递增版本号；
 *   7. 缓存返回副本，调用方改动不会污染缓存；
 *   8. 成功判定只依赖 C7 契约字段 updated，不依赖 success；
 *   9. 计算期间发生失效时，旧结果不会被写回缓存（竞态防护）。
 *
 * 隔离策略：
 *   每个用例前清空底层存储，并清除被测业务模块（含 refresh 依赖的
 *   editor / dateMover / remover / query / summary / record-store）的 require 缓存，
 *   确保模块级缓存与状态不会在用例之间互相污染。
 */

const test = require('node:test');
const assert = require('node:assert');

const ADAPTER_PATH = require.resolve('../src/storage/adapter.js');

/** 被测业务模块及其依赖（重新加载时一并清理，避免模块级状态串味） */
const MODULE_PATHS = [
  '../src/record-store.js',
  '../src/detail/editor.js',
  '../src/detail/dateMover.js',
  '../src/detail/remover.js',
  '../src/detail/validate.js',
  '../src/list/query.js',
  '../src/list/filterMonth.js',
  '../src/list/filterCategory.js',
  '../src/list/searchKeyword.js',
  '../src/summary/index.js',
  '../src/summary/month.js',
  '../src/summary/totals.js',
  '../src/summary/category_breakdown.js',
  '../src/summary/percentage.js',
  '../src/detail/refresh.js'
].map((p) => require.resolve(p));

/**
 * 重新加载业务模块（模拟应用重启后重新加载业务代码，存储仍在）。
 *
 * @returns {{store: object, refresh: object}}
 */
function reloadModules() {
  for (const path of MODULE_PATHS) {
    delete require.cache[path];
  }
  return {
    store: require('../src/record-store.js'),
    refresh: require('../src/detail/refresh.js')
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
      category_id: 'expense_food',
      note: '午餐'
    },
    overrides
  );
}

test('保存修改金额后月度汇总合计与列表查询结果均为新值，缓存不再返回旧值', async () => {
  await resetStorage();

  const { store, refresh } = reloadModules();
  const added = await store.addRecord(
    makeInput({ amount_cents: 3500, category_id: 'expense_food', note: '午餐' })
  );
  assert.strictEqual(added.success, true, '前置写入必须成功');
  const id = added.records[0].id;

  // 先读一次，把旧值写入缓存
  const beforeSummary = await refresh.querySummary('2024-03');
  const beforeList = await refresh.queryList({ month: '2024-03' });
  assert.strictEqual(beforeSummary.expense_total_cents, 3500, '修改前汇总应为 3500 分');
  assert.strictEqual(beforeList.length, 1, '修改前列表应有 1 条');
  assert.strictEqual(beforeList[0].amount_cents, 3500, '修改前列表金额应为 3500 分');
  assert.strictEqual(refresh.isCacheEmpty(refresh.CACHE_KEYS.SUMMARY), false, '汇总缓存应已填充');
  assert.strictEqual(refresh.isCacheEmpty(refresh.CACHE_KEYS.LIST), false, '列表缓存应已填充');

  // 保存修改：金额 3500 → 4500
  const saved = await refresh.saveChanges(id, { amount_cents: 4500 });
  assert.strictEqual(saved.updated, true, '保存修改后 updated 必须为 true');
  assert.strictEqual(saved.invalidated, true, '保存成功后必须触发失效通知');

  // 失效后缓存被清空
  assert.strictEqual(refresh.isCacheEmpty(refresh.CACHE_KEYS.SUMMARY), true, '汇总缓存应被清空');
  assert.strictEqual(refresh.isCacheEmpty(refresh.CACHE_KEYS.LIST), true, '列表缓存应被清空');
  assert.strictEqual(refresh.isCacheEmpty(refresh.CACHE_KEYS.SEARCH), true, '搜索缓存应被清空');

  // 再次读取：必须重新计算，读到新值
  const afterSummary = await refresh.querySummary('2024-03');
  const afterList = await refresh.queryList({ month: '2024-03' });
  assert.strictEqual(afterSummary.expense_total_cents, 4500, '修改后汇总合计应为 4500 分');
  assert.strictEqual(afterSummary.balance_cents, -4500, '修改后结余应为 -4500 分');
  assert.strictEqual(afterList.length, 1, '修改后列表仍应有 1 条');
  assert.strictEqual(afterList[0].amount_cents, 4500, '修改后列表金额应为 4500 分');

  // 分类明细同步更新
  const food = afterSummary.category_breakdown.find((item) => item.category_id === 'expense_food');
  assert.ok(food, '分类明细应包含 expense_food');
  assert.strictEqual(food.amount_cents, 4500, '分类明细金额应为 4500 分');
});

test('改日期后原月份列表与汇总不再包含该笔，新月份包含该笔', async () => {
  await resetStorage();

  const { store, refresh } = reloadModules();
  const added = await store.addRecord(
    makeInput({ date: '2024-03-15', amount_cents: 2000, note: '搬家' })
  );
  assert.strictEqual(added.success, true);
  const id = added.records[0].id;

  // 预热两个月份的缓存
  const marchBefore = await refresh.querySummary('2024-03');
  const aprilBefore = await refresh.querySummary('2024-04');
  const marchListBefore = await refresh.queryList({ month: '2024-03' });
  const aprilListBefore = await refresh.queryList({ month: '2024-04' });
  assert.strictEqual(marchBefore.expense_total_cents, 2000, '3 月汇总应为 2000 分');
  assert.strictEqual(aprilBefore.expense_total_cents, 0, '4 月汇总应为 0 分');
  assert.strictEqual(marchListBefore.length, 1, '3 月列表应有 1 条');
  assert.strictEqual(aprilListBefore.length, 0, '4 月列表应为空');

  // 改日期：3 月 → 4 月
  const moved = await refresh.changeDate(id, '2024-04-02');
  assert.strictEqual(moved.updated, true, '改日期后 updated 必须为 true');
  assert.strictEqual(moved.from_month, '2024-03');
  assert.strictEqual(moved.to_month, '2024-04');
  assert.strictEqual(moved.invalidated, true, '改日期成功后必须触发失效通知');

  const marchAfter = await refresh.querySummary('2024-03');
  const aprilAfter = await refresh.querySummary('2024-04');
  const marchListAfter = await refresh.queryList({ month: '2024-03' });
  const aprilListAfter = await refresh.queryList({ month: '2024-04' });

  assert.strictEqual(marchAfter.expense_total_cents, 0, '改日期后 3 月汇总应为 0 分');
  assert.strictEqual(aprilAfter.expense_total_cents, 2000, '改日期后 4 月汇总应为 2000 分');
  assert.strictEqual(marchListAfter.length, 0, '改日期后 3 月列表应为空');
  assert.strictEqual(aprilListAfter.length, 1, '改日期后 4 月列表应有 1 条');
  assert.strictEqual(aprilListAfter[0].date, '2024-04-02', '列表应读到新日期');
});

test('删除后列表、搜索结果与月度汇总都不再包含该笔', async () => {
  await resetStorage();

  const { store, refresh } = reloadModules();
  const first = await store.addRecord(
    makeInput({ date: '2024-05-01', amount_cents: 1000, note: '早餐' })
  );
  const second = await store.addRecord(
    makeInput({ date: '2024-05-02', amount_cents: 2500, note: '晚餐' })
  );
  assert.strictEqual(first.success, true);
  assert.strictEqual(second.success, true);
  const targetId = second.records[1].id;

  // 预热缓存
  const summaryBefore = await refresh.querySummary('2024-05');
  const listBefore = await refresh.queryList({ month: '2024-05' });
  const searchBefore = await refresh.queryList({ month: '2024-05', keyword: '晚餐' });
  assert.strictEqual(summaryBefore.expense_total_cents, 3500, '删除前汇总应为 3500 分');
  assert.strictEqual(listBefore.length, 2, '删除前列表应有 2 条');
  assert.strictEqual(searchBefore.length, 1, '删除前搜索应命中 1 条');

  const removed = await refresh.deleteRecord(targetId);
  assert.strictEqual(removed.updated, true, '删除后 updated 必须为 true');
  assert.strictEqual(removed.count, 1, '删除后剩余 1 条');
  assert.strictEqual(removed.invalidated, true, '删除成功后必须触发失效通知');

  const summaryAfter = await refresh.querySummary('2024-05');
  const listAfter = await refresh.queryList({ month: '2024-05' });
  const searchAfter = await refresh.queryList({ month: '2024-05', keyword: '晚餐' });

  assert.strictEqual(summaryAfter.expense_total_cents, 1000, '删除后汇总应为 1000 分');
  assert.strictEqual(listAfter.length, 1, '删除后列表应有 1 条');
  assert.strictEqual(listAfter[0].id, first.records[0].id, '列表应只剩第一笔');
  assert.strictEqual(searchAfter.length, 0, '删除后搜索不应再命中该笔');
});

test('修改备注后搜索结果读到新备注，旧关键词不再命中', async () => {
  await resetStorage();

  const { store, refresh } = reloadModules();
  const added = await store.addRecord(
    makeInput({ date: '2024-06-10', amount_cents: 800, note: '旧备注' })
  );
  assert.strictEqual(added.success, true);
  const id = added.records[0].id;

  const oldHit = await refresh.queryList({ keyword: '旧备注' });
  const newHitBefore = await refresh.queryList({ keyword: '新备注' });
  assert.strictEqual(oldHit.length, 1, '修改前旧关键词应命中 1 条');
  assert.strictEqual(newHitBefore.length, 0, '修改前新关键词不应命中');

  const saved = await refresh.saveChanges(id, { note: '新备注' });
  assert.strictEqual(saved.updated, true);
  assert.strictEqual(saved.invalidated, true);

  const oldHitAfter = await refresh.queryList({ keyword: '旧备注' });
  const newHitAfter = await refresh.queryList({ keyword: '新备注' });
  assert.strictEqual(oldHitAfter.length, 0, '修改后旧关键词不应再命中');
  assert.strictEqual(newHitAfter.length, 1, '修改后新关键词应命中 1 条');
  assert.strictEqual(newHitAfter[0].note, '新备注', '搜索结果应读到新备注');
});

test('写操作失败时不失效缓存，缓存内容保持有效', async () => {
  await resetStorage();

  const { store, refresh } = reloadModules();
  const added = await store.addRecord(
    makeInput({ date: '2024-07-01', amount_cents: 1200, note: '房租' })
  );
  assert.strictEqual(added.success, true);
  const id = added.records[0].id;

  const summaryBefore = await refresh.querySummary('2024-07');
  assert.strictEqual(summaryBefore.expense_total_cents, 1200);
  const revisionBefore = refresh.getRevision();

  // 记录不存在：保存修改失败
  const missing = await refresh.saveChanges('not-exist-id', { amount_cents: 9999 });
  assert.strictEqual(missing.updated, false, '记录不存在时 updated 必须为 false');
  assert.strictEqual(missing.error, 'record_not_found');
  assert.strictEqual(missing.invalidated, false, '写操作失败不应触发失效通知');

  // 校验失败：非法金额
  const invalid = await refresh.saveChanges(id, { amount_cents: -1 });
  assert.strictEqual(invalid.updated, false, '非法金额时 updated 必须为 false');
  assert.strictEqual(invalid.error, 'invalid_amount');
  assert.strictEqual(invalid.invalidated, false, '校验失败不应触发失效通知');

  // 删除不存在编号
  const missingDelete = await refresh.deleteRecord('not-exist-id');
  assert.strictEqual(missingDelete.updated, false);
  assert.strictEqual(missingDelete.error, 'record_not_found');
  assert.strictEqual(missingDelete.invalidated, false);

  // 非法日期
  const badDate = await refresh.changeDate(id, '2024-02-30');
  assert.strictEqual(badDate.updated, false);
  assert.strictEqual(badDate.error, 'invalid_date');
  assert.strictEqual(badDate.invalidated, false);

  assert.strictEqual(refresh.getRevision(), revisionBefore, '失败操作不应改变版本号');
  assert.strictEqual(
    refresh.isCacheEmpty(refresh.CACHE_KEYS.SUMMARY),
    false,
    '失败操作不应清空汇总缓存'
  );

  const summaryAfter = await refresh.querySummary('2024-07');
  assert.strictEqual(summaryAfter.expense_total_cents, 1200, '缓存仍应返回原值');
});

test('invalidateAll 清空三个缓存分区并递增版本号', async () => {
  await resetStorage();

  const { store, refresh } = reloadModules();
  const added = await store.addRecord(makeInput({ date: '2024-08-01', amount_cents: 600 }));
  assert.strictEqual(added.success, true);

  await refresh.querySummary('2024-08');
  await refresh.queryList({ month: '2024-08' });
  await refresh.queryList({ keyword: '午餐' });

  assert.strictEqual(refresh.isCacheEmpty(refresh.CACHE_KEYS.SUMMARY), false);
  assert.strictEqual(refresh.isCacheEmpty(refresh.CACHE_KEYS.LIST), false);
  assert.strictEqual(refresh.isCacheEmpty(refresh.CACHE_KEYS.SEARCH), false);

  const revisionBefore = refresh.getRevision();
  const result = refresh.invalidateAll();

  assert.strictEqual(result.invalidated, true);
  assert.strictEqual(result.revision, revisionBefore + 1, '版本号应递增 1');
  assert.strictEqual(refresh.getRevision(), revisionBefore + 1);
  assert.strictEqual(refresh.isCacheEmpty(refresh.CACHE_KEYS.SUMMARY), true);
  assert.strictEqual(refresh.isCacheEmpty(refresh.CACHE_KEYS.LIST), true);
  assert.strictEqual(refresh.isCacheEmpty(refresh.CACHE_KEYS.SEARCH), true);

  // 失效后重新读取仍能拿到正确数据
  const summary = await refresh.querySummary('2024-08');
  assert.strictEqual(summary.expense_total_cents, 600);
});

test('缓存返回副本，调用方改动不会污染缓存', async () => {
  await resetStorage();

  const { store, refresh } = reloadModules();
  const added = await store.addRecord(
    makeInput({ date: '2024-09-01', amount_cents: 700, note: '打车' })
  );
  assert.strictEqual(added.success, true);

  const first = await refresh.queryList({ month: '2024-09' });
  first[0].amount_cents = 999999;
  first.push({ id: 'fake' });

  const second = await refresh.queryList({ month: '2024-09' });
  assert.strictEqual(second.length, 1, '缓存不应被调用方 push 污染');
  assert.strictEqual(second[0].amount_cents, 700, '缓存不应被调用方改动污染');

  const summaryFirst = await refresh.querySummary('2024-09');
  summaryFirst.expense_total_cents = 123456;
  const summarySecond = await refresh.querySummary('2024-09');
  assert.strictEqual(summarySecond.expense_total_cents, 700, '汇总缓存不应被调用方改动污染');
});

test('成功判定只依赖 C7 契约字段 updated，不依赖 success', async () => {
  await resetStorage();

  const { store, refresh } = reloadModules();
  const added = await store.addRecord(
    makeInput({ date: '2024-10-01', amount_cents: 1500, note: '水电' })
  );
  assert.strictEqual(added.success, true);
  const id = added.records[0].id;

  await refresh.querySummary('2024-10');
  assert.strictEqual(refresh.isCacheEmpty(refresh.CACHE_KEYS.SUMMARY), false);

  // 底层按 C7 只保证 updated:true，不保证 success 字段
  const saved = await refresh.saveChanges(id, { amount_cents: 1800 });
  assert.strictEqual(saved.updated, true);
  assert.strictEqual(saved.invalidated, true, 'updated 为 true 时必须触发失效');
  assert.strictEqual(refresh.isCacheEmpty(refresh.CACHE_KEYS.SUMMARY), true, '缓存必须被清空');

  const summary = await refresh.querySummary('2024-10');
  assert.strictEqual(summary.expense_total_cents, 1800, '汇总应读到新值');
});

test('计算期间发生失效时，旧结果不会被写回缓存', async () => {
  await resetStorage();

  const { store, refresh } = reloadModules();
  const added = await store.addRecord(
    makeInput({ date: '2024-11-01', amount_cents: 900, note: '话费' })
  );
  assert.strictEqual(added.success, true);
  const id = added.records[0].id;

  // 并发发起读取与写操作：读取在 await 存储期间可能被写操作失效
  const pendingRead = refresh.querySummary('2024-11');
  const pendingWrite = refresh.saveChanges(id, { amount_cents: 1300 });
  await Promise.all([pendingRead, pendingWrite]);

  // 无论竞态如何，最终读取必须反映最新值，且缓存不得残留旧值
  const summary = await refresh.querySummary('2024-11');
  assert.strictEqual(summary.expense_total_cents, 1300, '最终汇总必须为最新值 1300 分');

  const list = await refresh.queryList({ month: '2024-11' });
  assert.strictEqual(list.length, 1);
  assert.strictEqual(list[0].amount_cents, 1300, '最终列表必须为最新值 1300 分');
});

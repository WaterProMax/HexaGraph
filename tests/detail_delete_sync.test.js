'use strict';

/**
 * 删除后列表、搜索与汇总同时消失的验收测试（F-07 / F-06 / F-05 / M6）。
 *
 * 场景：
 *   构造含备注关键词“咖啡”的一笔本月支出（另有一笔同分类支出与一笔其他分类支出作为对照），
 *   从详情页删除该笔后，断言：
 *     1. 按月列表不再包含该笔（其余记录保留）；
 *     2. 按关键词“咖啡”的搜索结果不再包含该笔（删除前确实命中）；
 *     3. 本月支出合计按删除后重算（减少该笔金额）；
 *     4. 该分类占比同步下降（分类金额减少、占比不高于删除前）。
 *
 * 全部断言都走真实业务模块：
 *   - 详情删除：src/detail/remover.js（removeRecord）
 *   - 列表 / 搜索 / 汇总：src/detail/refresh.js（queryList / querySummary，带缓存）
 *   - 详情读取：src/detail/loader.js（loadRecord）
 * 不重写业务逻辑，只校验对外契约。
 *
 * 隔离策略：
 *   每个用例前清空底层存储，并清除被测业务模块的 require 缓存，
 *   避免模块级缓存（refresh 的 list / search / summary 分区）在用例之间互相污染。
 */

const test = require('node:test');
const assert = require('node:assert');

const ADAPTER_PATH = require.resolve('../src/storage/adapter.js');

/** 被测业务模块及其依赖（重新加载时一并清理，避免模块级状态串味） */
const MODULE_PATHS = [
  '../src/record-store.js',
  '../src/record.js',
  '../src/detail/loader.js',
  '../src/detail/remover.js',
  '../src/detail/editor.js',
  '../src/detail/dateMover.js',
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
 * @returns {{store: object, loader: object, remover: object, refresh: object}}
 */
function reloadModules() {
  for (const path of MODULE_PATHS) {
    delete require.cache[path];
  }
  return {
    store: require('../src/record-store.js'),
    loader: require('../src/detail/loader.js'),
    remover: require('../src/detail/remover.js'),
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

/** 从分类明细里取某分类的金额（分），不存在时返回 0 */
function categoryAmount(summary, categoryId) {
  const item = summary.category_breakdown.find((row) => row.category_id === categoryId);
  return item ? item.amount_cents : 0;
}

/** 从分类明细里取某分类的整数百分比，不存在时返回 0 */
function categoryPercent(summary, categoryId) {
  const item = summary.category_breakdown.find((row) => row.category_id === categoryId);
  return item ? item.percent : 0;
}

/**
 * 构造本月（2024-03）三笔支出：
 *   - 咖啡（expense_food，含关键词“咖啡”，待删除）
 *   - 午餐（expense_food，同分类对照）
 *   - 打车（expense_transport，其他分类对照）
 *
 * @param {object} store 存储层
 * @returns {Promise<{coffeeId: string, lunchId: string, taxiId: string}>}
 */
async function seedMarchExpenses(store) {
  const coffee = await store.addRecord(
    makeInput({ date: '2024-03-05', amount_cents: 3800, category_id: 'expense_food', note: '咖啡' })
  );
  assert.strictEqual(coffee.success, true, '前置写入咖啡支出必须成功');

  const lunch = await store.addRecord(
    makeInput({ date: '2024-03-06', amount_cents: 2000, category_id: 'expense_food', note: '午餐' })
  );
  assert.strictEqual(lunch.success, true, '前置写入午餐支出必须成功');

  const taxi = await store.addRecord(
    makeInput({
      date: '2024-03-07',
      amount_cents: 1200,
      category_id: 'expense_transport',
      note: '打车'
    })
  );
  assert.strictEqual(taxi.success, true, '前置写入打车支出必须成功');

  return {
    coffeeId: coffee.records[0].id,
    lunchId: lunch.records[1].id,
    taxiId: taxi.records[2].id
  };
}

/**
 * 从详情页删除一笔记录，并断言删除成功。
 *
 * 说明：列表 / 搜索 / 汇总的缓存失效由 refresh.deleteRecord 统一负责
 * （见 src/detail/refresh.js 的 withInvalidation），因此这里走 refresh.deleteRecord，
 * 它内部调用 src/detail/remover.js 的 removeRecord 完成真实删除。
 *
 * @param {object} refresh 刷新模块
 * @param {string} recordId 记录编号
 * @returns {Promise<object>} 删除结果
 */
async function deleteFromDetail(refresh, recordId) {
  const removed = await refresh.deleteRecord(recordId);
  assert.strictEqual(removed.updated, true, '删除成功时 updated 必须为 true');
  assert.strictEqual(removed.invalidated, true, '删除成功后必须触发列表 / 搜索 / 汇总失效');
  return removed;
}

test('从详情删除含“咖啡”的本月支出后，按月列表不再包含该笔', async () => {
  await resetStorage();

  const { store, loader, refresh } = reloadModules();
  const { coffeeId, lunchId, taxiId } = await seedMarchExpenses(store);

  // 预热列表缓存：删除前 3 月列表应有 3 条，且包含该笔
  const listBefore = await refresh.queryList({ month: '2024-03' });
  assert.strictEqual(listBefore.length, 3, '删除前 3 月列表应有 3 条');
  assert.ok(
    listBefore.some((item) => item.id === coffeeId),
    '删除前 3 月列表必须包含待删除的咖啡支出'
  );

  // 从详情删除
  const removed = await deleteFromDetail(refresh, coffeeId);
  assert.strictEqual(removed.count, 2, '删除后应剩余 2 条');

  // 详情页再查该笔应查不到
  const detailAfter = await loader.loadRecord(coffeeId);
  assert.strictEqual(detailAfter.success, false, '删除后详情不应再查到该笔');
  assert.strictEqual(detailAfter.error, 'record_not_found', '删除后详情应返回 record_not_found');

  // 按月列表不再包含该笔，其余记录保留
  const listAfter = await refresh.queryList({ month: '2024-03' });
  assert.strictEqual(listAfter.length, 2, '删除后 3 月列表应剩 2 条');
  assert.ok(
    listAfter.every((item) => item.id !== coffeeId),
    '删除后 3 月列表不得包含被删除的咖啡支出'
  );
  assert.deepStrictEqual(
    listAfter.map((item) => item.id).sort(),
    [lunchId, taxiId].sort(),
    '删除后 3 月列表应恰好剩下午餐与打车两笔'
  );

  // 其他月份列表不受影响（仍为空）
  const otherMonth = await refresh.queryList({ month: '2024-04' });
  assert.strictEqual(otherMonth.length, 0, '其他月份列表不应出现该笔');
});

test('从详情删除含“咖啡”的本月支出后，按关键词“咖啡”搜索结果不再包含该笔', async () => {
  await resetStorage();

  const { store, refresh } = reloadModules();
  const { coffeeId } = await seedMarchExpenses(store);

  // 预热搜索缓存：删除前关键词“咖啡”应命中 1 条
  const searchBefore = await refresh.queryList({ keyword: '咖啡' });
  assert.strictEqual(searchBefore.length, 1, '删除前关键词“咖啡”应命中 1 条');
  assert.strictEqual(searchBefore[0].id, coffeeId, '删除前命中的应是被删除的那一笔');
  assert.strictEqual(searchBefore[0].note, '咖啡', '删除前命中的备注应为“咖啡”');

  // 带月份条件的搜索同样命中
  const searchMonthBefore = await refresh.queryList({ month: '2024-03', keyword: '咖啡' });
  assert.strictEqual(searchMonthBefore.length, 1, '删除前按月+关键词搜索应命中 1 条');

  await deleteFromDetail(refresh, coffeeId);

  // 删除后关键词搜索不再命中该笔
  const searchAfter = await refresh.queryList({ keyword: '咖啡' });
  assert.strictEqual(searchAfter.length, 0, '删除后关键词“咖啡”不应再命中任何记录');
  assert.ok(
    searchAfter.every((item) => item.id !== coffeeId),
    '删除后搜索结果不得包含被删除的咖啡支出'
  );

  const searchMonthAfter = await refresh.queryList({ month: '2024-03', keyword: '咖啡' });
  assert.strictEqual(searchMonthAfter.length, 0, '删除后按月+关键词搜索不应再命中');

  // 其他关键词的搜索不受影响
  const lunchSearch = await refresh.queryList({ keyword: '午餐' });
  assert.strictEqual(lunchSearch.length, 1, '删除后其他关键词“午餐”仍应命中 1 条');
});

test('从详情删除含“咖啡”的本月支出后，本月支出合计按删除后重算', async () => {
  await resetStorage();

  const { store, refresh } = reloadModules();
  const { coffeeId } = await seedMarchExpenses(store);

  // 预热汇总缓存：删除前合计 = 3800 + 2000 + 1200 = 7000 分
  const summaryBefore = await refresh.querySummary('2024-03');
  assert.strictEqual(summaryBefore.expense_total_cents, 7000, '删除前本月支出合计应为 7000 分');
  assert.strictEqual(summaryBefore.balance_cents, -7000, '删除前结余应为 -7000 分');

  await deleteFromDetail(refresh, coffeeId);

  // 删除后合计 = 7000 - 3800 = 3200 分
  const summaryAfter = await refresh.querySummary('2024-03');
  assert.strictEqual(
    summaryAfter.expense_total_cents,
    summaryBefore.expense_total_cents - 3800,
    '删除后本月支出合计应减少该笔金额 3800 分'
  );
  assert.strictEqual(summaryAfter.expense_total_cents, 3200, '删除后本月支出合计应为 3200 分');
  assert.strictEqual(summaryAfter.balance_cents, -3200, '删除后结余应按删除后重算为 -3200 分');
  assert.strictEqual(summaryAfter.month, '2024-03', '汇总应回显所选月份');

  // 分类金额之和仍等于支出合计（恒等式不被删除破坏）
  const amountSum = summaryAfter.category_breakdown.reduce(
    (acc, item) => acc + item.amount_cents,
    0
  );
  assert.strictEqual(amountSum, summaryAfter.expense_total_cents, '分类金额之和必须等于支出合计');

  // 其他月份汇总不受影响
  const otherMonth = await refresh.querySummary('2024-04');
  assert.strictEqual(otherMonth.expense_total_cents, 0, '其他月份支出合计应为 0 分');
});

test('从详情删除含“咖啡”的本月支出后，该分类占比同步下降', async () => {
  await resetStorage();

  const { store, refresh } = reloadModules();
  const { coffeeId } = await seedMarchExpenses(store);

  // 预热汇总缓存
  const summaryBefore = await refresh.querySummary('2024-03');
  const foodAmountBefore = categoryAmount(summaryBefore, 'expense_food');
  const foodPercentBefore = categoryPercent(summaryBefore, 'expense_food');
  const transportAmountBefore = categoryAmount(summaryBefore, 'expense_transport');

  assert.strictEqual(foodAmountBefore, 5800, '删除前 food 分类金额应为 3800 + 2000 = 5800 分');
  assert.strictEqual(transportAmountBefore, 1200, '删除前 transport 分类金额应为 1200 分');
  assert.strictEqual(foodPercentBefore, 82, '删除前 food 占比应为 floor(5800/7000*100) = 82%');

  await deleteFromDetail(refresh, coffeeId);

  const summaryAfter = await refresh.querySummary('2024-03');
  const foodAmountAfter = categoryAmount(summaryAfter, 'expense_food');
  const foodPercentAfter = categoryPercent(summaryAfter, 'expense_food');
  const transportAmountAfter = categoryAmount(summaryAfter, 'expense_transport');

  // 该分类金额同步减少该笔金额
  assert.strictEqual(
    foodAmountAfter,
    foodAmountBefore - 3800,
    '删除后 food 分类金额应减少该笔金额 3800 分'
  );
  assert.strictEqual(foodAmountAfter, 2000, '删除后 food 分类金额应为 2000 分');

  // 该分类占比同步下降
  assert.ok(
    foodPercentAfter < foodPercentBefore,
    `删除后 food 占比应下降，删除前 ${foodPercentBefore}%，删除后 ${foodPercentAfter}%`
  );
  assert.strictEqual(foodPercentAfter, 62, '删除后 food 占比应为 floor(2000/3200*100) = 62%');

  // 其他分类金额不受影响
  assert.strictEqual(transportAmountAfter, transportAmountBefore, '未删除分类的金额不应变化');

  // 占比之和仍落在 99%–101%（N-04）
  const percentSum = summaryAfter.category_breakdown.reduce((acc, item) => acc + item.percent, 0);
  assert.ok(percentSum >= 99 && percentSum <= 101, `删除后占比之和应落在 99–101，实际 ${percentSum}`);
});

test('删除后列表、搜索与汇总在同一次操作后同时反映删除结果', async () => {
  await resetStorage();

  const { store, refresh } = reloadModules();
  const { coffeeId } = await seedMarchExpenses(store);

  // 三个视图都先预热，确保后续读到的是缓存失效后的重算结果
  const listBefore = await refresh.queryList({ month: '2024-03' });
  const searchBefore = await refresh.queryList({ keyword: '咖啡' });
  const summaryBefore = await refresh.querySummary('2024-03');
  assert.strictEqual(listBefore.length, 3);
  assert.strictEqual(searchBefore.length, 1);
  assert.strictEqual(summaryBefore.expense_total_cents, 7000);

  await deleteFromDetail(refresh, coffeeId);

  const listAfter = await refresh.queryList({ month: '2024-03' });
  const searchAfter = await refresh.queryList({ keyword: '咖啡' });
  const summaryAfter = await refresh.querySummary('2024-03');

  // 三个视图同时消失 / 重算
  assert.strictEqual(
    listAfter.some((item) => item.id === coffeeId),
    false,
    '按月列表不得再包含该笔'
  );
  assert.strictEqual(
    searchAfter.some((item) => item.id === coffeeId),
    false,
    '关键词搜索结果不得再包含该笔'
  );
  assert.strictEqual(summaryAfter.expense_total_cents, 3200, '本月支出合计应按删除后重算');
  assert.strictEqual(categoryAmount(summaryAfter, 'expense_food'), 2000, '该分类金额应同步下降');

  // 列表条数与汇总口径一致：列表剩余条数 = 2，合计 = 剩余两笔金额之和
  assert.strictEqual(listAfter.length, 2, '列表剩余条数应为 2');
  const remainingSum = listAfter.reduce((acc, item) => acc + item.amount_cents, 0);
  assert.strictEqual(remainingSum, summaryAfter.expense_total_cents, '列表金额之和应等于汇总合计');
});

test('删除不存在的编号时列表、搜索与汇总均保持不变', async () => {
  await resetStorage();

  const { store, refresh } = reloadModules();
  const { coffeeId } = await seedMarchExpenses(store);

  const listBefore = await refresh.queryList({ month: '2024-03' });
  const searchBefore = await refresh.queryList({ keyword: '咖啡' });
  const summaryBefore = await refresh.querySummary('2024-03');

  const removed = await refresh.deleteRecord('not-exist-id');
  assert.strictEqual(removed.updated, false, '删除失败时 updated 必须为 false');
  assert.strictEqual(removed.error, 'record_not_found', '删除不存在编号应返回 record_not_found');
  assert.strictEqual(removed.invalidated, false, '删除失败不应触发失效通知');

  const listAfter = await refresh.queryList({ month: '2024-03' });
  const searchAfter = await refresh.queryList({ keyword: '咖啡' });
  const summaryAfter = await refresh.querySummary('2024-03');

  assert.strictEqual(listAfter.length, listBefore.length, '删除失败不应改变列表条数');
  assert.ok(
    listAfter.some((item) => item.id === coffeeId),
    '删除失败后列表仍应包含原记录'
  );
  assert.strictEqual(searchAfter.length, searchBefore.length, '删除失败不应改变搜索结果');
  assert.strictEqual(
    summaryAfter.expense_total_cents,
    summaryBefore.expense_total_cents,
    '删除失败不应改变本月支出合计'
  );
  assert.strictEqual(
    categoryAmount(summaryAfter, 'expense_food'),
    categoryAmount(summaryBefore, 'expense_food'),
    '删除失败不应改变该分类金额'
  );
});
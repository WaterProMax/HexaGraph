'use strict';

/**
 * 端到端联调：编辑与删除（W8-06 / F-07 / F-05 / F-06 / M6 / C7 / C5）。
 *
 * 链路（全部走真实业务模块，不 mock 业务逻辑）：
 *   列表（C6：src/list/query.js + src/list/rowView.js）
 *     → 详情（M6：src/detail/loader.js）
 *     → 修改（C7：src/detail/refresh.js 的 saveChanges / changeDate / deleteRecord，
 *              底层为 editor / dateMover / remover）
 *     → 列表 / 搜索 / 月度汇总（C5：src/summary/index.js）重新读取
 *
 * 三条改动路径各自独立断言：
 *   1. 金额改为原值 + 10 元（+1000 分）：记录显示值、本月支出合计、分类占比同时按新值更新；
 *   2. 日期改到另一月份：原月份合计扣除该笔、新月份合计计入该笔；
 *   3. 删除该笔：列表、关键词搜索结果与月度汇总中同时消失。
 *
 * 隔离策略：
 *   每个用例前清空底层存储（src/storage/adapter.js 的 `records` 键），
 *   并清除被测业务模块的 require 缓存，避免模块级缓存（refresh 的三处缓存）
 *   在用例之间互相污染。
 */

const test = require('node:test');
const assert = require('node:assert');

const ADAPTER_PATH = require.resolve('../../src/storage/adapter.js');

/** 被测业务模块及其依赖（重新加载时一并清理，避免模块级状态串味） */
const MODULE_PATHS = [
  '../../src/record-store.js',
  '../../src/record.js',
  '../../src/detail/loader.js',
  '../../src/detail/editor.js',
  '../../src/detail/dateMover.js',
  '../../src/detail/remover.js',
  '../../src/detail/validate.js',
  '../../src/detail/refresh.js',
  '../../src/list/query.js',
  '../../src/list/filterMonth.js',
  '../../src/list/filterCategory.js',
  '../../src/list/searchKeyword.js',
  '../../src/list/rowView.js',
  '../../src/summary/index.js',
  '../../src/summary/month.js',
  '../../src/summary/totals.js',
  '../../src/summary/category_breakdown.js',
  '../../src/summary/percentage.js'
].map((p) => require.resolve(p));

/** 金额改动量：10 元 = 1000 分 */
const DELTA_CENTS = 1000;

/**
 * 重新加载业务模块（模拟应用重启后重新加载业务代码，存储仍在）。
 *
 * @returns {{store: object, loader: object, refresh: object, list: object, rowView: object, summary: object}}
 */
function reloadModules() {
  for (const path of MODULE_PATHS) {
    delete require.cache[path];
  }
  return {
    store: require('../../src/record-store.js'),
    loader: require('../../src/detail/loader.js'),
    refresh: require('../../src/detail/refresh.js'),
    list: require('../../src/list/query.js'),
    rowView: require('../../src/list/rowView.js'),
    summary: require('../../src/summary/index.js')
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

/**
 * 通过存储层（C1）写入一笔记录，返回落库后的记录。
 *
 * @param {object} store record-store 模块
 * @param {object} input 记录输入
 * @returns {Promise<object>} 落库记录
 */
async function seed(store, input) {
  const added = await store.addRecord(input);
  assert.strictEqual(added.success, true, '前置写入必须成功：' + JSON.stringify(added));
  return added.records[added.records.length - 1];
}

/**
 * 模拟“列表页”读取：C6 查询 + 行视图映射（列表上用户看到的金额文本）。
 *
 * @param {object} mods reloadModules() 的返回值
 * @param {object} [conditions] 查询条件
 * @returns {Promise<Array<object>>} 列表行
 */
async function readListRows(mods, conditions) {
  const records = await mods.list.queryRecords(conditions || {});
  assert.ok(Array.isArray(records), 'C6 查询必须返回数组');
  return records.map((record) => mods.rowView.toRowView(record, record.category_id));
}

/**
 * 在列表行中按 id 查找。
 *
 * @param {Array<object>} rows 列表行
 * @param {string} id 记录编号
 * @returns {object|undefined}
 */
function findRow(rows, id) {
  return rows.find((row) => row.id === id);
}

/**
 * 取某月汇总中某分类的金额（分）；不存在时返回 0。
 *
 * @param {object} overview C5 概览
 * @param {string} categoryId 分类编号
 * @returns {number}
 */
function categoryAmount(overview, categoryId) {
  const item = overview.category_breakdown.find((entry) => entry.category_id === categoryId);
  return item ? item.amount_cents : 0;
}

/**
 * 取某月汇总中某分类的整数百分比；不存在时返回 0。
 *
 * @param {object} overview C5 概览
 * @param {string} categoryId 分类编号
 * @returns {number}
 */
function categoryPercent(overview, categoryId) {
  const item = overview.category_breakdown.find((entry) => entry.category_id === categoryId);
  return item ? item.percent : 0;
}

test('路径一：金额改为原值 + 10 元后，记录显示值、本月支出合计与分类占比同时更新', async () => {
  await resetStorage();
  const mods = reloadModules();

  // 本月（2024-03）两笔支出：餐饮 3500 分（目标笔）、交通 1500 分（对照笔）
  const target = await seed(mods.store, {
    date: '2024-03-05',
    type: 'expense',
    amount_cents: 3500,
    category_id: 'expense_food',
    note: '午餐 咖啡'
  });
  const other = await seed(mods.store, {
    date: '2024-03-06',
    type: 'expense',
    amount_cents: 1500,
    category_id: 'expense_transport',
    note: '地铁'
  });

  // —— 改动前：从列表进入详情 ——
  const rowsBefore = await readListRows(mods, { month: '2024-03' });
  assert.strictEqual(rowsBefore.length, 2, '改动前本月列表应有 2 条');
  const rowBefore = findRow(rowsBefore, target.id);
  assert.ok(rowBefore, '改动前列表应包含目标记录');
  assert.strictEqual(rowBefore.amount, '35.00', '改动前列表显示金额应为 35.00');
  assert.strictEqual(rowBefore.amountText, '\u221235.00', '改动前列表金额文本应为 −35.00');

  const detailBefore = await mods.loader.loadRecord(target.id);
  assert.strictEqual(detailBefore.success, true, '详情加载必须成功');
  assert.strictEqual(detailBefore.record.amount_cents, 3500, '详情金额应为 3500 分');

  const summaryBefore = await mods.refresh.querySummary('2024-03');
  assert.strictEqual(summaryBefore.expense_total_cents, 5000, '改动前本月支出合计应为 5000 分');
  assert.strictEqual(categoryAmount(summaryBefore, 'expense_food'), 3500, '改动前餐饮应为 3500 分');
  assert.strictEqual(categoryPercent(summaryBefore, 'expense_food'), 70, '改动前餐饮占比应为 70%');
  assert.strictEqual(categoryPercent(summaryBefore, 'expense_transport'), 30, '改动前交通占比应为 30%');

  // —— 改动：金额 3500 → 4500（原值 + 10 元），走 C7 ——
  const newAmount = detailBefore.record.amount_cents + DELTA_CENTS;
  const saved = await mods.refresh.saveChanges(target.id, { amount_cents: newAmount });
  assert.strictEqual(saved.updated, true, 'C7 保存修改必须返回 updated: true');
  assert.strictEqual(saved.error, undefined, '保存修改不应返回错误码');

  // —— 改动后：详情 / 列表显示值 ——
  const detailAfter = await mods.loader.loadRecord(target.id);
  assert.strictEqual(detailAfter.success, true, '改动后详情仍应可加载');
  assert.strictEqual(detailAfter.record.amount_cents, 4500, '详情金额应为 4500 分');
  assert.strictEqual(detailAfter.record.id, target.id, '记录编号不应改变');
  assert.strictEqual(detailAfter.record.date, '2024-03-05', '仅改金额时日期不应改变');
  assert.strictEqual(detailAfter.record.category_id, 'expense_food', '仅改金额时分类不应改变');

  const rowsAfter = await readListRows(mods, { month: '2024-03' });
  assert.strictEqual(rowsAfter.length, 2, '改动后本月列表仍应有 2 条');
  const rowAfter = findRow(rowsAfter, target.id);
  assert.ok(rowAfter, '改动后列表应仍包含目标记录');
  assert.strictEqual(rowAfter.amount, '45.00', '改动后列表显示金额应为 45.00');
  assert.strictEqual(rowAfter.amountText, '\u221245.00', '改动后列表金额文本应为 −45.00');
  assert.strictEqual(
    findRow(rowsAfter, other.id).amount,
    '15.00',
    '对照笔金额不应受影响'
  );

  // —— 改动后：本月支出合计与分类占比 ——
  const summaryAfter = await mods.refresh.querySummary('2024-03');
  assert.strictEqual(
    summaryAfter.expense_total_cents,
    summaryBefore.expense_total_cents + DELTA_CENTS,
    '本月支出合计应恰好增加 1000 分'
  );
  assert.strictEqual(summaryAfter.expense_total_cents, 6000, '改动后本月支出合计应为 6000 分');
  assert.strictEqual(
    categoryAmount(summaryAfter, 'expense_food'),
    4500,
    '餐饮分类金额应同步为 4500 分'
  );
  assert.strictEqual(
    categoryAmount(summaryAfter, 'expense_food'),
    categoryAmount(summaryBefore, 'expense_food') + DELTA_CENTS,
    '餐饮分类金额应恰好增加 1000 分'
  );
  assert.strictEqual(categoryAmount(summaryAfter, 'expense_transport'), 1500, '交通分类金额不应改变');
  assert.strictEqual(categoryPercent(summaryAfter, 'expense_food'), 75, '改动后餐饮占比应为 75%');
  assert.strictEqual(categoryPercent(summaryAfter, 'expense_transport'), 25, '改动后交通占比应为 25%');
  assert.notStrictEqual(
    categoryPercent(summaryAfter, 'expense_food'),
    categoryPercent(summaryBefore, 'expense_food'),
    '分类占比必须随金额变化而更新'
  );
  assert.strictEqual(
    summaryAfter.category_breakdown.reduce((sum, item) => sum + item.amount_cents, 0),
    summaryAfter.expense_total_cents,
    '分类金额之和应等于支出合计'
  );
});

test('路径二：日期改到另一月份后，原月份合计扣除该笔、新月份合计计入该笔', async () => {
  await resetStorage();
  const mods = reloadModules();

  // 2024-03 两笔支出（目标笔 2000 分 + 对照笔 1000 分），2024-04 一笔支出 500 分
  const target = await seed(mods.store, {
    date: '2024-03-15',
    type: 'expense',
    amount_cents: 2000,
    category_id: 'expense_food',
    note: '聚餐 咖啡'
  });
  const marchOther = await seed(mods.store, {
    date: '2024-03-20',
    type: 'expense',
    amount_cents: 1000,
    category_id: 'expense_transport',
    note: '打车'
  });
  const aprilOther = await seed(mods.store, {
    date: '2024-04-01',
    type: 'expense',
    amount_cents: 500,
    category_id: 'expense_shopping',
    note: '日用品'
  });

  // —— 改动前：两个月份的列表与汇总 ——
  const marchRowsBefore = await readListRows(mods, { month: '2024-03' });
  const aprilRowsBefore = await readListRows(mods, { month: '2024-04' });
  assert.strictEqual(marchRowsBefore.length, 2, '改动前 3 月列表应有 2 条');
  assert.strictEqual(aprilRowsBefore.length, 1, '改动前 4 月列表应有 1 条');
  assert.ok(findRow(marchRowsBefore, target.id), '改动前 3 月列表应包含目标记录');
  assert.strictEqual(findRow(aprilRowsBefore, target.id), undefined, '改动前 4 月列表不应包含目标记录');

  const marchBefore = await mods.refresh.querySummary('2024-03');
  const aprilBefore = await mods.refresh.querySummary('2024-04');
  assert.strictEqual(marchBefore.expense_total_cents, 3000, '改动前 3 月支出合计应为 3000 分');
  assert.strictEqual(aprilBefore.expense_total_cents, 500, '改动前 4 月支出合计应为 500 分');
  assert.strictEqual(categoryAmount(marchBefore, 'expense_food'), 2000, '改动前 3 月餐饮应为 2000 分');
  assert.strictEqual(categoryAmount(aprilBefore, 'expense_food'), 0, '改动前 4 月餐饮应为 0 分');

  // —— 改动：日期 2024-03-15 → 2024-04-02，走 C7 ——
  const moved = await mods.refresh.changeDate(target.id, '2024-04-02');
  assert.strictEqual(moved.updated, true, 'C7 改日期必须返回 updated: true');
  assert.strictEqual(moved.from_month, '2024-03', '迁移来源月份应为 2024-03');
  assert.strictEqual(moved.to_month, '2024-04', '迁移目标月份应为 2024-04');

  // —— 改动后：列表归属 ——
  const marchRowsAfter = await readListRows(mods, { month: '2024-03' });
  const aprilRowsAfter = await readListRows(mods, { month: '2024-04' });
  assert.strictEqual(marchRowsAfter.length, 1, '改动后 3 月列表应只剩 1 条');
  assert.strictEqual(findRow(marchRowsAfter, target.id), undefined, '改动后 3 月列表不应再包含该笔');
  assert.ok(findRow(marchRowsAfter, marchOther.id), '改动后 3 月列表应保留对照笔');
  assert.strictEqual(aprilRowsAfter.length, 2, '改动后 4 月列表应有 2 条');
  const movedRow = findRow(aprilRowsAfter, target.id);
  assert.ok(movedRow, '改动后 4 月列表应包含该笔');
  assert.strictEqual(movedRow.date, '2024-04-02', '列表应显示新日期');
  assert.strictEqual(movedRow.amount, '20.00', '改日期不应改变金额显示');
  assert.ok(findRow(aprilRowsAfter, aprilOther.id), '改动后 4 月列表应保留原有记录');

  // —— 改动后：原月份扣除、新月份计入 ——
  const marchAfter = await mods.refresh.querySummary('2024-03');
  const aprilAfter = await mods.refresh.querySummary('2024-04');
  assert.strictEqual(
    marchAfter.expense_total_cents,
    marchBefore.expense_total_cents - 2000,
    '原月份合计应恰好减去该笔金额'
  );
  assert.strictEqual(marchAfter.expense_total_cents, 1000, '改动后 3 月支出合计应为 1000 分');
  assert.strictEqual(
    aprilAfter.expense_total_cents,
    aprilBefore.expense_total_cents + 2000,
    '新月份合计应恰好加上该笔金额'
  );
  assert.strictEqual(aprilAfter.expense_total_cents, 2500, '改动后 4 月支出合计应为 2500 分');

  assert.strictEqual(categoryAmount(marchAfter, 'expense_food'), 0, '原月份餐饮分类应扣除该笔');
  assert.strictEqual(categoryAmount(aprilAfter, 'expense_food'), 2000, '新月份餐饮分类应计入该笔');
  assert.strictEqual(categoryAmount(marchAfter, 'expense_transport'), 1000, '原月份对照分类不应受影响');
  assert.strictEqual(categoryAmount(aprilAfter, 'expense_shopping'), 500, '新月份原有分类不应受影响');

  // 记录总数不变（迁移而非复制）
  const allRows = await readListRows(mods, {});
  assert.strictEqual(allRows.length, 3, '改日期不应新增或减少记录');
  assert.strictEqual(
    allRows.filter((row) => row.id === target.id).length,
    1,
    '该笔记录在全局列表中应恰好出现一次'
  );
});

test('路径三：删除该笔后，列表、关键词搜索结果与月度汇总中同时消失', async () => {
  await resetStorage();
  const mods = reloadModules();

  // 2024-05 三笔支出：目标笔（备注含“咖啡”）+ 两笔对照笔（其中一笔备注也含“咖啡”）
  const target = await seed(mods.store, {
    date: '2024-05-10',
    type: 'expense',
    amount_cents: 3000,
    category_id: 'expense_food',
    note: '咖啡 拿铁'
  });
  const coffeeOther = await seed(mods.store, {
    date: '2024-05-11',
    type: 'expense',
    amount_cents: 1200,
    category_id: 'expense_food',
    note: '咖啡 美式'
  });
  const plainOther = await seed(mods.store, {
    date: '2024-05-12',
    type: 'expense',
    amount_cents: 800,
    category_id: 'expense_transport',
    note: '公交'
  });

  // —— 删除前：列表 / 搜索 / 汇总都包含该笔 ——
  const rowsBefore = await readListRows(mods, { month: '2024-05' });
  assert.strictEqual(rowsBefore.length, 3, '删除前本月列表应有 3 条');
  assert.ok(findRow(rowsBefore, target.id), '删除前列表应包含该笔');

  const searchBefore = await readListRows(mods, { keyword: '咖啡' });
  assert.strictEqual(searchBefore.length, 2, '删除前关键词搜索应命中 2 条');
  assert.ok(findRow(searchBefore, target.id), '删除前搜索结果应包含该笔');

  const summaryBefore = await mods.refresh.querySummary('2024-05');
  assert.strictEqual(summaryBefore.expense_total_cents, 5000, '删除前本月支出合计应为 5000 分');
  assert.strictEqual(categoryAmount(summaryBefore, 'expense_food'), 4200, '删除前餐饮应为 4200 分');

  // —— 删除：走 C7 ——
  const removed = await mods.refresh.deleteRecord(target.id);
  assert.strictEqual(removed.updated, true, 'C7 删除必须返回 updated: true');
  assert.strictEqual(removed.count, 2, '删除后应剩余 2 条');

  // —— 删除后：列表 ——
  const rowsAfter = await readListRows(mods, { month: '2024-05' });
  assert.strictEqual(rowsAfter.length, 2, '删除后本月列表应剩 2 条');
  assert.strictEqual(findRow(rowsAfter, target.id), undefined, '删除后列表不应再包含该笔');
  assert.ok(findRow(rowsAfter, coffeeOther.id), '删除后列表应保留对照笔');
  assert.ok(findRow(rowsAfter, plainOther.id), '删除后列表应保留对照笔');

  // —— 删除后：关键词搜索结果 ——
  const searchAfter = await readListRows(mods, { keyword: '咖啡' });
  assert.strictEqual(searchAfter.length, 1, '删除后关键词搜索应只剩 1 条');
  assert.strictEqual(findRow(searchAfter, target.id), undefined, '删除后搜索结果不应再包含该笔');
  assert.ok(findRow(searchAfter, coffeeOther.id), '删除后搜索应保留另一条含关键词的记录');

  // —— 删除后：月度汇总 ——
  const summaryAfter = await mods.refresh.querySummary('2024-05');
  assert.strictEqual(
    summaryAfter.expense_total_cents,
    summaryBefore.expense_total_cents - 3000,
    '删除后本月支出合计应恰好减去该笔金额'
  );
  assert.strictEqual(summaryAfter.expense_total_cents, 2000, '删除后本月支出合计应为 2000 分');
  assert.strictEqual(categoryAmount(summaryAfter, 'expense_food'), 1200, '删除后餐饮分类应扣除该笔');
  assert.strictEqual(categoryAmount(summaryAfter, 'expense_transport'), 800, '删除后交通分类不应受影响');

  // —— 删除后：详情也不可再加载 ——
  const detailAfter = await mods.loader.loadRecord(target.id);
  assert.strictEqual(detailAfter.success, false, '删除后详情不应再加载成功');
  assert.strictEqual(detailAfter.error, 'record_not_found', '删除后详情应返回 record_not_found');

  // 全局列表同样不再包含该笔
  const allRows = await readListRows(mods, {});
  assert.strictEqual(allRows.length, 2, '删除后全局列表应剩 2 条');
  assert.strictEqual(findRow(allRows, target.id), undefined, '删除后全局列表不应再包含该笔');
});

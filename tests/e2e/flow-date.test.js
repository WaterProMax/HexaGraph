/**
 * 端到端联调：日期补记（W8-03 / F-03 / F-05 / F-06）
 *
 * 串联链路：
 *   记账面板（M3：src/panel/index.js 的 onDateChange + onSaveTap，底层 save.js / date.js）
 *   → 存储（M1：src/record-store.js，真实 C1 实现，走 src/storage/adapter.js 的进程内回退存储）
 *   → 月度汇总（M4：src/summary/index.js 的 monthlyOverview，C5）
 *   → 列表（M5：src/list/query.js 的 queryRecords，C6）
 *
 * 两条独立路径：
 *   用例一：先记一笔“今天”的支出，再把日期回选到“上月 15 日”保存
 *           → 该笔只出现在上月列表与上月支出合计，本月合计不含它。
 *   用例二：先记一笔“今天”的支出，再把日期回选到“本月更早某日”保存
 *           → 计入本月支出合计，列表按新日期显示，且只出现一次（不重复计入）。
 *
 * 说明：
 *   - 当前时间通过 createPanelPage({ now }) 注入，避免依赖真实系统日期；
 *   - 存储使用真实 C1 实现（record-store），每个用例前清空，保证互不干扰；
 *   - 断言全部基于真实业务模块的返回值，不在测试内重写业务逻辑。
 */

import test from 'node:test';
import assert from 'node:assert';

import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);

const panel = require('../../src/panel/index.js');
const recordStore = require('../../src/record-store.js');
const adapter = require('../../src/storage/adapter.js');
const summary = require('../../src/summary/index.js');
const listQuery = require('../../src/list/query.js');
const { toRowView } = require('../../src/list/rowView.js');
const { formatYuan } = require('../../src/money.js');

/** 固定“今天”：2025-03-20（本地日历，避免跨时区偏移） */
const NOW = new Date(2025, 2, 20, 10, 30, 0);

/** 今天 / 本月 / 上月 的期望值 */
const TODAY = '2025-03-20';
const THIS_MONTH = '2025-03';
const LAST_MONTH = '2025-02';
const LAST_MONTH_15 = '2025-02-15';

/** 本月更早的某一天（严格早于今天） */
const THIS_MONTH_EARLIER = '2025-03-05';

/** 支出分类（取自 C3 配置，支出类型下必然合法） */
const EXPENSE_CATEGORY_ID = 'expense_food';

/** 金额：35.00 元 = 3500 分 */
const AMOUNT_CENTS = 3500;

/**
 * 清空真实存储（C1 使用的 `records` 键），保证用例之间互不影响。
 */
async function resetStore() {
  await adapter.setItem(recordStore.RECORDS_KEY, []);
}

/**
 * 读取存储中的全部记录（真实 C1 查询，无条件即全部）。
 *
 * @returns {Promise<Array<object>>}
 */
async function readAllRecords() {
  const result = await recordStore.queryRecords({});
  assert.strictEqual(result.success, true, '存储查询应成功');
  return result.records;
}

/**
 * 在面板上输入金额、选分类、选日期并保存。
 *
 * @param {object} page 面板页面实例
 * @param {string} date 记账日期 YYYY-MM-DD
 * @returns {Promise<object>} 保存后的视图数据
 */
async function fillAndSave(page, date) {
  // 输入 35（元）→ 3500 分
  page.onKeyTap('3');
  page.onKeyTap('5');
  assert.strictEqual(page.data.amount_cents, AMOUNT_CENTS, '键盘应解析出 3500 分');

  // 选支出分类
  page.onCategoryTap(EXPENSE_CATEGORY_ID);
  assert.strictEqual(page.data.selectedCategoryId, EXPENSE_CATEGORY_ID, '应选中支出分类');

  // 回选日期
  page.onDateChange({ detail: { value: date } });
  assert.strictEqual(page.data.date, date, '面板日期应更新为所选日期');
  assert.strictEqual(page.data.month, date.slice(0, 7), '面板月份应随日期更新');

  // 保存
  const data = await page.onSaveTap();
  assert.strictEqual(data.feedback, panel.SAVE_SUCCESS_TIP, '保存成功应给出成功反馈');
  return data;
}

/**
 * 用真实存储中的记录计算某月概览（C5）。
 *
 * @param {string} month YYYY-MM
 * @returns {Promise<object>}
 */
async function overviewOf(month) {
  const records = await readAllRecords();
  return summary.monthlyOverview(month, records);
}

/**
 * 用真实存储中的记录查询某月列表（C6）。
 *
 * @param {string} month YYYY-MM
 * @returns {Promise<Array<object>>}
 */
async function listOf(month) {
  const result = await listQuery.queryRecords({ month });
  return Array.isArray(result) ? result : await result;
}

test('用例一：日期改到上月 15 日保存后，只计入上月列表与上月支出合计', async () => {
  await resetStore();

  const page = panel.createPanelPage({ now: NOW });
  page.onLoad();

  // 面板默认日期为今天
  assert.strictEqual(page.data.date, TODAY, '面板默认日期应为今天');
  assert.strictEqual(page.data.month, THIS_MONTH, '面板默认月份应为本月');

  // 先按“今天”记一笔支出，再回选到上月 15 日保存
  await fillAndSave(page, LAST_MONTH_15);

  // 存储中只有一笔，且日期为上月 15 日
  const all = await readAllRecords();
  assert.strictEqual(all.length, 1, '应只写入一笔记录');
  assert.strictEqual(all[0].date, LAST_MONTH_15, '记录日期应为上月 15 日');
  assert.strictEqual(all[0].type, 'expense', '记录应为支出');
  assert.strictEqual(all[0].amount_cents, AMOUNT_CENTS, '记录金额应为 3500 分');

  // 上月支出合计等于该笔金额
  const lastMonth = await overviewOf(LAST_MONTH);
  assert.strictEqual(lastMonth.month, LAST_MONTH, '概览应回显上月月份键');
  assert.strictEqual(
    lastMonth.expense_total_cents,
    AMOUNT_CENTS,
    '上月支出合计应等于该笔金额'
  );

  // 本月支出合计不含它
  const thisMonth = await overviewOf(THIS_MONTH);
  assert.strictEqual(thisMonth.month, THIS_MONTH, '概览应回显本月月份键');
  assert.strictEqual(thisMonth.expense_total_cents, 0, '本月支出合计不应包含该笔');
  assert.strictEqual(thisMonth.income_total_cents, 0, '本月收入合计应为 0');
  assert.strictEqual(thisMonth.balance_cents, 0, '本月结余应为 0');
  assert.deepStrictEqual(thisMonth.category_breakdown, [], '本月分类明细应为空');

  // 上月列表包含该笔，本月列表为空
  const lastMonthList = await listOf(LAST_MONTH);
  assert.strictEqual(lastMonthList.length, 1, '上月列表应包含该笔');
  assert.strictEqual(lastMonthList[0].date, LAST_MONTH_15, '上月列表日期应为上月 15 日');

  const thisMonthList = await listOf(THIS_MONTH);
  assert.strictEqual(thisMonthList.length, 0, '本月列表不应包含该笔');

  // 列表行视图按新日期展示
  const row = toRowView(lastMonthList[0], '餐饮');
  assert.strictEqual(row.date, LAST_MONTH_15, '列表行日期应为上月 15 日');
  assert.strictEqual(row.amountText, '\u2212' + formatYuan(AMOUNT_CENTS), '列表行金额应为 −35.00');
});

test('用例二：日期改到本月更早某日后，计入本月合计且只出现一次、日期为新日期', async () => {
  await resetStore();

  const page = panel.createPanelPage({ now: NOW });
  page.onLoad();

  // 先按“今天”记一笔支出，再回选到本月更早某日保存
  await fillAndSave(page, THIS_MONTH_EARLIER);

  // 存储中只有一笔，日期为新日期（不是今天，也没有重复写入）
  const all = await readAllRecords();
  assert.strictEqual(all.length, 1, '应只写入一笔记录，不重复计入');
  assert.strictEqual(all[0].date, THIS_MONTH_EARLIER, '记录日期应为本月更早日期');
  assert.strictEqual(all[0].amount_cents, AMOUNT_CENTS, '记录金额应为 3500 分');

  // 本月支出合计包含该笔，且只计一次
  const thisMonth = await overviewOf(THIS_MONTH);
  assert.strictEqual(thisMonth.month, THIS_MONTH, '概览应回显本月月份键');
  assert.strictEqual(
    thisMonth.expense_total_cents,
    AMOUNT_CENTS,
    '本月支出合计应包含该笔且只计一次'
  );
  assert.strictEqual(thisMonth.income_total_cents, 0, '本月收入合计应为 0');
  assert.strictEqual(thisMonth.balance_cents, -AMOUNT_CENTS, '本月结余应为负的该笔金额');

  // 分类明细同样只计一次
  assert.strictEqual(thisMonth.category_breakdown.length, 1, '分类明细应只有一项');
  assert.strictEqual(
    thisMonth.category_breakdown[0].category_id,
    EXPENSE_CATEGORY_ID,
    '分类明细应为所选分类'
  );
  assert.strictEqual(
    thisMonth.category_breakdown[0].amount_cents,
    AMOUNT_CENTS,
    '分类明细金额应等于该笔金额'
  );

  // 本月列表按新日期显示，且只出现一次
  const thisMonthList = await listOf(THIS_MONTH);
  assert.strictEqual(thisMonthList.length, 1, '本月列表应只出现一次该笔');
  assert.strictEqual(thisMonthList[0].date, THIS_MONTH_EARLIER, '列表日期应为新日期');

  const row = toRowView(thisMonthList[0], '餐饮');
  assert.strictEqual(row.date, THIS_MONTH_EARLIER, '列表行日期应为新日期');
  assert.strictEqual(row.amountText, '\u2212' + formatYuan(AMOUNT_CENTS), '列表行金额应为 −35.00');

  // 上月不受影响
  const lastMonth = await overviewOf(LAST_MONTH);
  assert.strictEqual(lastMonth.expense_total_cents, 0, '上月支出合计不应包含该笔');
  const lastMonthList = await listOf(LAST_MONTH);
  assert.strictEqual(lastMonthList.length, 0, '上月列表不应包含该笔');
});

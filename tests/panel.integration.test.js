'use strict';

/**
 * 记账面板端到端集成测试（W3-09 / F-01 / F-03 / F-04 / F-08 / C4）
 *
 * 与 tests/panel.mount.test.js 的区别：
 *   - mount 测试注入“假存储”，只验证页面调用了 addRecord；
 *   - 本测试走真实链路：页面实例（src/panel/index.js）→ save.js → 真实存储
 *     （src/record-store.js + src/storage/adapter.js 的进程内实现），
 *     保存后从存储里读回记录，断言落库内容正确。
 *
 * 覆盖四条路径：
 *   1. 进入面板 → 输入金额 → 选分类 → 保存：存储中出现一条正确记录（F-01 / C4）；
 *   2. 切换为收入后保存：记录 type=income、分类为收入分类，且与支出记录相互独立（F-04）；
 *   3. 改日期为上月 15 日保存：记录只进上月集合，不落入本月集合（F-03）；
 *   4. 填 50 字备注保存：备注完整保存（F-08）。
 *
 * 测试不依赖小程序运行时：adapter 在无全局 wx 时回退到进程内 Map。
 */

const test = require('node:test');
const assert = require('node:assert');

const { createPanelPage } = require('../src/panel/index.js');
const recordStore = require('../src/record-store.js');
const adapter = require('../src/storage/adapter.js');
const { NOTE_MAX_LENGTH } = require('../src/panel/note.js');

/** 固定“当前时间”，保证“今天 / 本月 / 上月”可预期：2024-03-15 本地时间 */
const NOW = new Date(2024, 2, 15, 10, 30, 0);
const TODAY = '2024-03-15';
const THIS_MONTH = '2024-03';
const LAST_MONTH = '2024-02';
const LAST_MONTH_15 = '2024-02-15';

/**
 * 清空真实存储中的记录集合，保证用例之间互不影响。
 *
 * @returns {Promise<void>}
 */
async function resetStorage() {
  await adapter.removeItem(recordStore.RECORDS_KEY);
}

/**
 * 从真实存储读取全部记录。
 *
 * @returns {Promise<Array<object>>}
 */
async function readStoredRecords() {
  const stored = await adapter.getItem(recordStore.RECORDS_KEY);
  return Array.isArray(stored) ? stored : [];
}

/**
 * 构造页面实例：注入固定时间，不注入 store，让保存走真实存储链路。
 *
 * @returns {object}
 */
function createPage() {
  return createPanelPage({ now: NOW });
}

/**
 * 依次按下金额键盘按键（模拟点击键盘）。
 *
 * @param {object} page 页面实例
 * @param {string} keys 按键序列
 */
function pressKeys(page, keys) {
  for (const key of keys) {
    page.onKeyTap({ currentTarget: { dataset: { key } } });
  }
}

/**
 * 模拟点选分类。
 *
 * @param {object} page 页面实例
 * @param {string} categoryId 分类 id
 */
function tapCategory(page, categoryId) {
  page.onCategoryTap({ currentTarget: { dataset: { id: categoryId } } });
}

/**
 * 模拟切换收支类型。
 *
 * @param {object} page 页面实例
 * @param {'expense'|'income'} type 收支类型
 */
function tapType(page, type) {
  page.onTypeTap({ currentTarget: { dataset: { type } } });
}

/**
 * 模拟日期选择。
 *
 * @param {object} page 页面实例
 * @param {string} date YYYY-MM-DD
 */
function pickDate(page, date) {
  page.onDateChange({ detail: { value: date } });
}

/**
 * 模拟备注输入。
 *
 * @param {object} page 页面实例
 * @param {string} note 备注
 */
function inputNote(page, note) {
  page.onNoteInput({ detail: { value: note } });
}

test('路径一：进入面板→输入金额→选分类→保存，存储中出现正确记录', async () => {
  await resetStorage();

  const page = createPage();
  const loaded = page.onLoad();
  assert.strictEqual(loaded.keypadFocused, true, '进入面板后金额键盘应聚焦（F-01）');
  assert.strictEqual(loaded.date, TODAY, '默认日期应为今天');
  assert.strictEqual(loaded.type, 'expense', '默认收支类型应为支出');

  pressKeys(page, '35.5');
  assert.strictEqual(page.data.amount_cents, 3550, '35.5 元应为 3550 分（N-03）');

  tapCategory(page, 'expense_food');
  assert.strictEqual(page.data.selectedCategoryId, 'expense_food');

  const saved = await page.onSaveTap();
  assert.strictEqual(saved.feedback, '已保存', '保存成功应给出成功反馈');
  assert.strictEqual(saved.amountText, '', '保存成功后金额应重置');
  assert.strictEqual(saved.keypadFocused, true, '保存成功后键盘应重新聚焦');

  const records = await readStoredRecords();
  assert.strictEqual(records.length, 1, '存储中应出现一条记录');

  const record = records[0];
  assert.strictEqual(typeof record.id, 'string');
  assert.ok(record.id.length > 0, '记录应有非空 id');
  assert.strictEqual(record.amount_cents, 3550, '金额应以整数分落库');
  assert.strictEqual(record.category_id, 'expense_food');
  assert.strictEqual(record.type, 'expense');
  assert.strictEqual(record.date, TODAY);
  assert.strictEqual(record.note, '', '未填备注时应为空字符串');

  // 通过 C1 查询接口复核：本月支出集合里能查到这笔
  const queried = await recordStore.queryRecords({ month: THIS_MONTH, type: 'expense' });
  assert.strictEqual(queried.success, true);
  assert.strictEqual(queried.records.length, 1);
  assert.strictEqual(queried.records[0].id, record.id);
});

test('路径二：切换为收入后保存，收入记录独立于支出记录', async () => {
  await resetStorage();

  const page = createPage();
  page.onLoad();

  // 先记一笔支出
  pressKeys(page, '20');
  tapCategory(page, 'expense_transport');
  await page.onSaveTap();

  // 再切换为收入记一笔
  tapType(page, 'income');
  assert.strictEqual(page.data.type, 'income');
  assert.strictEqual(page.data.selectedCategoryId, null, '切换收支后应清空已选分类');
  assert.ok(
    page.data.categories.every((item) => item.type === 'income'),
    '切换为收入后分类列表应为收入分类'
  );

  pressKeys(page, '8000');
  tapCategory(page, 'income_salary');
  const saved = await page.onSaveTap();
  assert.strictEqual(saved.feedback, '已保存');

  const records = await readStoredRecords();
  assert.strictEqual(records.length, 2, '存储中应有两笔记录');

  const expenseRecords = records.filter((item) => item.type === 'expense');
  const incomeRecords = records.filter((item) => item.type === 'income');
  assert.strictEqual(expenseRecords.length, 1, '支出记录应独立存在');
  assert.strictEqual(incomeRecords.length, 1, '收入记录应独立存在');

  assert.strictEqual(expenseRecords[0].amount_cents, 2000);
  assert.strictEqual(expenseRecords[0].category_id, 'expense_transport');

  assert.strictEqual(incomeRecords[0].amount_cents, 800000, '8000 元应为 800000 分');
  assert.strictEqual(incomeRecords[0].category_id, 'income_salary');
  assert.strictEqual(incomeRecords[0].date, TODAY);

  // 收入分类不会串到支出记录里，反之亦然
  assert.ok(
    incomeRecords[0].category_id.startsWith('income_'),
    '收入记录的分类应属于收入分类'
  );
  assert.ok(
    expenseRecords[0].category_id.startsWith('expense_'),
    '支出记录的分类应属于支出分类'
  );

  // 通过 C1 查询接口复核：按 type 过滤互不混入
  const incomeQuery = await recordStore.queryRecords({ type: 'income' });
  assert.strictEqual(incomeQuery.success, true);
  assert.strictEqual(incomeQuery.records.length, 1);
  assert.strictEqual(incomeQuery.records[0].category_id, 'income_salary');

  const expenseQuery = await recordStore.queryRecords({ type: 'expense' });
  assert.strictEqual(expenseQuery.success, true);
  assert.strictEqual(expenseQuery.records.length, 1);
  assert.strictEqual(expenseQuery.records[0].category_id, 'expense_transport');
});

test('路径三：改日期为上月 15 日保存，记录只进上月集合', async () => {
  await resetStorage();

  const page = createPage();
  page.onLoad();

  // 先记一笔今天的（本月）
  pressKeys(page, '12');
  tapCategory(page, 'expense_food');
  await page.onSaveTap();

  // 改日期为上月 15 日再记一笔
  pickDate(page, LAST_MONTH_15);
  assert.strictEqual(page.data.date, LAST_MONTH_15, '日期应改为上月 15 日');
  assert.strictEqual(page.data.month, LAST_MONTH, '月份应随日期切换为上月');

  pressKeys(page, '66');
  tapCategory(page, 'expense_shopping');
  const saved = await page.onSaveTap();
  assert.strictEqual(saved.feedback, '已保存');

  const records = await readStoredRecords();
  assert.strictEqual(records.length, 2, '存储中应有两笔记录');

  const lastMonthRecord = records.find((item) => item.date === LAST_MONTH_15);
  assert.ok(lastMonthRecord, '应存在上月 15 日的记录');
  assert.strictEqual(lastMonthRecord.amount_cents, 6600);
  assert.strictEqual(lastMonthRecord.category_id, 'expense_shopping');

  // 上月集合只包含上月那笔，本月集合只包含今天那笔
  const lastMonthQuery = await recordStore.queryRecords({ month: LAST_MONTH });
  assert.strictEqual(lastMonthQuery.success, true);
  assert.strictEqual(lastMonthQuery.records.length, 1, '上月集合应只有一笔');
  assert.strictEqual(lastMonthQuery.records[0].date, LAST_MONTH_15);
  assert.strictEqual(lastMonthQuery.records[0].amount_cents, 6600);

  const thisMonthQuery = await recordStore.queryRecords({ month: THIS_MONTH });
  assert.strictEqual(thisMonthQuery.success, true);
  assert.strictEqual(thisMonthQuery.records.length, 1, '本月集合应只有一笔');
  assert.strictEqual(thisMonthQuery.records[0].date, TODAY);
  assert.strictEqual(thisMonthQuery.records[0].amount_cents, 1200);

  // 上月记录不落入本月集合
  assert.ok(
    thisMonthQuery.records.every((item) => item.date.slice(0, 7) === THIS_MONTH),
    '本月集合中不应出现上月记录'
  );
  assert.ok(
    thisMonthQuery.records.every((item) => item.date !== LAST_MONTH_15),
    '上月 15 日记录不应落入本月集合'
  );
});

test('路径四：填 50 字备注保存，备注完整保存', async () => {
  await resetStorage();

  const page = createPage();
  page.onLoad();

  // 恰好 50 个字符（含中文与 emoji，按码点计数）
  const note50 = '一二三四五六七八九十'.repeat(4) + '😀😀😀😀😀😀😀😀😀😀';
  assert.strictEqual(Array.from(note50).length, NOTE_MAX_LENGTH, '测试备注应恰好 50 字');

  inputNote(page, note50);
  assert.strictEqual(page.data.note, note50, '50 字备注应被完整接受，不被截断');

  pressKeys(page, '9.9');
  tapCategory(page, 'expense_entertainment');
  const saved = await page.onSaveTap();
  assert.strictEqual(saved.feedback, '已保存');

  const records = await readStoredRecords();
  assert.strictEqual(records.length, 1, '存储中应出现一条记录');

  const record = records[0];
  assert.strictEqual(record.note, note50, '50 字备注应完整保存');
  assert.strictEqual(Array.from(record.note).length, NOTE_MAX_LENGTH);
  assert.strictEqual(record.amount_cents, 990);
  assert.strictEqual(record.category_id, 'expense_entertainment');

  // 通过 C1 关键字查询复核备注确实落库
  const keywordQuery = await recordStore.queryRecords({ keyword: '一二三四五' });
  assert.strictEqual(keywordQuery.success, true);
  assert.strictEqual(keywordQuery.records.length, 1);
  assert.strictEqual(keywordQuery.records[0].note, note50);
});
/**
 * 联调主链路端到端测试（W8-02 / F-01）
 *
 * 串联真实业务模块，走通 F-01 主链路：
 *   记账面板（M3：src/panel/index.js）
 *     → 保存组装（src/panel/save.js）
 *     → 存储（M1：src/record-store.js + src/storage/adapter.js）
 *     → 列表（M5：src/list/query.js + src/list/rowView.js）
 *
 * 场景：在空存储上打开记账面板，输入金额 35、点选“餐饮”、点保存，
 * 断言：
 *   1. 存储中新增一笔 3500 分的支出，日期为今天，分类为餐饮；
 *   2. 列表首条展示该笔（金额文本 −35.00、分类名“餐饮”、日期为今天）；
 *   3. 除金额输入外的点击动作恰好 2 次（选分类、保存）。
 *
 * 说明：
 *   - 全程使用真实模块，不 mock 业务逻辑；存储走 src/storage/adapter.js 的
 *     进程内回退实现（Node 环境无 wx），因此不发起任何网络请求，离线可跑。
 *   - 点击计数由测试自身在驱动页面时统计：只有 onCategoryTap / onSaveTap
 *     计入“点击”，onKeyTap（金额输入）不计入。
 *   - 页面实例通过 createPanelPage() 构造，事件处理函数以页面实例为 this 调用
 *     （与小程序运行时一致），不额外包装页面对象。
 */

const test = require('node:test');
const assert = require('node:assert');

const { createPanelPage } = require('../../src/panel/index.js');
const { today } = require('../../src/panel/date.js');
const recordStore = require('../../src/record-store.js');
const adapter = require('../../src/storage/adapter.js');
const { queryRecords } = require('../../src/list/query.js');
const { toRowView } = require('../../src/list/rowView.js');
const { findCategory } = require('../../miniprogram/services/categoryIndex.js');

/** 餐饮分类编号（C3 / D2 配置中的支出分类） */
const FOOD_CATEGORY_ID = 'expense_food';

/** 餐饮分类名称 */
const FOOD_CATEGORY_NAME = '餐饮';

/** 支出金额文本前缀：减号 U+2212 */
const EXPENSE_SIGN = '\u2212';

/**
 * 清空存储，保证用例从“空存储”开始。
 *
 * @returns {Promise<void>}
 */
async function resetStore() {
  await adapter.removeItem(recordStore.RECORDS_KEY);
}

/**
 * 构造页面实例并挂上点击计数器。
 *
 * 计数器只统计“分类点选”与“保存”两类点击；金额键盘按键（onKeyTap）不计入。
 * 事件处理函数仍以页面实例为 this 调用，保持与小程序运行时一致。
 *
 * @returns {{page: object, clicks: Array<string>}}
 */
function createPageWithClickCounter() {
  const page = createPanelPage();
  const clicks = [];

  const originalCategoryTap = page.onCategoryTap;
  const originalSaveTap = page.onSaveTap;

  page.onCategoryTap = function onCategoryTap(event) {
    clicks.push('category');
    return originalCategoryTap.call(this, event);
  };

  page.onSaveTap = function onSaveTap() {
    clicks.push('save');
    return originalSaveTap.call(this);
  };

  return { page, clicks };
}

/**
 * 依次按下金额键盘按键（模拟输入金额，不计入点击）。
 *
 * @param {object} page 页面实例
 * @param {string} keys 按键序列
 */
function typeAmount(page, keys) {
  for (const key of keys) {
    page.onKeyTap({ currentTarget: { dataset: { key } } });
  }
}

/**
 * 读取存储中的全部记录（直接走 M1 的查询接口，不经过列表层）。
 *
 * @returns {Promise<Array<object>>}
 */
async function readStoredRecords() {
  const result = await recordStore.queryRecords({});
  assert.strictEqual(result.success, true, '存储查询应成功');
  return result.records;
}

test('F-01 主链路：空存储上输入 35 元选餐饮保存后，存储新增该笔且列表首条展示', async () => {
  await resetStore();

  // 前置：存储为空
  assert.deepStrictEqual(await readStoredRecords(), [], '用例开始前存储应为空');

  // 1) 打开记账面板（真实页面实例，使用真实存储）
  const { page, clicks } = createPageWithClickCounter();
  const loaded = page.onLoad();

  assert.strictEqual(loaded.keypadFocused, true, '打开面板即聚焦金额键盘（N-01）');
  assert.strictEqual(loaded.type, 'expense', '默认收支类型为支出');
  assert.strictEqual(loaded.date, today(), '默认日期为今天');

  // 2) 输入金额 35（键盘输入，不计入点击）
  typeAmount(page, '35');
  assert.strictEqual(page.data.amountText, '35');
  assert.strictEqual(page.data.amount_cents, 3500, '35 元应解析为 3500 分');

  // 3) 点选“餐饮”（点击 1）
  page.onCategoryTap({ currentTarget: { dataset: { id: FOOD_CATEGORY_ID } } });
  assert.strictEqual(page.data.selectedCategoryId, FOOD_CATEGORY_ID, '应选中餐饮分类');

  // 4) 点保存（点击 2）
  const saved = await page.onSaveTap();
  assert.strictEqual(saved.saving, false);
  assert.ok(typeof saved.feedback === 'string' && saved.feedback.length > 0, '保存成功应有反馈');

  // 交互动作统计：除金额输入外恰好 2 次点击
  assert.deepStrictEqual(clicks, ['category', 'save'], '除金额输入外应只有选分类与保存两次点击');
  assert.strictEqual(clicks.length, 2, '除金额输入外的点击动作计数应为 2');

  // 5) 存储断言：新增一笔 3500 分的支出，日期为今天，分类为餐饮
  const stored = await readStoredRecords();
  assert.strictEqual(stored.length, 1, '存储中应新增且仅新增一笔记录');

  const record = stored[0];
  assert.strictEqual(record.amount_cents, 3500, '记录金额应为 3500 分');
  assert.strictEqual(record.type, 'expense', '记录类型应为支出');
  assert.strictEqual(record.category_id, FOOD_CATEGORY_ID, '记录分类应为餐饮');
  assert.strictEqual(record.date, today(), '记录日期应为今天');
  assert.strictEqual(typeof record.id, 'string');
  assert.ok(record.id.length > 0, '记录应有唯一编号');

  // 分类编号确实对应“餐饮”（C3 配置）
  const category = findCategory(FOOD_CATEGORY_ID);
  assert.ok(category, '餐饮分类应存在于分类配置中');
  assert.strictEqual(category.name, FOOD_CATEGORY_NAME);

  // 6) 列表断言：列表首条展示该笔
  const list = await queryRecords({});
  assert.ok(Array.isArray(list), '列表查询应返回数组');
  assert.strictEqual(list.length, 1, '列表应返回该笔记录');
  assert.strictEqual(list[0].id, record.id, '列表首条应为刚保存的记录');

  const row = toRowView(list[0], category.name);
  assert.strictEqual(row.id, record.id);
  assert.strictEqual(row.amount, '35.00', '列表金额应展示为 35.00');
  assert.strictEqual(row.amountText, EXPENSE_SIGN + '35.00', '支出金额文本应带减号：−35.00');
  assert.strictEqual(row.type, 'expense');
  assert.strictEqual(row.categoryName, FOOD_CATEGORY_NAME, '列表首条分类应展示为餐饮');
  assert.strictEqual(row.date, today(), '列表首条日期应为今天');
});

test('F-01 主链路：已有历史记录时，列表仍包含并展示刚保存的 35 元餐饮支出', async () => {
  await resetStore();

  // 预置一笔更早的历史记录（同一天，id 字典序更小）
  const earlier = await recordStore.addRecord({
    id: 'rec_earlier',
    date: today(),
    type: 'expense',
    amount_cents: 1200,
    category_id: 'expense_transport',
    note: ''
  });
  assert.strictEqual(earlier.success, true, '预置历史记录应成功');

  const { page, clicks } = createPageWithClickCounter();
  page.onLoad();

  typeAmount(page, '35');
  page.onCategoryTap({ currentTarget: { dataset: { id: FOOD_CATEGORY_ID } } });
  await page.onSaveTap();

  assert.strictEqual(clicks.length, 2, '除金额输入外的点击动作计数应为 2');

  const stored = await readStoredRecords();
  assert.strictEqual(stored.length, 2, '存储中应共有两笔记录');

  const saved = stored.find((item) => item.amount_cents === 3500);
  assert.ok(saved, '存储中应存在 3500 分的新记录');
  assert.strictEqual(saved.type, 'expense');
  assert.strictEqual(saved.category_id, FOOD_CATEGORY_ID);
  assert.strictEqual(saved.date, today());

  // 列表包含该笔，且该笔的展示行正确（金额 −35.00、分类餐饮、日期今天）
  const list = await queryRecords({});
  assert.strictEqual(list.length, 2, '列表应包含两笔记录');
  const savedRow = list.find((item) => item.id === saved.id);
  assert.ok(savedRow, '列表应包含刚保存的 35 元餐饮支出');

  const row = toRowView(savedRow, FOOD_CATEGORY_NAME);
  assert.strictEqual(row.amount, '35.00');
  assert.strictEqual(row.amountText, EXPENSE_SIGN + '35.00');
  assert.strictEqual(row.type, 'expense');
  assert.strictEqual(row.categoryName, FOOD_CATEGORY_NAME);
  assert.strictEqual(row.date, today());

  // 按分类筛选餐饮时，列表首条即该笔
  const foodList = await queryRecords({ category_id: FOOD_CATEGORY_ID });
  assert.strictEqual(foodList.length, 1, '按餐饮筛选应只命中该笔');
  assert.strictEqual(foodList[0].id, saved.id, '按餐饮筛选时首条应为刚保存的记录');
});

test('F-01 主链路：保存后再次打开面板可继续录入，且不产生额外点击', async () => {
  await resetStore();

  const { page, clicks } = createPageWithClickCounter();
  page.onLoad();

  typeAmount(page, '35');
  page.onCategoryTap({ currentTarget: { dataset: { id: FOOD_CATEGORY_ID } } });
  const saved = await page.onSaveTap();

  // 保存成功后面板重置：金额清空、分类清空、键盘重新聚焦
  assert.strictEqual(saved.amountText, '', '保存成功后金额应重置');
  assert.strictEqual(saved.amount_cents, null);
  assert.strictEqual(saved.selectedCategoryId, null, '保存成功后已选分类应重置');
  assert.strictEqual(saved.keypadFocused, true, '保存成功后金额键盘应重新聚焦');

  // 重新进入面板（onShow）不产生点击
  page.onShow();
  assert.strictEqual(clicks.length, 2, '重新进入面板不应增加点击动作');

  const stored = await readStoredRecords();
  assert.strictEqual(stored.length, 1, '重新进入面板不应重复写入');
  assert.strictEqual(stored[0].amount_cents, 3500);
  assert.strictEqual(stored[0].category_id, FOOD_CATEGORY_ID);
  assert.strictEqual(stored[0].date, today());
});

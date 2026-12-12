'use strict';

/**
 * 页面挂载测试（W3-08 / F-01 / N-01）
 *
 * 用 node --test 导入真实业务模块 src/panel/index.js 的 createPanelPage，
 * 驱动页面实例，断言：
 *   1. onLoad 后 keypadFocused=true、date 为今天、type=expense（N-01 冷启动即可输入）；
 *   2. onKeyTap 拼装金额并得到整数分（N-03）；
 *   3. onCategoryTap 选中分类；
 *   4. onTypeTap 切换收支并清空已选分类；
 *   5. onSaveTap 调用注入 store 的 addRecord 写入一条记录、返回 feedback，
 *      并重置金额、重新聚焦金额键盘；
 *   6. 未选分类时 onSaveTap 不写入并给出错误反馈。
 *
 * 测试不依赖小程序运行时：页面逻辑内部对 wx 的调用在 Node 下自动降级为空操作。
 */

const test = require('node:test');
const assert = require('node:assert');

const { createPanelPage } = require('../src/panel/index.js');
const { today } = require('../src/panel/date.js');

/** 固定“当前时间”，保证“今天”可预期 */
const NOW = new Date(2024, 2, 15, 10, 30, 0); // 2024-03-15 本地时间
const TODAY = '2024-03-15';

/**
 * 构造一个记录写入的假存储接口，记录所有 addRecord 调用。
 *
 * @returns {{store: object, calls: Array<object>}}
 */
function createFakeStore() {
  const calls = [];
  const store = {
    async addRecord(record) {
      calls.push(record);
      const created = Object.assign({ id: 'rec_' + calls.length }, record);
      return { success: true, records: [created] };
    }
  };
  return { store, calls };
}

/**
 * 构造页面实例（注入固定时间与假存储）。
 *
 * @param {object} [store]
 * @returns {object}
 */
function createPage(store) {
  return createPanelPage({ now: NOW, store });
}

/**
 * 依次按下金额键盘按键。
 *
 * @param {object} page 页面实例
 * @param {string} keys 按键序列
 */
function pressKeys(page, keys) {
  for (const key of keys) {
    page.onKeyTap({ currentTarget: { dataset: { key } } });
  }
}

test('onLoad 后金额键盘聚焦、日期为今天、收支类型为支出', () => {
  const page = createPage(createFakeStore().store);

  const data = page.onLoad();

  assert.strictEqual(data.keypadFocused, true, 'onLoad 后金额键盘应处于聚焦态（N-01）');
  assert.strictEqual(data.date, TODAY, '默认日期应为今天');
  assert.strictEqual(data.month, '2024-03');
  assert.strictEqual(data.type, 'expense', '默认收支类型应为支出');
  assert.strictEqual(data.amountText, '');
  assert.strictEqual(data.amount_cents, null);
  assert.strictEqual(data.selectedCategoryId, null);
  assert.ok(Array.isArray(data.categories) && data.categories.length > 0, '应加载支出分类列表');

  // 与真实日期模块保持一致（未注入 now 时取真实今天）
  const realPage = createPanelPage({ store: createFakeStore().store });
  assert.strictEqual(realPage.onLoad().date, today(), '未注入时间时默认日期应为真实今天');
});

test('onKeyTap 拼装金额并得到整数分', () => {
  const page = createPage(createFakeStore().store);
  page.onLoad();

  pressKeys(page, '35');
  assert.strictEqual(page.data.amountText, '35');
  assert.strictEqual(page.data.amount_cents, 3500, '35 元应为 3500 分');

  pressKeys(page, '.5');
  assert.strictEqual(page.data.amountText, '35.5');
  assert.strictEqual(page.data.amount_cents, 3550, '35.5 元应为 3550 分');

  page.onKeyTap({ currentTarget: { dataset: { key: 'backspace' } } });
  assert.strictEqual(page.data.amountText, '35.');
  assert.strictEqual(page.data.amount_cents, 3500);

  page.onKeyTap({ currentTarget: { dataset: { key: 'clear' } } });
  assert.strictEqual(page.data.amountText, '');
  assert.strictEqual(page.data.amount_cents, null);

  // 按键后键盘保持聚焦，可继续输入
  assert.strictEqual(page.data.keypadFocused, true);
});

test('onCategoryTap 选中分类', () => {
  const page = createPage(createFakeStore().store);
  page.onLoad();

  page.onCategoryTap({ currentTarget: { dataset: { id: 'expense_food' } } });
  assert.strictEqual(page.data.selectedCategoryId, 'expense_food');

  page.onCategoryTap({ currentTarget: { dataset: { id: 'expense_transport' } } });
  assert.strictEqual(page.data.selectedCategoryId, 'expense_transport');

  // 不属于当前收支类型的分类不被选中
  page.onCategoryTap({ currentTarget: { dataset: { id: 'income_salary' } } });
  assert.strictEqual(page.data.selectedCategoryId, 'expense_transport');
});

test('onTypeTap 切换收支并清空已选分类', () => {
  const page = createPage(createFakeStore().store);
  page.onLoad();

  page.onCategoryTap({ currentTarget: { dataset: { id: 'expense_food' } } });
  assert.strictEqual(page.data.selectedCategoryId, 'expense_food');

  page.onTypeTap({ currentTarget: { dataset: { type: 'income' } } });
  assert.strictEqual(page.data.type, 'income');
  assert.strictEqual(page.data.selectedCategoryId, null, '切换收支后应清空已选分类');
  assert.ok(
    page.data.categories.every((item) => item.type === 'income'),
    '切换为收入后分类列表应为收入分类'
  );

  page.onCategoryTap({ currentTarget: { dataset: { id: 'income_salary' } } });
  assert.strictEqual(page.data.selectedCategoryId, 'income_salary');

  page.onTypeTap({ currentTarget: { dataset: { type: 'expense' } } });
  assert.strictEqual(page.data.type, 'expense');
  assert.strictEqual(page.data.selectedCategoryId, null, '切回支出后应清空已选分类');
  assert.ok(
    page.data.categories.every((item) => item.type === 'expense'),
    '切回支出后分类列表应为支出分类'
  );
});

test('onSaveTap 调用注入 store 的 addRecord 写入一条记录、返回 feedback 并重置金额与聚焦', async () => {
  const { store, calls } = createFakeStore();
  const page = createPage(store);
  page.onLoad();

  pressKeys(page, '35');
  page.onCategoryTap({ currentTarget: { dataset: { id: 'expense_food' } } });

  const data = await page.onSaveTap();

  assert.strictEqual(calls.length, 1, '应调用一次 addRecord');
  const written = calls[0];
  assert.strictEqual(written.amount_cents, 3500);
  assert.strictEqual(written.category_id, 'expense_food');
  assert.strictEqual(written.type, 'expense');
  assert.strictEqual(written.date, TODAY);
  assert.strictEqual(written.note, '');

  assert.ok(typeof data.feedback === 'string' && data.feedback.length > 0, '保存成功应给出反馈');
  assert.strictEqual(data.amountText, '', '保存成功后应重置金额');
  assert.strictEqual(data.amount_cents, null);
  assert.strictEqual(data.selectedCategoryId, null, '保存成功后应重置已选分类');
  assert.strictEqual(data.keypadFocused, true, '保存成功后应重新聚焦金额键盘');
  assert.strictEqual(data.saving, false);

  // 重置后可以继续录入第二笔
  pressKeys(page, '20');
  page.onCategoryTap({ currentTarget: { dataset: { id: 'expense_transport' } } });
  await page.onSaveTap();
  assert.strictEqual(calls.length, 2, '重置后应能继续保存第二笔');
  assert.strictEqual(calls[1].amount_cents, 2000);
});

test('未选分类时 onSaveTap 不写入并给出错误反馈', async () => {
  const { store, calls } = createFakeStore();
  const page = createPage(store);
  page.onLoad();

  pressKeys(page, '35');

  const data = await page.onSaveTap();

  assert.strictEqual(calls.length, 0, '未选分类不能写入存储');
  assert.ok(typeof data.feedback === 'string' && data.feedback.length > 0, '应给出错误反馈');
  assert.strictEqual(data.amountText, '35', '保存失败应保留用户输入');
  assert.strictEqual(data.amount_cents, 3500);
  assert.strictEqual(data.saving, false);
});

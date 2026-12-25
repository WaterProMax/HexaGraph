'use strict';

/**
 * 保存组装与存储接口调用测试（W3-07 / F-01 / F-03 / F-04 / F-08 / C4）
 *
 * 覆盖点：
 *   1. F-01 主流程：输入 35、选餐饮、点保存 → 新增一笔今天餐饮支出（3500 分）；
 *   2. 保存成功后返回 saved=true 并重置面板状态；
 *   3. 未选分类 / 分类不属于当前类型 → invalid_category，不写入；
 *   4. 非法金额（0 / 负数 / 小数 / 非数字 / 缺失）→ invalid_amount，不写入；
 *   5. 非法日期 / 未来日期 → 不写入；
 *   6. 备注超长 → note_too_long，不写入；空备注合法；
 *   7. 存储接口失败 → 透传错误，不重置状态；
 *   8. 保存不修改入参状态。
 */

const test = require('node:test');
const assert = require('node:assert');

const adapter = require('../src/storage/adapter.js');
const store = require('../src/record-store.js');
const save = require('../src/panel/save.js');
const { Keypad } = require('../src/panel/keypad.js');
const { createCategoryState, selectCategory } = require('../src/panel/categories.js');
const { initDate } = require('../src/panel/date.js');

/** 固定“当前时间”，保证“今天”可预期 */
const NOW = new Date(2024, 2, 15, 10, 30, 0); // 2024-03-15 本地时间
const TODAY = '2024-03-15';

/**
 * 清空底层存储，保证用例之间互不影响。
 *
 * @returns {Promise<void>}
 */
async function resetStorage() {
  await adapter.removeItem('records');
}

/**
 * 读取当前已存记录。
 *
 * @returns {Promise<Array<object>>}
 */
async function readRecords() {
  const result = await store.queryRecords();
  assert.strictEqual(result.success, true);
  return result.records;
}

/**
 * 构造面板状态：金额按键序列 + 分类 id + 备注。
 *
 * @param {{keys?: string, categoryId?: string|null, type?: string, note?: string, date?: string}} [opts]
 * @returns {object}
 */
function makeState(opts) {
  const options = opts || {};
  const keypad = new Keypad();
  for (const key of options.keys === undefined ? '35' : options.keys) {
    keypad.press(key);
  }
  const categoryState = createCategoryState({ type: options.type || 'expense' });
  const selected = options.categoryId === undefined ? 'expense_food' : options.categoryId;
  const withCategory = selected === null
    ? categoryState
    : selectCategory(categoryState, selected);
  const initial = initDate(NOW);

  return {
    amountText: keypad.getText(),
    amount_cents: keypad.getAmountCents(),
    type: withCategory.type,
    categories: withCategory.categories,
    selectedCategoryId: withCategory.selectedCategoryId,
    date: options.date === undefined ? initial.date : options.date,
    month: initial.month,
    note: options.note === undefined ? '' : options.note
  };
}

test('F-01：输入 35、选餐饮、点保存新增一笔今天餐饮支出', async () => {
  await resetStorage();

  const state = makeState({ keys: '35', categoryId: 'expense_food' });
  assert.strictEqual(state.amount_cents, 3500, '输入 35 元应为 3500 分');

  const result = await save.saveRecord(state, { now: NOW });

  assert.strictEqual(result.saved, true);
  assert.strictEqual(result.error, undefined);

  const records = await readRecords();
  assert.strictEqual(records.length, 1, '应新增且仅新增一条记录');

  const record = records[0];
  assert.strictEqual(record.amount_cents, 3500);
  assert.strictEqual(record.category_id, 'expense_food');
  assert.strictEqual(record.type, 'expense');
  assert.strictEqual(record.date, TODAY);
  assert.strictEqual(record.note, '');
  assert.strictEqual(typeof record.id, 'string');
  assert.ok(record.id.length > 0);

  // 返回的记录与落盘记录一致
  assert.deepStrictEqual(result.record, record);
});

test('保存成功后返回 saved=true 并重置面板状态', async () => {
  await resetStorage();

  const state = makeState({ keys: '35.5', categoryId: 'expense_food', note: '午餐' });
  const result = await save.saveRecord(state, { now: NOW });

  assert.strictEqual(result.saved, true);
  assert.ok(result.state, '成功结果必须带重置后的状态');

  const reset = result.state;
  assert.strictEqual(reset.amountText, '');
  assert.strictEqual(reset.amount_cents, null);
  assert.strictEqual(reset.selectedCategoryId, null);
  assert.strictEqual(reset.note, '');
  assert.strictEqual(reset.type, 'expense');
  assert.strictEqual(reset.date, TODAY);
  assert.strictEqual(reset.month, '2024-03');
  assert.ok(Array.isArray(reset.categories) && reset.categories.length > 0);

  // 重置后的状态不能是原状态对象本身
  assert.notStrictEqual(reset, state);
});

test('未选分类返回 invalid_category 且不写入', async () => {
  await resetStorage();

  const state = makeState({ keys: '35', categoryId: null });
  assert.strictEqual(state.selectedCategoryId, null);

  const result = await save.saveRecord(state, { now: NOW });

  assert.strictEqual(result.saved, false);
  assert.strictEqual(result.error, 'invalid_category');
  assert.strictEqual(result.field, 'category_id');
  assert.strictEqual(result.state, state, '失败时保持原状态，不重置');

  assert.strictEqual((await readRecords()).length, 0, '校验失败不能写入');
});

test('分类不属于当前收支类型返回 invalid_category 且不写入', async () => {
  await resetStorage();

  // 支出类型下强行塞入收入分类 id
  const state = makeState({ keys: '35', categoryId: null });
  state.selectedCategoryId = 'income_salary';

  const result = await save.saveRecord(state, { now: NOW });

  assert.strictEqual(result.saved, false);
  assert.strictEqual(result.error, 'invalid_category');
  assert.strictEqual((await readRecords()).length, 0);
});

test('非法金额返回 invalid_amount 且不写入', async () => {
  await resetStorage();

  const invalidAmounts = [null, undefined, 0, -100, 35.5, '3500', NaN, Infinity];
  for (const amount of invalidAmounts) {
    const state = makeState({ keys: '35', categoryId: 'expense_food' });
    state.amount_cents = amount;

    const result = await save.saveRecord(state, { now: NOW });
    assert.strictEqual(result.saved, false, '金额 ' + String(amount) + ' 应被拒绝');
    assert.strictEqual(result.error, 'invalid_amount');
    assert.strictEqual(result.field, 'amount_cents');
  }

  // 空输入（未按任何键）同样非法
  const emptyState = makeState({ keys: '', categoryId: 'expense_food' });
  assert.strictEqual(emptyState.amount_cents, null);
  const emptyResult = await save.saveRecord(emptyState, { now: NOW });
  assert.strictEqual(emptyResult.saved, false);
  assert.strictEqual(emptyResult.error, 'invalid_amount');

  assert.strictEqual((await readRecords()).length, 0, '非法金额不能写入');
});

test('非法日期与未来日期不写入', async () => {
  await resetStorage();

  const badDate = makeState({ keys: '35', categoryId: 'expense_food', date: '2024-02-30' });
  const badResult = await save.saveRecord(badDate, { now: NOW });
  assert.strictEqual(badResult.saved, false);
  assert.strictEqual(badResult.error, 'invalid_date');

  const futureDate = makeState({ keys: '35', categoryId: 'expense_food', date: '2024-03-16' });
  const futureResult = await save.saveRecord(futureDate, { now: NOW });
  assert.strictEqual(futureResult.saved, false);
  assert.strictEqual(futureResult.error, 'future_date');

  assert.strictEqual((await readRecords()).length, 0);
});

test('过去日期被接受并归入所属月份', async () => {
  await resetStorage();

  const state = makeState({ keys: '12', categoryId: 'expense_transport', date: '2024-02-20' });
  const result = await save.saveRecord(state, { now: NOW });

  assert.strictEqual(result.saved, true);
  const records = await readRecords();
  assert.strictEqual(records.length, 1);
  assert.strictEqual(records[0].date, '2024-02-20');
  assert.strictEqual(records[0].amount_cents, 1200);
  assert.strictEqual(records[0].category_id, 'expense_transport');
});

test('备注超长返回 note_too_long 且不写入，空备注合法', async () => {
  await resetStorage();

  const tooLong = makeState({ keys: '35', categoryId: 'expense_food', note: 'a'.repeat(51) });
  const tooLongResult = await save.saveRecord(tooLong, { now: NOW });
  assert.strictEqual(tooLongResult.saved, false);
  assert.strictEqual(tooLongResult.error, 'note_too_long');
  assert.strictEqual((await readRecords()).length, 0);

  const exact = makeState({ keys: '35', categoryId: 'expense_food', note: 'a'.repeat(50) });
  const exactResult = await save.saveRecord(exact, { now: NOW });
  assert.strictEqual(exactResult.saved, true);
  const records = await readRecords();
  assert.strictEqual(records.length, 1);
  assert.strictEqual(records[0].note.length, 50);
});

test('收入类型保存收入分类记录', async () => {
  await resetStorage();

  const state = makeState({ keys: '8000', categoryId: 'income_salary', type: 'income' });
  const result = await save.saveRecord(state, { now: NOW });

  assert.strictEqual(result.saved, true);
  const records = await readRecords();
  assert.strictEqual(records.length, 1);
  assert.strictEqual(records[0].type, 'income');
  assert.strictEqual(records[0].category_id, 'income_salary');
  assert.strictEqual(records[0].amount_cents, 800000);
});

test('存储接口失败时透传错误且不重置状态', async () => {
  await resetStorage();

  const failingStore = {
    addRecord: async () => ({ success: false, error: 'storage_write_failed' })
  };
  const state = makeState({ keys: '35', categoryId: 'expense_food' });

  const result = await save.saveRecord(state, { store: failingStore, now: NOW });
  assert.strictEqual(result.saved, false);
  assert.strictEqual(result.error, 'storage_write_failed');
  assert.strictEqual(result.state, state);

  // 抛异常的存储接口同样被兜住
  const throwingStore = {
    addRecord: async () => {
      throw new Error('boom');
    }
  };
  const thrown = await save.saveRecord(state, { store: throwingStore, now: NOW });
  assert.strictEqual(thrown.saved, false);
  assert.strictEqual(thrown.error, 'storage_write_failed');

  assert.strictEqual((await readRecords()).length, 0);
});

test('保存不修改入参状态', async () => {
  await resetStorage();

  const state = makeState({ keys: '35', categoryId: 'expense_food', note: '午餐' });
  const snapshot = JSON.parse(JSON.stringify(state));

  const result = await save.saveRecord(state, { now: NOW });
  assert.strictEqual(result.saved, true);
  assert.deepStrictEqual(state, snapshot, '保存过程不能修改入参状态');
});

test('连续保存两笔得到两条独立记录', async () => {
  await resetStorage();

  const first = await save.saveRecord(
    makeState({ keys: '35', categoryId: 'expense_food' }),
    { now: NOW }
  );
  assert.strictEqual(first.saved, true);

  // 用重置后的状态继续录入第二笔
  const second = makeState({ keys: '20', categoryId: 'expense_transport' });
  const secondResult = await save.saveRecord(second, { now: NOW });
  assert.strictEqual(secondResult.saved, true);

  const records = await readRecords();
  assert.strictEqual(records.length, 2);
  const ids = records.map((r) => r.id);
  assert.strictEqual(new Set(ids).size, 2, '两笔记录 id 不能重复');
  const amounts = records.map((r) => r.amount_cents).sort((a, b) => a - b);
  assert.deepStrictEqual(amounts, [2000, 3500]);
});
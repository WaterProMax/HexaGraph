'use strict';

// W3-04 收支切换与分类九宫格数据单测
//
// 覆盖：
//   1. 默认收支类型为支出，支出分类 ≥ 8 项（F-02）；
//   2. 切换收入后返回收入分类 ≥ 4 项，且两组 id 无交集（互不混用）；
//   3. 点选设置 selectedCategoryId，切换类型后清空已选；
//   4. 返回值为副本，不污染配置源数据。
//
// 仅使用 node:test + node:assert，不引入第三方依赖，不发起网络请求。

const test = require('node:test');
const assert = require('node:assert');
const path = require('node:path');

const MODULE_PATH = path.join(__dirname, '..', 'src', 'panel', 'categories.js');
const CONFIG_PATH = path.join(__dirname, '..', 'miniprogram', 'config', 'categories.js');

const panelCategories = require(MODULE_PATH);
const categoriesConfig = require(CONFIG_PATH);

const {
  DEFAULT_TYPE,
  normalizeType,
  getCategoriesByType,
  getExpenseCategories,
  getIncomeCategories,
  isValidCategoryForType,
  createCategoryState,
  switchType,
  selectCategory,
  setSelectedCategoryId,
} = panelCategories;

/** 取出 id 列表 */
function idsOf(list) {
  return list.map((item) => item.id);
}

// ------------------------------------------------------------ 导出接口

test('导出所需函数与常量', () => {
  assert.strictEqual(typeof getCategoriesByType, 'function');
  assert.strictEqual(typeof getExpenseCategories, 'function');
  assert.strictEqual(typeof getIncomeCategories, 'function');
  assert.strictEqual(typeof createCategoryState, 'function');
  assert.strictEqual(typeof switchType, 'function');
  assert.strictEqual(typeof selectCategory, 'function');
  assert.strictEqual(typeof setSelectedCategoryId, 'function');
  assert.strictEqual(typeof isValidCategoryForType, 'function');
  assert.strictEqual(DEFAULT_TYPE, 'expense');
});

// ------------------------------------------------------- 默认支出（F-04）

test('默认状态收支类型为支出', () => {
  const state = createCategoryState();
  assert.strictEqual(state.type, 'expense');
  assert.strictEqual(state.selectedCategoryId, null);
  assert.ok(Array.isArray(state.categories), 'categories 不是数组');
});

test('默认支出分类不少于 8 个（一屏九宫格）', () => {
  const state = createCategoryState();
  assert.ok(
    state.categories.length >= 8,
    '默认支出分类不足 8 个，实际为 ' + state.categories.length
  );
  assert.ok(getExpenseCategories().length >= 8, '支出分类不足 8 个');
});

test('默认支出分类每一项 type 均为 expense', () => {
  for (const item of createCategoryState().categories) {
    assert.strictEqual(item.type, 'expense', '支出分类 type 错误: ' + item.id);
  }
});

// ------------------------------------------------------- 切换收入（F-04）

test('切换收入后返回收入分类且不少于 4 个', () => {
  const state = switchType(createCategoryState(), 'income');
  assert.strictEqual(state.type, 'income');
  assert.ok(
    state.categories.length >= 4,
    '收入分类不足 4 个，实际为 ' + state.categories.length
  );
  for (const item of state.categories) {
    assert.strictEqual(item.type, 'income', '收入分类 type 错误: ' + item.id);
  }
});

test('支出与收入分类 id 无交集（互不混用）', () => {
  const expenseIds = idsOf(getExpenseCategories());
  const incomeIds = idsOf(getIncomeCategories());
  const incomeSet = new Set(incomeIds);
  const overlap = expenseIds.filter((id) => incomeSet.has(id));
  assert.deepStrictEqual(overlap, [], '支出与收入分类 id 存在交集: ' + overlap.join(','));
});

test('切换后列表与配置一致（条数、id 顺序）', () => {
  const expenseState = createCategoryState();
  assert.deepStrictEqual(idsOf(expenseState.categories), idsOf(categoriesConfig.expense));

  const incomeState = switchType(expenseState, 'income');
  assert.deepStrictEqual(idsOf(incomeState.categories), idsOf(categoriesConfig.income));
});

test('来回切换收支类型可恢复原列表', () => {
  const initial = createCategoryState();
  const income = switchType(initial, 'income');
  const back = switchType(income, 'expense');
  assert.strictEqual(back.type, 'expense');
  assert.deepStrictEqual(idsOf(back.categories), idsOf(initial.categories));
});

test('非法类型回落到默认支出', () => {
  assert.strictEqual(normalizeType('other'), 'expense');
  assert.strictEqual(normalizeType(undefined), 'expense');
  assert.strictEqual(normalizeType(null), 'expense');
  assert.strictEqual(normalizeType(''), 'expense');
  assert.strictEqual(normalizeType('Income'), 'expense');

  const state = switchType(createCategoryState(), 'unknown');
  assert.strictEqual(state.type, 'expense');
  assert.ok(state.categories.length >= 8);
});

test('getCategoriesByType 对未知类型返回支出列表', () => {
  assert.deepStrictEqual(idsOf(getCategoriesByType('nope')), idsOf(getExpenseCategories()));
});

// ------------------------------------------------------- 点选分类

test('点选支出分类后 selectedCategoryId 被设置', () => {
  const state = createCategoryState();
  const target = state.categories[0].id;
  const next = selectCategory(state, target);
  assert.strictEqual(next.selectedCategoryId, target);
  assert.strictEqual(next.type, 'expense');
  assert.deepStrictEqual(idsOf(next.categories), idsOf(state.categories));
});

test('setSelectedCategoryId 与 selectCategory 行为一致', () => {
  const state = createCategoryState();
  const target = state.categories[1].id;
  assert.deepStrictEqual(
    setSelectedCategoryId(state, target),
    selectCategory(state, target)
  );
});

test('点选收入分类后 selectedCategoryId 被设置', () => {
  const state = switchType(createCategoryState(), 'income');
  const target = state.categories[0].id;
  const next = selectCategory(state, target);
  assert.strictEqual(next.selectedCategoryId, target);
  assert.strictEqual(next.type, 'income');
});

test('切换收支类型后清空已选分类（不混用）', () => {
  const expenseState = selectCategory(createCategoryState(), getExpenseCategories()[0].id);
  assert.ok(expenseState.selectedCategoryId, '支出分类未选中');

  const incomeState = switchType(expenseState, 'income');
  assert.strictEqual(incomeState.selectedCategoryId, null, '切换收入后仍保留支出分类');
  assert.ok(
    !idsOf(incomeState.categories).includes(expenseState.selectedCategoryId),
    '收入列表混入了支出分类'
  );
});

test('点选不属于当前类型的分类 id 不生效', () => {
  const state = createCategoryState();
  const incomeId = getIncomeCategories()[0].id;
  const next = selectCategory(state, incomeId);
  assert.strictEqual(next.selectedCategoryId, null, '支出状态下选中了收入分类');

  const incomeState = switchType(state, 'income');
  const expenseId = getExpenseCategories()[0].id;
  const nextIncome = selectCategory(incomeState, expenseId);
  assert.strictEqual(nextIncome.selectedCategoryId, null, '收入状态下选中了支出分类');
});

test('非法 id 不改变已选分类', () => {
  const state = createCategoryState();
  const target = state.categories[0].id;
  const selected = selectCategory(state, target);
  for (const bad of ['', null, undefined, 0, 123, {}, [], '__not_a_category__']) {
    const next = selectCategory(selected, bad);
    assert.strictEqual(
      next.selectedCategoryId,
      target,
      '非法 id 改变了已选分类: ' + String(bad)
    );
  }
});

test('isValidCategoryForType 归属校验正确', () => {
  for (const item of getExpenseCategories()) {
    assert.strictEqual(isValidCategoryForType(item.id, 'expense'), true, item.id);
    assert.strictEqual(isValidCategoryForType(item.id, 'income'), false, item.id);
  }
  for (const item of getIncomeCategories()) {
    assert.strictEqual(isValidCategoryForType(item.id, 'income'), true, item.id);
    assert.strictEqual(isValidCategoryForType(item.id, 'expense'), false, item.id);
  }
  assert.strictEqual(isValidCategoryForType('__nope__', 'expense'), false);
  assert.strictEqual(isValidCategoryForType(null, 'expense'), false);
});

// ------------------------------------------------------- 不可变 / 副本语义

test('switchType / selectCategory 不修改入参状态', () => {
  const state = createCategoryState();
  const snapshot = JSON.stringify(state);
  switchType(state, 'income');
  selectCategory(state, state.categories[0].id);
  assert.strictEqual(JSON.stringify(state), snapshot, '入参状态被修改');
});

test('修改返回的分类列表不会污染配置源数据', () => {
  const before = JSON.stringify(categoriesConfig);

  const expense = getExpenseCategories();
  expense[0].name = '__mutated__';
  expense[0].type = 'income';
  expense.push({ id: 'expense_injected', name: '注入', type: 'expense', symbol: '?' });

  const income = getIncomeCategories();
  income.length = 0;

  const state = createCategoryState();
  state.categories[0].name = '__mutated__';

  assert.strictEqual(JSON.stringify(categoriesConfig), before, '配置源数据被污染');
});

test('两次调用返回不同的数组与元素引用（副本语义）', () => {
  const first = getExpenseCategories();
  const second = getExpenseCategories();
  assert.notStrictEqual(first, second);
  assert.notStrictEqual(first[0], second[0]);

  const stateA = createCategoryState();
  const stateB = createCategoryState();
  assert.notStrictEqual(stateA.categories, stateB.categories);
  assert.notStrictEqual(stateA.categories[0], stateB.categories[0]);
});

test('每个分类条目字段完整（id / name / type / symbol 均为非空字符串）', () => {
  const all = getExpenseCategories().concat(getIncomeCategories());
  assert.ok(all.length > 0, '分类总数为 0');
  for (const item of all) {
    for (const field of ['id', 'name', 'type', 'symbol']) {
      assert.strictEqual(typeof item[field], 'string', '字段 ' + field + ' 不是字符串');
      assert.ok(item[field].length > 0, '字段 ' + field + ' 为空: ' + JSON.stringify(item));
    }
  }
});
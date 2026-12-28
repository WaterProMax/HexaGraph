'use strict';

// W2-04 分类单测：支出分类数量、收入分类数量、两组 id 不相交、type 归属一致，
// 以及返回值为副本（修改不污染配置）。
// 仅使用 node:test + node:assert，不引入第三方依赖，不发起网络请求。
const test = require('node:test');
const assert = require('node:assert');
const path = require('node:path');

const SERVICE_PATH = path.join(
  __dirname,
  '..',
  'miniprogram',
  'services',
  'categoryService.js'
);
const CONFIG_PATH = path.join(__dirname, '..', 'miniprogram', 'config', 'categories.js');

const categoryService = require(SERVICE_PATH);
const categoriesConfig = require(CONFIG_PATH);

const { getExpenseCategories, getIncomeCategories } = categoryService;

/** 取出 id 列表 */
function idsOf(list) {
  return list.map((item) => item.id);
}

// ------------------------------------------------------------ 导出接口

test('服务导出 getExpenseCategories / getIncomeCategories 两个函数', () => {
  assert.strictEqual(typeof getExpenseCategories, 'function');
  assert.strictEqual(typeof getIncomeCategories, 'function');
});

test('两个读取函数均返回数组', () => {
  assert.ok(Array.isArray(getExpenseCategories()), '支出分类不是数组');
  assert.ok(Array.isArray(getIncomeCategories()), '收入分类不是数组');
});

// ------------------------------------------------------- 支出分类数量（F-02）

test('支出分类不少于 8 个（一屏平铺）', () => {
  const expense = getExpenseCategories();
  assert.ok(
    expense.length >= 8,
    '支出分类数量不足 8 个，实际为 ' + expense.length
  );
});

// ------------------------------------------------------- 收入分类数量（F-02）

test('收入分类不少于 4 个', () => {
  const income = getIncomeCategories();
  assert.ok(
    income.length >= 4,
    '收入分类数量不足 4 个，实际为 ' + income.length
  );
});

// ------------------------------------------------------- id 不相交（互不混用）

test('支出与收入分类 id 无交集', () => {
  const expenseIds = idsOf(getExpenseCategories());
  const incomeIds = idsOf(getIncomeCategories());
  const incomeSet = new Set(incomeIds);
  const overlap = expenseIds.filter((id) => incomeSet.has(id));
  assert.deepStrictEqual(overlap, [], '支出与收入分类 id 存在交集: ' + overlap.join(','));
});

test('同一组内 id 不重复', () => {
  for (const [label, list] of [
    ['支出', getExpenseCategories()],
    ['收入', getIncomeCategories()],
  ]) {
    const ids = idsOf(list);
    assert.strictEqual(
      new Set(ids).size,
      ids.length,
      label + '分类 id 存在重复'
    );
  }
});

// ------------------------------------------------------- type 归属一致

test('支出分类每一项 type 均为 expense', () => {
  const expense = getExpenseCategories();
  assert.ok(expense.length > 0, '支出分类为空');
  for (const item of expense) {
    assert.strictEqual(item.type, 'expense', '支出分类 type 错误: ' + item.id);
  }
});

test('收入分类每一项 type 均为 income', () => {
  const income = getIncomeCategories();
  assert.ok(income.length > 0, '收入分类为空');
  for (const item of income) {
    assert.strictEqual(item.type, 'income', '收入分类 type 错误: ' + item.id);
  }
});

test('支出分类中不含任何收入条目，收入分类中不含任何支出条目', () => {
  const expenseIds = idsOf(getExpenseCategories());
  const incomeIds = idsOf(getIncomeCategories());
  for (const id of expenseIds) {
    assert.ok(
      !/^income_/.test(id),
      '支出分类中混入了收入条目: ' + id
    );
  }
  for (const id of incomeIds) {
    assert.ok(
      !/^expense_/.test(id),
      '收入分类中混入了支出条目: ' + id
    );
  }
});

test('每个分类条目字段完整（id / name / type / symbol 均为非空字符串）', () => {
  const all = getExpenseCategories().concat(getIncomeCategories());
  assert.ok(all.length > 0, '分类总数为 0');
  for (const item of all) {
    for (const field of ['id', 'name', 'type', 'symbol']) {
      assert.strictEqual(
        typeof item[field],
        'string',
        '字段 ' + field + ' 不是字符串: ' + JSON.stringify(item)
      );
      assert.ok(
        item[field].length > 0,
        '字段 ' + field + ' 为空: ' + JSON.stringify(item)
      );
    }
  }
});

// ------------------------------------------------------- 返回值为副本

test('修改返回值不会污染配置源数据', () => {
  const beforeExpense = JSON.stringify(categoriesConfig.expense);
  const beforeIncome = JSON.stringify(categoriesConfig.income);

  const expense = getExpenseCategories();
  const income = getIncomeCategories();

  // 就地修改返回的数组与元素
  expense[0].name = '__mutated__';
  expense[0].type = 'income';
  expense.push({ id: 'expense_injected', name: '注入', type: 'expense', symbol: '?' });
  income[0].name = '__mutated__';
  income.length = 0;

  assert.strictEqual(
    JSON.stringify(categoriesConfig.expense),
    beforeExpense,
    '修改支出分类返回值污染了配置源数据'
  );
  assert.strictEqual(
    JSON.stringify(categoriesConfig.income),
    beforeIncome,
    '修改收入分类返回值污染了配置源数据'
  );
});

test('两次调用返回不同的数组与元素引用（副本语义）', () => {
  const first = getExpenseCategories();
  const second = getExpenseCategories();
  assert.notStrictEqual(first, second, '两次调用返回了同一个数组引用');
  assert.ok(first.length > 0 && second.length > 0, '支出分类为空');
  assert.notStrictEqual(first[0], second[0], '两次调用返回了同一个元素引用');

  const incomeFirst = getIncomeCategories();
  const incomeSecond = getIncomeCategories();
  assert.notStrictEqual(incomeFirst, incomeSecond, '两次调用返回了同一个数组引用');
  assert.ok(incomeFirst.length > 0 && incomeSecond.length > 0, '收入分类为空');
  assert.notStrictEqual(
    incomeFirst[0],
    incomeSecond[0],
    '两次调用返回了同一个元素引用'
  );
});

test('修改返回值后再次读取仍得到原始数据', () => {
  const original = getExpenseCategories();
  const originalFirstId = original[0].id;
  const originalFirstType = original[0].type;

  const mutated = getExpenseCategories();
  mutated[0].id = '__mutated_id__';
  mutated[0].type = 'income';

  const reread = getExpenseCategories();
  assert.strictEqual(reread[0].id, originalFirstId, '再次读取的 id 被污染');
  assert.strictEqual(reread[0].type, originalFirstType, '再次读取的 type 被污染');
});
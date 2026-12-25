'use strict';

// W2-09 分类索引单测：导入真实配置与业务模块，逐项校验 findCategory / isValidCategory，
// 并用受控 require.cache 夹具验证 expense_categories / income_categories 别名归一化。
// 仅使用 node:test + node:assert，不引入第三方依赖，不发起网络请求。
const test = require('node:test');
const assert = require('node:assert');
const path = require('node:path');

const CONFIG_PATH = path.join(__dirname, '..', 'miniprogram', 'config', 'categories.js');
const INDEX_PATH = path.join(__dirname, '..', 'miniprogram', 'services', 'categoryIndex.js');

const categoriesConfig = require(CONFIG_PATH);
const categoryIndex = require(INDEX_PATH);

const { findCategory, isValidCategory } = categoryIndex;

/** 相反类型 */
function oppositeType(type) {
  return type === 'expense' ? 'income' : 'expense';
}

/** 真实配置中的两组（按规范类型） */
const REAL_GROUPS = [
  { type: 'expense', items: categoriesConfig.expense },
  { type: 'income', items: categoriesConfig.income },
];

// ------------------------------------------------------------ 导出接口

test('导出 findCategory / isValidCategory 两个函数', () => {
  assert.strictEqual(typeof findCategory, 'function');
  assert.strictEqual(typeof isValidCategory, 'function');
});

// ------------------------------------------------- 逐项遍历真实配置

test('真实配置两组均非空', () => {
  for (const group of REAL_GROUPS) {
    assert.ok(Array.isArray(group.items), group.type + ' 分组不是数组');
    assert.ok(group.items.length > 0, group.type + ' 分组为空');
  }
});

test('findCategory 对真实配置每一项返回含 id/name/type/symbol 的对象', () => {
  for (const group of REAL_GROUPS) {
    for (const item of group.items) {
      const found = findCategory(item.id);
      assert.ok(found, '未找到分类: ' + item.id);
      assert.strictEqual(found.id, item.id, 'id 不一致: ' + item.id);
      assert.strictEqual(found.name, item.name, 'name 不一致: ' + item.id);
      assert.strictEqual(found.symbol, item.symbol, 'symbol 不一致: ' + item.id);
      assert.strictEqual(found.type, group.type, 'type 未归一化为分组类型: ' + item.id);
    }
  }
});

test('isValidCategory 对真实配置每一项：所属类型为 true，相反类型为 false', () => {
  for (const group of REAL_GROUPS) {
    const other = oppositeType(group.type);
    for (const item of group.items) {
      assert.strictEqual(
        isValidCategory(item.id, group.type),
        true,
        '所属类型校验应为 true: ' + item.id
      );
      assert.strictEqual(
        isValidCategory(item.id, other),
        false,
        '相反类型校验应为 false: ' + item.id
      );
    }
  }
});

test('isValidCategory 省略 type 时仅检查存在性', () => {
  for (const group of REAL_GROUPS) {
    for (const item of group.items) {
      assert.strictEqual(
        isValidCategory(item.id),
        true,
        '省略 type 时应为 true: ' + item.id
      );
    }
  }
});

// ------------------------------------------------------------ 边界

test('未知 id 返回 null 且校验为 false', () => {
  const unknown = '__not_a_real_category__';
  assert.strictEqual(findCategory(unknown), null);
  assert.strictEqual(isValidCategory(unknown), false);
  assert.strictEqual(isValidCategory(unknown, 'expense'), false);
  assert.strictEqual(isValidCategory(unknown, 'income'), false);
});

test('空 / 非字符串 id 返回 null 且校验为 false', () => {
  const badIds = ['', null, undefined, 0, 123, {}, [], true];
  for (const id of badIds) {
    assert.strictEqual(findCategory(id), null, 'findCategory 应返回 null: ' + String(id));
    assert.strictEqual(isValidCategory(id), false, 'isValidCategory 应为 false: ' + String(id));
    assert.strictEqual(
      isValidCategory(id, 'expense'),
      false,
      'isValidCategory(非法 id, expense) 应为 false: ' + String(id)
    );
  }
});

test('显式传入非法 type 返回 false', () => {
  const sample = REAL_GROUPS[0].items[0];
  const badTypes = ['', null, 'Expense', 'INCOME', 'expense_categories', 'income_categories', 'other', 0, {}];
  for (const type of badTypes) {
    assert.strictEqual(
      isValidCategory(sample.id, type),
      false,
      '非法 type 应为 false: ' + String(type)
    );
  }
});

test('索引不修改原配置对象', () => {
  const before = JSON.stringify(categoriesConfig);
  // 触发一次查找，确认无副作用
  for (const group of REAL_GROUPS) {
    for (const item of group.items) {
      findCategory(item.id);
      isValidCategory(item.id, group.type);
    }
  }
  assert.strictEqual(JSON.stringify(categoriesConfig), before, '原配置对象被修改');
});

test('findCategory 返回对象与配置项不是同一引用（不污染配置）', () => {
  const item = REAL_GROUPS[0].items[0];
  const found = findCategory(item.id);
  assert.notStrictEqual(found, item, '返回了配置项原引用');
  found.name = '__mutated__';
  found.type = 'income';
  assert.strictEqual(item.name !== '__mutated__', true, '修改返回值污染了配置项');
  assert.strictEqual(item.type, REAL_GROUPS[0].type, '修改返回值污染了配置项 type');
});

// ------------------------------------------- 别名归一化（受控 require.cache 夹具）

test('expense_categories / income_categories 别名归一化为 expense / income', () => {
  const savedConfigCache = require.cache[CONFIG_PATH];
  const savedIndexCache = require.cache[INDEX_PATH];

  const fixture = {
    expense_categories: [
      { id: 'fx_expense_a', name: '夹具支出A', type: 'expense', symbol: 'A' },
      { id: 'fx_expense_b', name: '夹具支出B', type: 'expense', symbol: 'B' },
    ],
    income_categories: [
      { id: 'fx_income_a', name: '夹具收入A', type: 'income', symbol: 'C' },
    ],
  };

  try {
    // 用受控夹具替换配置模块，并清除索引模块缓存以重新构建
    require.cache[CONFIG_PATH] = {
      id: CONFIG_PATH,
      filename: CONFIG_PATH,
      loaded: true,
      exports: fixture,
    };
    delete require.cache[INDEX_PATH];

    const fixtureIndex = require(INDEX_PATH);

    const expenseA = fixtureIndex.findCategory('fx_expense_a');
    assert.ok(expenseA, '别名分组中的支出分类未找到');
    assert.strictEqual(expenseA.type, 'expense', 'expense_categories 未归一化为 expense');
    assert.strictEqual(expenseA.name, '夹具支出A');
    assert.strictEqual(expenseA.symbol, 'A');

    const incomeA = fixtureIndex.findCategory('fx_income_a');
    assert.ok(incomeA, '别名分组中的收入分类未找到');
    assert.strictEqual(incomeA.type, 'income', 'income_categories 未归一化为 income');

    assert.strictEqual(fixtureIndex.isValidCategory('fx_expense_a', 'expense'), true);
    assert.strictEqual(fixtureIndex.isValidCategory('fx_expense_a', 'income'), false);
    assert.strictEqual(fixtureIndex.isValidCategory('fx_income_a', 'income'), true);
    assert.strictEqual(fixtureIndex.isValidCategory('fx_income_a', 'expense'), false);
    assert.strictEqual(fixtureIndex.isValidCategory('fx_expense_a'), true);

    // 夹具配置对象未被修改
    assert.deepStrictEqual(
      fixture.expense_categories.map((it) => it.type),
      ['expense', 'expense'],
      '夹具配置被修改'
    );
    assert.strictEqual(
      Object.prototype.hasOwnProperty.call(fixture.expense_categories[0], 'type'),
      true
    );
  } finally {
    // 恢复缓存，避免影响其它测试
    if (savedConfigCache) {
      require.cache[CONFIG_PATH] = savedConfigCache;
    } else {
      delete require.cache[CONFIG_PATH];
    }
    if (savedIndexCache) {
      require.cache[INDEX_PATH] = savedIndexCache;
    } else {
      delete require.cache[INDEX_PATH];
    }
  }
});

test('恢复缓存后真实配置索引仍可用', () => {
  // 清除索引缓存，强制基于已恢复的真实配置重新构建
  delete require.cache[INDEX_PATH];
  const reloaded = require(INDEX_PATH);
  const item = REAL_GROUPS[0].items[0];
  const found = reloaded.findCategory(item.id);
  assert.ok(found, '恢复缓存后真实分类未找到');
  assert.strictEqual(found.type, REAL_GROUPS[0].type);
});
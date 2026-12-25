'use strict';

// W2-10 配置驱动性回归测试
//
// 目标（N-09 / F-02）：分类全部集中在 miniprogram/config/categories.js，
// 增删一个分类只需改配置，页面与统计逻辑无需改动。因此本测试：
//   1. 遍历配置中的全部分类（不硬编码任何 id / 名称 / 数量），
//      断言每个 id 都能被 findCategory 命中，且 isValidCategory 归属校验正确；
//   2. 断言读取接口（categoryService）返回条数与配置条数一致；
//   3. 用受控 require.cache 夹具模拟“增删一个分类”，断言索引与读取接口
//      自动跟随配置变化，无需改动任何业务代码。
//
// 仅使用 node:test + node:assert，不引入第三方依赖，不发起网络请求。

const test = require('node:test');
const assert = require('node:assert');
const path = require('node:path');

const CONFIG_PATH = path.join(__dirname, '..', 'miniprogram', 'config', 'categories.js');
const INDEX_PATH = path.join(__dirname, '..', 'miniprogram', 'services', 'categoryIndex.js');
const SERVICE_PATH = path.join(__dirname, '..', 'miniprogram', 'services', 'categoryService.js');

const categoriesConfig = require(CONFIG_PATH);
const { findCategory, isValidCategory } = require(INDEX_PATH);
const { getExpenseCategories, getIncomeCategories } = require(SERVICE_PATH);

/** 相反类型 */
function oppositeType(type) {
  return type === 'expense' ? 'income' : 'expense';
}

/**
 * 从真实配置中收集全部分类（不硬编码 id / 数量）。
 * 同时兼容 expense / income 与 expense_categories / income_categories 两种分组键。
 * @returns {Array<{type: ('expense'|'income'), items: Array<Object>}>}
 */
function collectConfigGroups(config) {
  const keyToType = {
    expense: 'expense',
    income: 'income',
    expense_categories: 'expense',
    income_categories: 'income',
  };
  const groups = [];
  Object.keys(config).forEach((key) => {
    const type = keyToType[key];
    if (!type) {
      return;
    }
    const items = config[key];
    if (Array.isArray(items)) {
      groups.push({ type, items });
    }
  });
  return groups;
}

const REAL_GROUPS = collectConfigGroups(categoriesConfig);

/** 真实配置中的全部条目（附带所属分组类型） */
const ALL_ITEMS = REAL_GROUPS.reduce((acc, group) => {
  group.items.forEach((item) => acc.push({ type: group.type, item }));
  return acc;
}, []);

// ------------------------------------------------------------ 前置：配置可遍历

test('配置中至少存在一个分组，且每个分组都是非空数组', () => {
  assert.ok(REAL_GROUPS.length > 0, '配置中未找到任何分类分组');
  for (const group of REAL_GROUPS) {
    assert.ok(Array.isArray(group.items), group.type + ' 分组不是数组');
    assert.ok(group.items.length > 0, group.type + ' 分组为空');
  }
  assert.ok(ALL_ITEMS.length > 0, '配置中没有任何分类条目');
});

test('配置中每个条目都有非空字符串 id', () => {
  for (const { item } of ALL_ITEMS) {
    assert.strictEqual(typeof item.id, 'string', 'id 不是字符串: ' + JSON.stringify(item));
    assert.ok(item.id.length > 0, 'id 为空: ' + JSON.stringify(item));
  }
});

// ------------------------------------------- 遍历配置：findCategory 全部命中

test('配置中每个分类 id 都能被 findCategory 命中', () => {
  for (const { type, item } of ALL_ITEMS) {
    const found = findCategory(item.id);
    assert.ok(found, 'findCategory 未命中配置中的分类: ' + item.id);
    assert.strictEqual(found.id, item.id, 'findCategory 返回的 id 不一致: ' + item.id);
    assert.strictEqual(found.name, item.name, 'findCategory 返回的 name 不一致: ' + item.id);
    assert.strictEqual(found.symbol, item.symbol, 'findCategory 返回的 symbol 不一致: ' + item.id);
    assert.strictEqual(found.type, type, 'findCategory 返回的 type 与所在分组不一致: ' + item.id);
  }
});

// ------------------------------------------- 遍历配置：isValidCategory 归属校验

test('配置中每个分类的归属校验正确（所属类型 true，相反类型 false）', () => {
  for (const { type, item } of ALL_ITEMS) {
    assert.strictEqual(
      isValidCategory(item.id, type),
      true,
      '所属类型校验应为 true: ' + item.id + ' / ' + type
    );
    assert.strictEqual(
      isValidCategory(item.id, oppositeType(type)),
      false,
      '相反类型校验应为 false: ' + item.id + ' / ' + oppositeType(type)
    );
    assert.strictEqual(
      isValidCategory(item.id),
      true,
      '省略 type 时存在性校验应为 true: ' + item.id
    );
  }
});

// ------------------------------------------- 读取接口条数与配置条数一致

test('读取接口返回条数与配置文件条数一致', () => {
  const expenseFromConfig = REAL_GROUPS.filter((g) => g.type === 'expense').reduce(
    (sum, g) => sum + g.items.length,
    0
  );
  const incomeFromConfig = REAL_GROUPS.filter((g) => g.type === 'income').reduce(
    (sum, g) => sum + g.items.length,
    0
  );

  const expenseFromService = getExpenseCategories();
  const incomeFromService = getIncomeCategories();

  assert.strictEqual(
    expenseFromService.length,
    expenseFromConfig,
    '支出分类接口条数(' + expenseFromService.length + ')与配置条数(' + expenseFromConfig + ')不一致'
  );
  assert.strictEqual(
    incomeFromService.length,
    incomeFromConfig,
    '收入分类接口条数(' + incomeFromService.length + ')与配置条数(' + incomeFromConfig + ')不一致'
  );
  assert.strictEqual(
    expenseFromService.length + incomeFromService.length,
    ALL_ITEMS.length,
    '接口返回总条数与配置总条数不一致'
  );
});

test('读取接口返回的每个 id 都能被 findCategory 命中且归属正确', () => {
  const serviceLists = [
    { type: 'expense', list: getExpenseCategories() },
    { type: 'income', list: getIncomeCategories() },
  ];
  for (const { type, list } of serviceLists) {
    for (const item of list) {
      const found = findCategory(item.id);
      assert.ok(found, '接口返回的分类未被索引命中: ' + item.id);
      assert.strictEqual(found.type, type, '接口返回的分类归属类型错误: ' + item.id);
      assert.strictEqual(isValidCategory(item.id, type), true, '接口返回的分类归属校验失败: ' + item.id);
      assert.strictEqual(
        isValidCategory(item.id, oppositeType(type)),
        false,
        '接口返回的分类在相反类型下校验应为 false: ' + item.id
      );
    }
  }
});

test('配置中每个 id 都出现在对应类型的读取接口结果中', () => {
  const serviceIds = {
    expense: new Set(getExpenseCategories().map((it) => it.id)),
    income: new Set(getIncomeCategories().map((it) => it.id)),
  };
  for (const { type, item } of ALL_ITEMS) {
    assert.ok(
      serviceIds[type].has(item.id),
      '配置中的分类未出现在 ' + type + ' 读取接口结果中: ' + item.id
    );
  }
});

// ------------------------- 配置驱动性：模拟“增删一个分类”只需改配置

/**
 * 用受控配置夹具重新加载索引与读取服务，执行断言后恢复 require.cache。
 * @param {Object} fixture 配置对象
 * @param {(ctx: {index: Object, service: Object}) => void} assertions
 */
function withConfigFixture(fixture, assertions) {
  const savedConfig = require.cache[CONFIG_PATH];
  const savedIndex = require.cache[INDEX_PATH];
  const savedService = require.cache[SERVICE_PATH];

  try {
    require.cache[CONFIG_PATH] = {
      id: CONFIG_PATH,
      filename: CONFIG_PATH,
      loaded: true,
      exports: fixture,
    };
    delete require.cache[INDEX_PATH];
    delete require.cache[SERVICE_PATH];

    const index = require(INDEX_PATH);
    const service = require(SERVICE_PATH);
    assertions({ index, service });
  } finally {
    if (savedConfig) {
      require.cache[CONFIG_PATH] = savedConfig;
    } else {
      delete require.cache[CONFIG_PATH];
    }
    if (savedIndex) {
      require.cache[INDEX_PATH] = savedIndex;
    } else {
      delete require.cache[INDEX_PATH];
    }
    if (savedService) {
      require.cache[SERVICE_PATH] = savedService;
    } else {
      delete require.cache[SERVICE_PATH];
    }
  }
}

test('新增一个分类只需改配置：索引与读取接口自动跟随', () => {
  const baseExpense = categoriesConfig.expense.map((it) => ({ ...it }));
  const baseIncome = categoriesConfig.income.map((it) => ({ ...it }));
  const newExpense = { id: 'expense_fixture_new', name: '夹具新增支出', type: 'expense', symbol: '🧪' };
  const newIncome = { id: 'income_fixture_new', name: '夹具新增收入', type: 'income', symbol: '🧪' };

  const fixture = {
    expense: baseExpense.concat([newExpense]),
    income: baseIncome.concat([newIncome]),
  };

  withConfigFixture(fixture, ({ index, service }) => {
    // 索引自动包含新增分类
    const foundExpense = index.findCategory(newExpense.id);
    assert.ok(foundExpense, '新增支出分类未被索引命中');
    assert.strictEqual(foundExpense.type, 'expense');
    assert.strictEqual(index.isValidCategory(newExpense.id, 'expense'), true);
    assert.strictEqual(index.isValidCategory(newExpense.id, 'income'), false);

    const foundIncome = index.findCategory(newIncome.id);
    assert.ok(foundIncome, '新增收入分类未被索引命中');
    assert.strictEqual(foundIncome.type, 'income');
    assert.strictEqual(index.isValidCategory(newIncome.id, 'income'), true);
    assert.strictEqual(index.isValidCategory(newIncome.id, 'expense'), false);

    // 读取接口条数自动跟随配置
    assert.strictEqual(
      service.getExpenseCategories().length,
      baseExpense.length + 1,
      '新增支出分类后读取接口条数未跟随配置'
    );
    assert.strictEqual(
      service.getIncomeCategories().length,
      baseIncome.length + 1,
      '新增收入分类后读取接口条数未跟随配置'
    );
  });
});

test('删除一个分类只需改配置：索引与读取接口自动跟随', () => {
  const removedExpense = categoriesConfig.expense[0];
  const removedIncome = categoriesConfig.income[0];
  const fixture = {
    expense: categoriesConfig.expense.filter((it) => it.id !== removedExpense.id).map((it) => ({ ...it })),
    income: categoriesConfig.income.filter((it) => it.id !== removedIncome.id).map((it) => ({ ...it })),
  };

  withConfigFixture(fixture, ({ index, service }) => {
    // 被删除的分类不再命中
    assert.strictEqual(index.findCategory(removedExpense.id), null, '已删除的支出分类仍被索引命中');
    assert.strictEqual(index.isValidCategory(removedExpense.id), false, '已删除的支出分类仍通过校验');
    assert.strictEqual(index.findCategory(removedIncome.id), null, '已删除的收入分类仍被索引命中');
    assert.strictEqual(index.isValidCategory(removedIncome.id), false, '已删除的收入分类仍通过校验');

    // 读取接口条数自动跟随配置
    assert.strictEqual(
      service.getExpenseCategories().length,
      categoriesConfig.expense.length - 1,
      '删除支出分类后读取接口条数未跟随配置'
    );
    assert.strictEqual(
      service.getIncomeCategories().length,
      categoriesConfig.income.length - 1,
      '删除收入分类后读取接口条数未跟随配置'
    );

    // 其余分类仍可正常查找与校验
    for (const item of fixture.expense) {
      assert.ok(index.findCategory(item.id), '剩余支出分类未被命中: ' + item.id);
      assert.strictEqual(index.isValidCategory(item.id, 'expense'), true);
    }
    for (const item of fixture.income) {
      assert.ok(index.findCategory(item.id), '剩余收入分类未被命中: ' + item.id);
      assert.strictEqual(index.isValidCategory(item.id, 'income'), true);
    }
  });
});

test('夹具测试后真实配置索引与读取接口仍与配置一致', () => {
  // 强制基于真实配置重新加载，确认缓存已正确恢复
  delete require.cache[INDEX_PATH];
  delete require.cache[SERVICE_PATH];
  const reloadedIndex = require(INDEX_PATH);
  const reloadedService = require(SERVICE_PATH);

  for (const { type, item } of ALL_ITEMS) {
    const found = reloadedIndex.findCategory(item.id);
    assert.ok(found, '恢复后真实分类未被命中: ' + item.id);
    assert.strictEqual(found.type, type, '恢复后真实分类归属类型错误: ' + item.id);
    assert.strictEqual(reloadedIndex.isValidCategory(item.id, type), true);
  }

  const expenseFromConfig = REAL_GROUPS.filter((g) => g.type === 'expense').reduce(
    (sum, g) => sum + g.items.length,
    0
  );
  const incomeFromConfig = REAL_GROUPS.filter((g) => g.type === 'income').reduce(
    (sum, g) => sum + g.items.length,
    0
  );
  assert.strictEqual(reloadedService.getExpenseCategories().length, expenseFromConfig);
  assert.strictEqual(reloadedService.getIncomeCategories().length, incomeFromConfig);
});
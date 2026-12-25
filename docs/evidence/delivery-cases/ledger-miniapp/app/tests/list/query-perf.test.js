'use strict';

// W5-10 2000 条量级性能与查询边界回归测试（N-02 / F-06 / M5 / C6）
//
// 覆盖：
//   1. 基于 fixture 生成器构造 2000 条记录（12 个月 × 多分类 × 含“咖啡”备注），
//      验证按月份查询耗时 < 100ms、三条件组合查询耗时 < 200ms；
//   2. 结果严格按日期倒序（同日期按 id 倒序）；
//   3. 空数据、空条件、全条件无命中均返回数组（空数组或全量）且不抛错；
//   4. month 传入非法格式（如 “2024-13”）时返回空数组且不抛错。
//
// 性能断言说明：
//   - 计时使用 process.hrtime.bigint()，只统计 queryRecords 调用本身；
//   - 每个场景先做一次预热（不计时），再取多次运行的最小耗时作为判定值，
//     避免 JIT 预热与偶发 GC 抖动导致的假失败；
//   - 阈值直接取自任务验收标准（100ms / 200ms），不做任何放宽。
//
// 仅使用 node:test + node:assert，不引入第三方依赖，不发起网络请求。

const test = require('node:test');
const assert = require('node:assert');

const { queryRecords } = require('../../src/list/query.js');
const fixture = require('../fixtures/list-records.js');

const {
  buildRecords,
  MONTHS,
  COFFEE_KEYWORD,
  COFFEE_COUNT,
  COFFEE_BY_MONTH_CATEGORY
} = fixture;

/** 目标记录量级（N-02：日常 2000 条以内） */
const TARGET_SIZE = 2000;

/** 按月份查询耗时上限（毫秒） */
const MONTH_QUERY_BUDGET_MS = 100;

/** 三条件组合查询耗时上限（毫秒） */
const COMBINED_QUERY_BUDGET_MS = 200;

/** 计时重复次数（取最小值，抵消偶发抖动） */
const REPEAT = 5;

/**
 * 构造 2000 条记录：把 fixture 的 1000 条确定性记录复制一份，
 * 第二份使用不同的 id 前缀，保证 id 唯一且数据分布与 fixture 完全一致。
 *
 * @returns {Array<object>} 2000 条记录
 */
function build2000Records() {
  const base = buildRecords();
  const records = [];

  for (let copy = 0; copy < 2; copy += 1) {
    const prefix = copy === 0 ? '' : 'b-';
    for (const record of base) {
      records.push(
        Object.assign({}, record, {
          id: prefix + record.id
        })
      );
    }
  }

  return records;
}

/**
 * 从 fixture 的“月份 → 分类 → 条数”分布中挑出一个真实存在的三条件组合，
 * 保证三条件组合查询用例有命中记录（不硬编码猜测数据分布）。
 *
 * @returns {{month: string, category_id: string, keyword: string, expectedPerCopy: number}}
 */
function pickCombinedQuery() {
  const months = Object.keys(COFFEE_BY_MONTH_CATEGORY).sort();
  for (const month of months) {
    const byCategory = COFFEE_BY_MONTH_CATEGORY[month];
    const categories = Object.keys(byCategory).sort();
    for (const categoryId of categories) {
      const count = byCategory[categoryId];
      if (count > 0) {
        return {
          month,
          category_id: categoryId,
          keyword: COFFEE_KEYWORD,
          expectedPerCopy: count
        };
      }
    }
  }
  throw new Error('fixture 中不存在含“咖啡”的月份+分类组合，无法构造三条件查询用例');
}

/**
 * 测量一次调用的耗时（毫秒，浮点）。
 *
 * @param {() => void} fn 被测调用
 * @returns {number} 耗时毫秒
 */
function timeOnce(fn) {
  const start = process.hrtime.bigint();
  fn();
  const end = process.hrtime.bigint();
  return Number(end - start) / 1e6;
}

/**
 * 预热一次后重复计时，返回最小耗时（毫秒）。
 *
 * @param {() => void} fn 被测调用
 * @returns {number} 最小耗时毫秒
 */
function measureMin(fn) {
  fn(); // 预热，不计时
  let min = Infinity;
  for (let i = 0; i < REPEAT; i += 1) {
    const elapsed = timeOnce(fn);
    if (elapsed < min) min = elapsed;
  }
  return min;
}

/**
 * 断言记录数组严格按日期倒序（同日期按 id 倒序）。
 *
 * @param {Array<object>} records
 * @param {string} label 断言标签
 */
function assertStrictDescending(records, label) {
  for (let i = 1; i < records.length; i += 1) {
    const prev = records[i - 1];
    const curr = records[i];
    if (prev.date === curr.date) {
      assert.ok(
        prev.id > curr.id,
        label + '：同日期应按 id 倒序，位置 ' + (i - 1) + '/' + i + ' 为 ' + prev.id + ' / ' + curr.id
      );
    } else {
      assert.ok(
        prev.date > curr.date,
        label + '：应按日期倒序，位置 ' + (i - 1) + '/' + i + ' 为 ' + prev.date + ' / ' + curr.date
      );
    }
  }
}

/** 取 id 序列 */
function ids(records) {
  return records.map((record) => record.id);
}

/** 升序排序（显式字符串比较，避免默认排序的隐式转换） */
function sortedAsc(values) {
  return values.slice().sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
}

// ------------------------------------------------------------ 数据准备

test('构造 2000 条记录：数量、id 唯一、覆盖 12 个月', () => {
  const records = build2000Records();
  assert.strictEqual(records.length, TARGET_SIZE);

  const idSet = new Set(ids(records));
  assert.strictEqual(idSet.size, TARGET_SIZE, 'id 必须唯一');

  const months = new Set(records.map((record) => record.date.slice(0, 7)));
  assert.strictEqual(months.size, MONTHS.length, '应覆盖 12 个月份');
  for (const month of MONTHS) {
    assert.ok(months.has(month), '应包含月份 ' + month);
  }

  // 每条记录字段完整，可参与查询
  for (const record of records) {
    assert.match(record.date, /^\d{4}-\d{2}-\d{2}$/);
    assert.strictEqual(typeof record.id, 'string');
    assert.strictEqual(typeof record.category_id, 'string');
    assert.strictEqual(typeof record.note, 'string');
  }
});

// ------------------------------------------------------------ 性能：按月份查询

test('性能：2000 条记录下按月份查询耗时 < 100ms', () => {
  const records = build2000Records();
  const month = '2024-06';

  const elapsed = measureMin(() => {
    queryRecords({ month }, records);
  });

  assert.ok(
    elapsed < MONTH_QUERY_BUDGET_MS,
    '按月份查询耗时 ' + elapsed.toFixed(3) + 'ms 应 < ' + MONTH_QUERY_BUDGET_MS + 'ms'
  );
});

test('性能：2000 条记录下按月份查询结果正确且严格倒序', () => {
  const records = build2000Records();
  const month = '2024-06';

  const result = queryRecords({ month }, records);

  assert.ok(Array.isArray(result));
  assert.ok(result.length > 0, '该月份应有记录');

  // 完全匹配：结果集合等于数据中该月份的全部记录
  const expectedIds = sortedAsc(
    records.filter((record) => record.date.slice(0, 7) === month).map((record) => record.id)
  );
  assert.deepStrictEqual(sortedAsc(ids(result)), expectedIds, '结果应完全匹配该月份记录');
  assert.strictEqual(result.length, expectedIds.length);

  // 每条记录都属于该月份
  for (const record of result) {
    assert.strictEqual(record.date.slice(0, 7), month);
  }

  assertStrictDescending(result, '按月份查询');
});

test('性能：2000 条记录下逐月查询均 < 100ms 且结果严格倒序', () => {
  const records = build2000Records();

  for (const month of MONTHS) {
    const elapsed = measureMin(() => {
      queryRecords({ month }, records);
    });
    assert.ok(
      elapsed < MONTH_QUERY_BUDGET_MS,
      month + ' 按月份查询耗时 ' + elapsed.toFixed(3) + 'ms 应 < ' + MONTH_QUERY_BUDGET_MS + 'ms'
    );

    const result = queryRecords({ month }, records);
    assert.ok(result.length > 0, month + ' 应有记录');
    assertStrictDescending(result, month + ' 按月份查询');
  }
});

// ------------------------------------------------------------ 性能：三条件组合查询

test('性能：2000 条记录下三条件组合查询耗时 < 200ms', () => {
  const records = build2000Records();
  const picked = pickCombinedQuery();
  const query = {
    month: picked.month,
    category_id: picked.category_id,
    keyword: picked.keyword
  };

  const elapsed = measureMin(() => {
    queryRecords(query, records);
  });

  assert.ok(
    elapsed < COMBINED_QUERY_BUDGET_MS,
    '三条件组合查询耗时 ' + elapsed.toFixed(3) + 'ms 应 < ' + COMBINED_QUERY_BUDGET_MS + 'ms'
  );
});

test('性能：三条件组合查询结果正确且严格倒序', () => {
  const records = build2000Records();
  const picked = pickCombinedQuery();
  const query = {
    month: picked.month,
    category_id: picked.category_id,
    keyword: picked.keyword
  };

  const result = queryRecords(query, records);

  assert.ok(Array.isArray(result));
  assert.ok(result.length > 0, '该组合应有命中记录：' + JSON.stringify(query));

  // 完全匹配：三个条件同时成立
  const expectedIds = sortedAsc(
    records
      .filter(
        (record) =>
          record.date.slice(0, 7) === query.month &&
          record.category_id === query.category_id &&
          record.note.indexOf(query.keyword) !== -1
      )
      .map((record) => record.id)
  );
  assert.deepStrictEqual(sortedAsc(ids(result)), expectedIds, '结果应为三条件交集');
  assert.strictEqual(result.length, expectedIds.length);
  // 2000 条 = fixture 1000 条的两份副本
  assert.strictEqual(result.length, picked.expectedPerCopy * 2, '命中条数应与 fixture 分布一致');

  for (const record of result) {
    assert.strictEqual(record.date.slice(0, 7), query.month);
    assert.strictEqual(record.category_id, query.category_id);
    assert.ok(record.note.indexOf(query.keyword) !== -1);
  }

  assertStrictDescending(result, '三条件组合查询');
});

test('性能：2000 条记录下仅关键词查询耗时 < 200ms 且严格倒序', () => {
  const records = build2000Records();

  const elapsed = measureMin(() => {
    queryRecords({ keyword: COFFEE_KEYWORD }, records);
  });
  assert.ok(
    elapsed < COMBINED_QUERY_BUDGET_MS,
    '关键词查询耗时 ' + elapsed.toFixed(3) + 'ms 应 < ' + COMBINED_QUERY_BUDGET_MS + 'ms'
  );

  const result = queryRecords({ keyword: COFFEE_KEYWORD }, records);
  // 2000 条 = fixture 1000 条的两份副本，命中数应为 2 × COFFEE_COUNT
  assert.strictEqual(result.length, COFFEE_COUNT * 2);
  assertStrictDescending(result, '关键词查询');
});

// ------------------------------------------------------------ 严格倒序（全量）

test('空条件：2000 条记录全量返回且严格日期倒序', () => {
  const records = build2000Records();

  const result = queryRecords({}, records);

  assert.ok(Array.isArray(result));
  assert.strictEqual(result.length, TARGET_SIZE, '空条件应返回全量记录');
  assertStrictDescending(result, '空条件全量');

  // 首条为最晚日期，末条为最早日期
  const dates = records.map((record) => record.date);
  const maxDate = dates.reduce((a, b) => (a > b ? a : b));
  const minDate = dates.reduce((a, b) => (a < b ? a : b));
  assert.strictEqual(result[0].date, maxDate);
  assert.strictEqual(result[result.length - 1].date, minDate);
});

test('空条件：省略 query 参数同样返回全量且严格倒序', () => {
  const records = build2000Records();

  const result = queryRecords(undefined, records);
  assert.strictEqual(result.length, TARGET_SIZE);
  assertStrictDescending(result, '省略 query');
});

// ------------------------------------------------------------ 边界：空数据

test('边界：空数据（空数组）任意条件均返回空数组且不抛错', () => {
  const cases = [
    {},
    { month: '2024-06' },
    { category_id: 'expense_food' },
    { keyword: COFFEE_KEYWORD },
    { month: '2024-06', category_id: 'expense_food', keyword: COFFEE_KEYWORD }
  ];

  for (const query of cases) {
    let result;
    assert.doesNotThrow(() => {
      result = queryRecords(query, []);
    }, '空数据不应抛错：' + JSON.stringify(query));
    assert.ok(Array.isArray(result), '应返回数组：' + JSON.stringify(query));
    assert.deepStrictEqual(result, [], '空数据应返回空数组：' + JSON.stringify(query));
  }
});

// ------------------------------------------------------------ 边界：空条件

test('边界：空条件（空字符串 / null / undefined）返回全量且不抛错', () => {
  const records = build2000Records();

  const cases = [
    { month: '', category_id: '', keyword: '' },
    { month: null, category_id: null, keyword: null },
    { month: undefined, category_id: undefined, keyword: undefined }
  ];

  for (const query of cases) {
    let result;
    assert.doesNotThrow(() => {
      result = queryRecords(query, records);
    }, '空条件不应抛错：' + JSON.stringify(query));
    assert.ok(Array.isArray(result), '应返回数组：' + JSON.stringify(query));
    assert.strictEqual(result.length, TARGET_SIZE, '空条件应返回全量：' + JSON.stringify(query));
    assertStrictDescending(result, '空条件 ' + JSON.stringify(query));
  }
});

test('边界：纯空白条件不抛错且返回数组', () => {
  const records = build2000Records();
  const query = { month: '   ', category_id: '   ', keyword: '   ' };

  let result;
  assert.doesNotThrow(() => {
    result = queryRecords(query, records);
  }, '纯空白条件不应抛错');
  assert.ok(Array.isArray(result), '应返回数组');
  // 纯空白关键词视为无条件；纯空白月份不是合法 YYYY-MM，按契约返回空数组
  assert.ok(
    result.length === 0 || result.length === TARGET_SIZE,
    '纯空白条件应返回空数组或全量，实际：' + result.length
  );
  assertStrictDescending(result, '纯空白条件');
});

// ------------------------------------------------------------ 边界：全条件无命中

test('边界：全条件无命中返回空数组且不抛错', () => {
  const records = build2000Records();

  const cases = [
    // 月份存在但分类不存在
    { month: '2024-06', category_id: 'expense_not_exist', keyword: COFFEE_KEYWORD },
    // 分类存在但关键词无匹配
    { month: '2024-06', category_id: 'expense_food', keyword: '不存在的关键词' },
    // 月份无记录
    { month: '2023-01', category_id: 'expense_food', keyword: COFFEE_KEYWORD },
    // 三条件互斥：收入分类 + 咖啡关键词（fixture 中咖啡记录均为支出）
    { month: '2024-06', category_id: 'income_salary', keyword: COFFEE_KEYWORD }
  ];

  for (const query of cases) {
    let result;
    assert.doesNotThrow(() => {
      result = queryRecords(query, records);
    }, '无命中不应抛错：' + JSON.stringify(query));
    assert.ok(Array.isArray(result), '应返回数组：' + JSON.stringify(query));
    assert.deepStrictEqual(result, [], '无命中应返回空数组：' + JSON.stringify(query));
  }
});

// ------------------------------------------------------------ 边界：非法月份

test('边界：month 非法格式（2024-13 等）返回空数组且不抛错', () => {
  const records = build2000Records();

  const invalidMonths = [
    '2024-13',
    '2024-00',
    '2024-1',
    '2024/06',
    '202406',
    '2024-06-01',
    'abcd-ef',
    '2024-99',
    ' 2024-06',
    '2024-06 '
  ];

  for (const month of invalidMonths) {
    let result;
    assert.doesNotThrow(() => {
      result = queryRecords({ month }, records);
    }, '非法月份不应抛错：' + JSON.stringify(month));
    assert.ok(Array.isArray(result), '应返回数组：' + JSON.stringify(month));
    assert.deepStrictEqual(result, [], '非法月份应返回空数组：' + JSON.stringify(month));
  }
});

test('边界：非法月份与其它条件组合时同样返回空数组且不抛错', () => {
  const records = build2000Records();

  const cases = [
    { month: '2024-13', category_id: 'expense_food' },
    { month: '2024-13', keyword: COFFEE_KEYWORD },
    { month: '2024-13', category_id: 'expense_food', keyword: COFFEE_KEYWORD }
  ];

  for (const query of cases) {
    let result;
    assert.doesNotThrow(() => {
      result = queryRecords(query, records);
    }, '非法月份组合不应抛错：' + JSON.stringify(query));
    assert.ok(Array.isArray(result), '应返回数组：' + JSON.stringify(query));
    assert.deepStrictEqual(result, [], '非法月份组合应返回空数组：' + JSON.stringify(query));
  }
});

// ------------------------------------------------------------ 边界：不修改入参

test('边界：2000 条记录查询不修改入参数组与记录对象', () => {
  const records = build2000Records();
  const snapshot = JSON.stringify(records);
  const picked = pickCombinedQuery();

  queryRecords({}, records);
  queryRecords({ month: '2024-06' }, records);
  queryRecords(
    { month: picked.month, category_id: picked.category_id, keyword: picked.keyword },
    records
  );

  assert.strictEqual(JSON.stringify(records), snapshot, '入参数组与记录对象不应被修改');
  assert.strictEqual(records.length, TARGET_SIZE);
});
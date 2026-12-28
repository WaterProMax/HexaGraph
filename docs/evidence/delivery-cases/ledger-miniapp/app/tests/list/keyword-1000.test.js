'use strict';

// W5-09 1000 条记录关键词“咖啡”组合查找验收测试（F-06 / M5 / C6）
//
// 验收目标（对应 F-06）：
//   给定 12 个月共 1000 条记录、备注含“咖啡”，按关键词配合月份切换或分类筛选，
//   1 分钟内、不超过 5 次操作得到全部且仅匹配的记录。
//
// 覆盖：
//   1. keyword=“咖啡”单条件：返回集合与期望集合完全相等（无遗漏、无多余）；
//   2. 叠加单个月份筛选：仍无遗漏无多余（逐月覆盖 12 个月）；
//   3. 叠加分类筛选：仍精确（逐个分类覆盖）；
//   4. 统计完成定位所需的查询调用次数，断言 ≤5；
//   5. 断言单次查询耗时 <1000ms、整体耗时远小于 60s。
//
// “定位”的定义（统一口径）：
//   完成“得到全部且仅匹配的记录”所需的查询调用次数。关键词单条件一次调用即可
//   返回全集，因此定位预算按“关键词单条件查询”计数，断言 state.calls ≤ 5。
//   逐月/逐分类遍历仅用于验证“无遗漏无多余”，属于覆盖性验证，不计入定位预算，
//   其调用次数单独统计、不与定位预算混用。
//
// 数据来源：tests/fixtures/list-records.js 的 1000 条确定性数据。
// 业务入口：src/list/query.js 的 queryRecords（真实实现，不在此重写业务逻辑）。
//
// 仅使用 node:test + node:assert，不引入第三方依赖，不发起网络请求。

const test = require('node:test');
const assert = require('node:assert');
const path = require('node:path');

const FIXTURE_PATH = path.join(__dirname, '..', 'fixtures', 'list-records.js');
const fixture = require(FIXTURE_PATH);

const QUERY_PATH = path.join(__dirname, '..', '..', 'src', 'list', 'query.js');
const { queryRecords } = require(QUERY_PATH);

const {
  buildRecords,
  TOTAL_RECORDS,
  MONTHS,
  MONTH_COUNT,
  COFFEE_KEYWORD,
  COFFEE_COUNT,
  COFFEE_IDS,
  COFFEE_MONTHS,
  COFFEE_CATEGORY_IDS,
  COFFEE_BY_MONTH,
  COFFEE_BY_CATEGORY
} = fixture;

/** 单次查询耗时上限（毫秒） */
const SINGLE_QUERY_LIMIT_MS = 1000;

/** 整体耗时上限（毫秒）：远小于 60 秒 */
const TOTAL_TIME_LIMIT_MS = 60000;

/** 完成定位允许的最大查询调用次数（F-06：不超过 5 次操作） */
const MAX_QUERY_CALLS = 5;

/** 记录月份键 YYYY-MM */
function monthOf(record) {
  return record.date.slice(0, 7);
}

/** 取 id 列表 */
function ids(records) {
  return records.map((record) => record.id);
}

/** 升序去重 */
function uniqueSorted(values) {
  return Array.from(new Set(values)).sort();
}

/** 升序排序的 id 列表（用于集合相等断言，忽略顺序） */
function sortedIds(records) {
  return ids(records).slice().sort();
}

/**
 * 期望集合：由 fixture 数据独立派生（不依赖被测实现）。
 *
 * @param {(record: object) => boolean} predicate
 * @returns {string[]} 升序 id 列表
 */
function expectedIds(predicate) {
  return buildRecords()
    .filter(predicate)
    .map((record) => record.id)
    .sort();
}

/**
 * 带计数的查询包装：统计 queryRecords 的调用次数与单次耗时。
 *
 * @param {Array<object>} records 记录数组
 * @returns {{query: Function, state: {calls: number, durations: number[]}}}
 */
function createCountingQuery(records) {
  const state = { calls: 0, durations: [] };
  return {
    state,
    query(conditions) {
      const startedAt = process.hrtime.bigint();
      const result = queryRecords(conditions, records);
      const elapsedMs = Number(process.hrtime.bigint() - startedAt) / 1e6;
      state.calls += 1;
      state.durations.push(elapsedMs);
      return result;
    }
  };
}

// ------------------------------------------------------------ 前置：数据与入口

test('前置：fixture 提供 1000 条记录、12 个月，且“咖啡”记录数大于 0', () => {
  const records = buildRecords();
  assert.strictEqual(records.length, TOTAL_RECORDS);
  assert.strictEqual(TOTAL_RECORDS, 1000);
  assert.strictEqual(MONTH_COUNT, 12);
  assert.strictEqual(MONTHS.length, 12);
  assert.ok(COFFEE_COUNT > 0, '“咖啡”记录数应大于 0');
  assert.strictEqual(COFFEE_IDS.length, COFFEE_COUNT);
});

test('前置：queryRecords 是函数，且可用显式记录数组调用', () => {
  assert.strictEqual(typeof queryRecords, 'function');
  const records = buildRecords();
  const result = queryRecords({}, records);
  assert.ok(Array.isArray(result), '应返回数组');
  assert.strictEqual(result.length, TOTAL_RECORDS, '无条件时应返回全部 1000 条');
});

// ------------------------------------------------------------ (1) 关键词单条件

test('(1) keyword=“咖啡”单条件：返回集合与期望集合完全相等（无遗漏、无多余）', () => {
  const records = buildRecords();
  const result = queryRecords({ keyword: COFFEE_KEYWORD }, records);

  assert.ok(Array.isArray(result));
  assert.strictEqual(result.length, COFFEE_COUNT, '命中条数应等于期望条数');

  // 集合相等（忽略顺序）
  assert.deepStrictEqual(sortedIds(result), expectedIds((r) => r.note.indexOf(COFFEE_KEYWORD) !== -1));
  assert.deepStrictEqual(sortedIds(result), COFFEE_IDS.slice().sort());

  // 无遗漏：期望 id 全部出现
  const actualSet = new Set(ids(result));
  for (const id of COFFEE_IDS) {
    assert.ok(actualSet.has(id), '不应遗漏记录：' + id);
  }

  // 无多余：每条命中记录备注确实含关键词
  for (const record of result) {
    assert.ok(
      typeof record.note === 'string' && record.note.indexOf(COFFEE_KEYWORD) !== -1,
      '不应有多余记录：' + record.id + ' note=' + JSON.stringify(record.note)
    );
  }
});

test('(1) keyword=“咖啡”单条件：命中记录覆盖的月份与分类与期望一致', () => {
  const records = buildRecords();
  const result = queryRecords({ keyword: COFFEE_KEYWORD }, records);

  assert.deepStrictEqual(uniqueSorted(result.map(monthOf)), COFFEE_MONTHS);
  assert.deepStrictEqual(
    uniqueSorted(result.map((record) => record.category_id)),
    COFFEE_CATEGORY_IDS
  );
  assert.ok(COFFEE_MONTHS.length >= 2, '“咖啡”记录应分布在多个（≥2）月份');
  assert.ok(COFFEE_CATEGORY_IDS.length >= 2, '“咖啡”记录应分布在多个（≥2）分类');
});

// ------------------------------------------------------------ (2) 叠加月份筛选

test('(2) 叠加单个月份筛选：逐月覆盖 12 个月，均无遗漏无多余', () => {
  const records = buildRecords();
  let coveredMonths = 0;

  for (const month of MONTHS) {
    const result = queryRecords({ keyword: COFFEE_KEYWORD, month }, records);
    const expected = expectedIds(
      (r) => r.note.indexOf(COFFEE_KEYWORD) !== -1 && monthOf(r) === month
    );

    assert.deepStrictEqual(
      sortedIds(result),
      expected,
      '月份 ' + month + ' 的“咖啡”记录集合应与期望完全一致'
    );
    assert.strictEqual(
      result.length,
      COFFEE_BY_MONTH[month] || 0,
      '月份 ' + month + ' 的命中条数应与期望分布一致'
    );

    // 无多余：每条命中记录都属于该月且备注含关键词
    for (const record of result) {
      assert.strictEqual(monthOf(record), month, '不应混入其它月份记录：' + record.id);
      assert.ok(record.note.indexOf(COFFEE_KEYWORD) !== -1, '不应混入非关键词记录：' + record.id);
    }

    if (result.length > 0) coveredMonths += 1;
  }

  assert.strictEqual(coveredMonths, COFFEE_MONTHS.length, '有“咖啡”记录的月份数应与期望一致');
});

test('(2) 叠加单个月份筛选：各月命中条数之和等于关键词单条件命中总数', () => {
  const records = buildRecords();
  let sum = 0;
  for (const month of MONTHS) {
    sum += queryRecords({ keyword: COFFEE_KEYWORD, month }, records).length;
  }
  assert.strictEqual(sum, COFFEE_COUNT, '逐月命中条数之和应等于关键词命中总数（无遗漏无重复）');
});

test('(2) 叠加单个月份筛选：无“咖啡”记录的月份返回空数组', () => {
  const records = buildRecords();
  const emptyMonths = MONTHS.filter((month) => !COFFEE_BY_MONTH[month]);
  for (const month of emptyMonths) {
    assert.deepStrictEqual(
      queryRecords({ keyword: COFFEE_KEYWORD, month }, records),
      [],
      '月份 ' + month + ' 不应有命中'
    );
  }
});

// ------------------------------------------------------------ (3) 叠加分类筛选

test('(3) 叠加分类筛选：逐个分类覆盖，均无遗漏无多余', () => {
  const records = buildRecords();
  const allCategories = uniqueSorted(records.map((record) => record.category_id));
  assert.ok(allCategories.length >= 2, '样本应覆盖多个分类');

  for (const categoryId of allCategories) {
    const result = queryRecords({ keyword: COFFEE_KEYWORD, category_id: categoryId }, records);
    const expected = expectedIds(
      (r) => r.note.indexOf(COFFEE_KEYWORD) !== -1 && r.category_id === categoryId
    );

    assert.deepStrictEqual(
      sortedIds(result),
      expected,
      '分类 ' + categoryId + ' 的“咖啡”记录集合应与期望完全一致'
    );
    assert.strictEqual(
      result.length,
      COFFEE_BY_CATEGORY[categoryId] || 0,
      '分类 ' + categoryId + ' 的命中条数应与期望分布一致'
    );

    for (const record of result) {
      assert.strictEqual(record.category_id, categoryId, '不应混入其它分类记录：' + record.id);
      assert.ok(record.note.indexOf(COFFEE_KEYWORD) !== -1, '不应混入非关键词记录：' + record.id);
    }
  }
});

test('(3) 叠加分类筛选：各分类命中条数之和等于关键词单条件命中总数', () => {
  const records = buildRecords();
  const allCategories = uniqueSorted(records.map((record) => record.category_id));
  let sum = 0;
  for (const categoryId of allCategories) {
    sum += queryRecords({ keyword: COFFEE_KEYWORD, category_id: categoryId }, records).length;
  }
  assert.strictEqual(sum, COFFEE_COUNT, '逐分类命中条数之和应等于关键词命中总数（无遗漏无重复）');
});

test('(3) 叠加分类筛选：无“咖啡”记录的分类返回空数组', () => {
  const records = buildRecords();
  const allCategories = uniqueSorted(records.map((record) => record.category_id));
  const emptyCategories = allCategories.filter((id) => !COFFEE_BY_CATEGORY[id]);
  for (const categoryId of emptyCategories) {
    assert.deepStrictEqual(
      queryRecords({ keyword: COFFEE_KEYWORD, category_id: categoryId }, records),
      [],
      '分类 ' + categoryId + ' 不应有命中'
    );
  }
});

test('(3) 叠加月份 + 分类筛选：三者交集仍精确', () => {
  const records = buildRecords();
  for (const month of COFFEE_MONTHS) {
    const categories = uniqueSorted(
      records
        .filter((r) => monthOf(r) === month && r.note.indexOf(COFFEE_KEYWORD) !== -1)
        .map((r) => r.category_id)
    );
    for (const categoryId of categories) {
      const result = queryRecords(
        { keyword: COFFEE_KEYWORD, month, category_id: categoryId },
        records
      );
      const expected = expectedIds(
        (r) =>
          r.note.indexOf(COFFEE_KEYWORD) !== -1 &&
          monthOf(r) === month &&
          r.category_id === categoryId
      );
      assert.deepStrictEqual(
        sortedIds(result),
        expected,
        '月份 ' + month + ' + 分类 ' + categoryId + ' 的交集应与期望完全一致'
      );
    }
  }
});

// ------------------------------------------------------------ (4) 查询调用次数

test('(4) 定位全部“咖啡”记录：累计查询调用次数 ≤5', () => {
  const records = buildRecords();
  const { state, query } = createCountingQuery(records);

  // 操作 1：关键词“咖啡”一次定位全部命中记录
  const hits = query({ keyword: COFFEE_KEYWORD });
  assert.strictEqual(hits.length, COFFEE_COUNT);
  assert.deepStrictEqual(sortedIds(hits), COFFEE_IDS.slice().sort());

  // 操作 2：叠加月份切换（取第一个有命中的月份）
  const month = COFFEE_MONTHS[0];
  const byMonth = query({ keyword: COFFEE_KEYWORD, month });
  assert.deepStrictEqual(
    sortedIds(byMonth),
    expectedIds((r) => r.note.indexOf(COFFEE_KEYWORD) !== -1 && monthOf(r) === month)
  );

  // 操作 3：叠加分类筛选（取第一个有命中的分类）
  const categoryId = COFFEE_CATEGORY_IDS[0];
  const byCategory = query({ keyword: COFFEE_KEYWORD, category_id: categoryId });
  assert.deepStrictEqual(
    sortedIds(byCategory),
    expectedIds((r) => r.note.indexOf(COFFEE_KEYWORD) !== -1 && r.category_id === categoryId)
  );

  // 真实调用次数必须落在定位预算内
  assert.ok(
    state.calls <= MAX_QUERY_CALLS,
    '完成定位的查询调用次数应 ≤' + MAX_QUERY_CALLS + '，实际：' + state.calls
  );
});

test('(4) 单次查询即可定位：不依赖多次试探性查询', () => {
  const records = buildRecords();
  const { state, query } = createCountingQuery(records);

  const result = query({ keyword: COFFEE_KEYWORD });
  assert.strictEqual(state.calls, 1, '应一次查询即得到全部匹配记录');
  assert.ok(
    state.calls <= MAX_QUERY_CALLS,
    '定位调用次数应 ≤' + MAX_QUERY_CALLS + '，实际：' + state.calls
  );
  assert.strictEqual(result.length, COFFEE_COUNT);
  assert.deepStrictEqual(sortedIds(result), COFFEE_IDS.slice().sort());
});

test('(4) 逐月切换验证无遗漏（覆盖性验证，不计入定位预算）', () => {
  const records = buildRecords();
  const { state, query } = createCountingQuery(records);

  // 关键词一次拿到全集（这是“定位”，计入定位预算）
  const all = query({ keyword: COFFEE_KEYWORD });
  const locateCalls = state.calls;
  assert.ok(
    locateCalls <= MAX_QUERY_CALLS,
    '定位调用次数应 ≤' + MAX_QUERY_CALLS + '，实际：' + locateCalls
  );

  const collected = new Set(ids(all));

  // 逐月切换（12 次）仅用于验证无遗漏，属于覆盖性验证，不计入定位预算
  for (const month of MONTHS) {
    const monthly = query({ keyword: COFFEE_KEYWORD, month });
    for (const record of monthly) {
      assert.ok(collected.has(record.id), '逐月结果应是关键词结果的子集：' + record.id);
    }
  }

  // 覆盖性验证确实执行了 12 次月份查询（与定位预算分开统计）
  assert.strictEqual(state.calls - locateCalls, MONTH_COUNT, '逐月覆盖应执行 12 次月份查询');
});

// ------------------------------------------------------------ (5) 耗时

test('(5) 单次查询耗时 <1000ms，整体耗时远小于 60s', () => {
  const records = buildRecords();
  const { state, query } = createCountingQuery(records);

  const overallStart = process.hrtime.bigint();

  // 关键词单条件
  query({ keyword: COFFEE_KEYWORD });
  // 逐月叠加
  for (const month of MONTHS) {
    query({ keyword: COFFEE_KEYWORD, month });
  }
  // 逐分类叠加
  const allCategories = uniqueSorted(records.map((record) => record.category_id));
  for (const categoryId of allCategories) {
    query({ keyword: COFFEE_KEYWORD, category_id: categoryId });
  }

  const overallMs = Number(process.hrtime.bigint() - overallStart) / 1e6;

  assert.strictEqual(state.calls, 1 + MONTH_COUNT + allCategories.length);
  assert.strictEqual(state.durations.length, state.calls);

  for (let i = 0; i < state.durations.length; i += 1) {
    assert.ok(
      state.durations[i] < SINGLE_QUERY_LIMIT_MS,
      '第 ' + (i + 1) + ' 次查询耗时 ' + state.durations[i].toFixed(3) + 'ms 应 <' + SINGLE_QUERY_LIMIT_MS + 'ms'
    );
  }

  assert.ok(
    overallMs < TOTAL_TIME_LIMIT_MS,
    '整体耗时 ' + overallMs.toFixed(3) + 'ms 应远小于 ' + TOTAL_TIME_LIMIT_MS + 'ms'
  );
  // “远小于”：整体耗时不超过上限的 1/10
  assert.ok(
    overallMs < TOTAL_TIME_LIMIT_MS / 10,
    '整体耗时 ' + overallMs.toFixed(3) + 'ms 应远小于 ' + TOTAL_TIME_LIMIT_MS + 'ms（1/10 以内）'
  );
});

test('(5) 1000 条数据下关键词查询重复执行 20 次，每次均 <1000ms', () => {
  const records = buildRecords();
  const durations = [];
  for (let i = 0; i < 20; i += 1) {
    const startedAt = process.hrtime.bigint();
    const result = queryRecords({ keyword: COFFEE_KEYWORD }, records);
    durations.push(Number(process.hrtime.bigint() - startedAt) / 1e6);
    assert.strictEqual(result.length, COFFEE_COUNT);
  }
  for (const duration of durations) {
    assert.ok(duration < SINGLE_QUERY_LIMIT_MS, '单次查询耗时 ' + duration.toFixed(3) + 'ms 应 <1000ms');
  }
});

// ------------------------------------------------------------ 纯函数语义（不污染数据）

test('查询不修改 1000 条入参数据，且返回新数组', () => {
  const records = buildRecords();
  const snapshot = JSON.stringify(records);

  const result = queryRecords({ keyword: COFFEE_KEYWORD }, records);
  assert.notStrictEqual(result, records, '应返回新数组');
  assert.strictEqual(JSON.stringify(records), snapshot, '入参数据不应被修改');
  assert.strictEqual(records.length, TOTAL_RECORDS);
});
/**
 * 联调：查找链路（W8-05 / F-06 / N-02 / M5 / C6）
 *
 * 链路（全部走真实实现，不 mock 业务逻辑）：
 *   L1 夹具（W8-01：tests/e2e/fixtures.js 生成 12 个月共 1000 条记录）
 *     → 存储（M1：src/record-store.js#restoreRecords + src/storage/adapter.js 进程内回退存储）
 *       → 列表查询接口 C6（M5：src/list/query.js#queryRecords）
 *         → 月份切换数据源（src/list/availableMonths.js#listMonths）
 *         → 列表行视图（src/list/rowView.js#toRowView）
 *
 * 断言口径（完成定义）：
 *   1. 按月倒序返回：月份清单严格倒序；任一月份查询结果全部属于该月，且按日期倒序；
 *   2. 分类筛选只返回该分类：结果非空且每条记录的 category_id 都等于筛选值，
 *      并与直接扫描源数据得到的期望集合逐条比对（无遗漏、无多余）；
 *   3. 备注关键词“咖啡”返回全部且仅匹配的记录：与直接扫描源数据的期望集合逐条比对；
 *      与月份切换 / 分类筛选组合时同样逐条比对；
 *   4. 从开始查询到得到结果的操作次数不超过 5；
 *   5. 查询耗时小于 60000 毫秒（测试内自行计时并断言）。
 *
 * 说明：
 *   - 全程离线：存储走 src/storage/adapter.js 的进程内 Map 回退实现（Node 无 wx），
 *     不发起任何网络请求；
 *   - 期望集合由测试直接扫描源数据（夹具记录）独立计算，不复用被测模块的过滤逻辑；
 *   - 夹具字段为 amountCents / categoryId，写入存储前按 D1 记录模型映射为
 *     amount_cents / category_id（与 src/record.js 一致），保证走真实存储校验。
 */

import test from 'node:test';
import assert from 'node:assert';
import { createRequire } from 'node:module';

import * as fixtures from './fixtures.js';

const require = createRequire(import.meta.url);

const adapter = require('../../src/storage/adapter.js');
const recordStore = require('../../src/record-store.js');
const { queryRecords } = require('../../src/list/query.js');
const { listMonths } = require('../../src/list/availableMonths.js');
const { toRowView } = require('../../src/list/rowView.js');

/** 关键词（F-06 验收用） */
const KEYWORD = fixtures.COFFEE_KEYWORD;

/** 操作次数上限（F-06：不超过 5 次操作） */
const MAX_OPERATIONS = 5;

/** 查询耗时上限（F-06：1 分钟内） */
const MAX_DURATION_MS = 60000;

/** 夹具记录总数 / 月份数（F-06 验收前提） */
const RECORD_COUNT = fixtures.DEFAULT_RECORD_COUNT;
const MONTH_COUNT = fixtures.DEFAULT_MONTH_COUNT;

/**
 * 把夹具记录（amountCents / categoryId）映射为 D1 记录（amount_cents / category_id）。
 *
 * @param {Array<object>} records 夹具记录
 * @returns {Array<object>} D1 记录
 */
function toD1Records(records) {
  return records.map((record) => ({
    id: record.id,
    date: record.date,
    type: record.type,
    amount_cents: record.amountCents,
    category_id: record.categoryId,
    note: record.note,
  }));
}

/**
 * 清空真实存储（适配器在 Node 下使用进程内 Map）。
 *
 * @returns {Promise<void>}
 */
async function resetRealStorage() {
  await adapter.removeItem(recordStore.RECORDS_KEY);
}

/**
 * 把 1000 条夹具记录经真实存储接口（C2 restoreRecords）落盘。
 *
 * @param {Array<object>} d1Records D1 记录
 * @returns {Promise<void>}
 */
async function seedRealStorage(d1Records) {
  const result = await recordStore.restoreRecords(d1Records);
  assert.strictEqual(
    result.restored_count,
    d1Records.length,
    `夹具应整体落盘 ${d1Records.length} 条，实际 ${JSON.stringify(result)}`
  );
}

/**
 * 调用 C6 查询接口并归一为数组（兼容同步数组与 Promise）。
 *
 * @param {object} conditions 查询条件
 * @returns {Promise<Array<object>>}
 */
async function query(conditions) {
  const result = queryRecords(conditions);
  const list = result && typeof result.then === 'function' ? await result : result;
  assert.ok(Array.isArray(list), 'C6 查询应返回记录数组');
  return list;
}

/**
 * 按 id 排序，便于逐条比对（不改变被测结果本身的顺序语义）。
 *
 * @param {Array<object>} records
 * @returns {Array<object>}
 */
function sortById(records) {
  return records.slice().sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
}

/**
 * 断言两个记录集合逐条一致（无遗漏、无多余）。
 *
 * @param {Array<object>} actual 被测结果
 * @param {Array<object>} expected 期望集合
 * @param {string} label 断言标签
 */
function assertSameRecordSet(actual, expected, label) {
  const actualIds = sortById(actual).map((record) => record.id);
  const expectedIds = sortById(expected).map((record) => record.id);

  // 无遗漏：期望集合中的每条都在结果里
  const actualSet = new Set(actualIds);
  const missing = expectedIds.filter((id) => !actualSet.has(id));
  assert.deepStrictEqual(missing, [], `${label}：结果缺少记录 ${missing.join(', ')}`);

  // 无多余：结果中的每条都在期望集合里
  const expectedSet = new Set(expectedIds);
  const extra = actualIds.filter((id) => !expectedSet.has(id));
  assert.deepStrictEqual(extra, [], `${label}：结果多出记录 ${extra.join(', ')}`);

  // 逐条比对（含条数与顺序无关的集合一致性）
  assert.deepStrictEqual(actualIds, expectedIds, `${label}：结果集合应与期望集合完全一致`);
  assert.strictEqual(actual.length, expected.length, `${label}：结果条数应与期望一致`);
}

/**
 * 断言结果按日期倒序（同日期按 id 倒序）。
 *
 * @param {Array<object>} records
 * @param {string} label
 */
function assertDateDescending(records, label) {
  for (let i = 1; i < records.length; i += 1) {
    const prev = records[i - 1];
    const curr = records[i];
    if (prev.date === curr.date) {
      assert.ok(
        prev.id >= curr.id,
        `${label}：同日期应按 id 倒序，第 ${i} 条 ${prev.id} 与 ${curr.id} 顺序错误`
      );
    } else {
      assert.ok(
        prev.date > curr.date,
        `${label}：应按日期倒序，第 ${i} 条 ${prev.date} 不应排在 ${curr.date} 之前`
      );
    }
  }
}

/**
 * 期望集合：直接扫描源数据（夹具记录），独立于被测模块的过滤逻辑。
 *
 * @param {Array<object>} source 夹具记录
 * @param {{month?: string, categoryId?: string, keyword?: string}} conditions
 * @returns {Array<object>}
 */
function expectedFromSource(source, conditions) {
  const { month, categoryId, keyword } = conditions;
  return source.filter((record) => {
    if (month !== undefined && record.date.slice(0, 7) !== month) return false;
    if (categoryId !== undefined && record.categoryId !== categoryId) return false;
    if (keyword !== undefined && !(typeof record.note === 'string' && record.note.includes(keyword))) {
      return false;
    }
    return true;
  });
}

/** 夹具记录（可复现，固定种子） */
const SOURCE = fixtures.buildRecords();
const D1_RECORDS = toD1Records(SOURCE);

/** 源数据中出现的全部月份（倒序） */
const SOURCE_MONTHS = Array.from(new Set(SOURCE.map((record) => record.date.slice(0, 7)))).sort(
  (a, b) => (a < b ? 1 : a > b ? -1 : 0)
);

/** 源数据中出现的全部分类（按出现次数倒序，便于挑出有代表性的分类） */
const SOURCE_CATEGORY_IDS = (() => {
  const counts = new Map();
  for (const record of SOURCE) {
    counts.set(record.categoryId, (counts.get(record.categoryId) || 0) + 1);
  }
  return Array.from(counts.keys()).sort((a, b) => counts.get(b) - counts.get(a));
})();

test('前置：夹具为 12 个月共 1000 条记录，且经真实存储接口落盘成功', async () => {
  assert.strictEqual(SOURCE.length, RECORD_COUNT, '夹具应为 1000 条记录');
  assert.strictEqual(SOURCE_MONTHS.length, MONTH_COUNT, '夹具应覆盖 12 个月份');

  await resetRealStorage();
  await seedRealStorage(D1_RECORDS);

  const stored = await recordStore.queryRecords({});
  assert.strictEqual(stored.success, true, '存储查询应成功');
  assert.strictEqual(stored.records.length, RECORD_COUNT, '存储中应有 1000 条记录');

  // 源数据中确实存在“咖啡”记录，且分布在多个月份
  const coffee = expectedFromSource(SOURCE, { keyword: KEYWORD });
  assert.ok(coffee.length > 0, '源数据应存在备注含“咖啡”的记录');
  assert.ok(
    new Set(coffee.map((record) => record.date.slice(0, 7))).size >= 2,
    '“咖啡”记录应分布在不少于 2 个月份'
  );

  await resetRealStorage();
});

test('月份切换：月份清单严格倒序，且每个月份查询结果全部属于该月并按日期倒序', async () => {
  await resetRealStorage();
  await seedRealStorage(D1_RECORDS);

  const all = await query({});
  assert.strictEqual(all.length, RECORD_COUNT, '无条件查询应返回全部 1000 条记录');

  // 月份清单来自真实记录，且严格倒序（最新在前）
  const months = listMonths(all);
  assert.deepStrictEqual(months, SOURCE_MONTHS, '月份清单应与源数据月份集合一致且倒序');
  assert.strictEqual(months.length, MONTH_COUNT, '月份清单应恰好 12 个月');
  for (let i = 1; i < months.length; i += 1) {
    assert.ok(months[i - 1] > months[i], `月份清单应严格倒序：${months[i - 1]} 应晚于 ${months[i]}`);
  }

  // 逐月切换：结果全部属于该月，且与源数据期望集合逐条一致
  let total = 0;
  for (const month of months) {
    const result = await query({ month });
    assert.ok(result.length > 0, `月份 ${month} 应有记录`);
    for (const record of result) {
      assert.strictEqual(
        record.date.slice(0, 7),
        month,
        `月份 ${month} 的结果不应包含 ${record.id}（${record.date}）`
      );
    }
    assertDateDescending(result, `月份 ${month}`);
    assertSameRecordSet(result, expectedFromSource(SOURCE, { month }), `月份 ${month}`);
    total += result.length;
  }
  assert.strictEqual(total, RECORD_COUNT, '各月份结果之和应等于全部记录数（无遗漏无重复）');

  await resetRealStorage();
});

test('分类筛选：结果全部属于该分类，且与源数据期望集合逐条一致', async () => {
  await resetRealStorage();
  await seedRealStorage(D1_RECORDS);

  assert.ok(SOURCE_CATEGORY_IDS.length >= 2, '源数据应覆盖多个分类');

  for (const categoryId of SOURCE_CATEGORY_IDS) {
    const result = await query({ category_id: categoryId });
    assert.ok(result.length > 0, `分类 ${categoryId} 应有记录`);
    for (const record of result) {
      assert.strictEqual(
        record.category_id,
        categoryId,
        `分类筛选 ${categoryId} 的结果不应包含 ${record.id}（${record.category_id}）`
      );
    }
    assertDateDescending(result, `分类 ${categoryId}`);
    assertSameRecordSet(result, expectedFromSource(SOURCE, { categoryId }), `分类 ${categoryId}`);
  }

  // 不存在的分类：返回空数组且不抛错
  const none = await query({ category_id: 'no_such_category' });
  assert.deepStrictEqual(none, [], '不存在的分类应返回空数组');

  await resetRealStorage();
});

test('关键词“咖啡”：返回全部且仅匹配的记录，与源数据期望集合逐条一致', async () => {
  await resetRealStorage();
  await seedRealStorage(D1_RECORDS);

  const expected = expectedFromSource(SOURCE, { keyword: KEYWORD });
  const result = await query({ keyword: KEYWORD });

  // 每条结果备注都含“咖啡”
  for (const record of result) {
    assert.strictEqual(typeof record.note, 'string', `结果 ${record.id} 的备注应为字符串`);
    assert.ok(record.note.includes(KEYWORD), `结果 ${record.id} 的备注应含“咖啡”：${record.note}`);
  }

  // 与直接扫描源数据的期望集合逐条比对：无遗漏、无多余
  assertSameRecordSet(result, expected, '关键词“咖啡”');
  assertDateDescending(result, '关键词“咖啡”');

  // 结果确实少于全部记录（说明关键词真的起了过滤作用，不是恒真断言）
  assert.ok(result.length < RECORD_COUNT, '关键词结果应少于全部记录');
  assert.ok(result.length > 0, '关键词结果不应为空');

  await resetRealStorage();
});

test('关键词“咖啡”配合月份切换：每月结果与源数据期望集合逐条一致', async () => {
  await resetRealStorage();
  await seedRealStorage(D1_RECORDS);

  let total = 0;
  for (const month of SOURCE_MONTHS) {
    const expected = expectedFromSource(SOURCE, { month, keyword: KEYWORD });
    const result = await query({ month, keyword: KEYWORD });

    for (const record of result) {
      assert.strictEqual(record.date.slice(0, 7), month, `月份 ${month} 的结果不应跨月`);
      assert.ok(record.note.includes(KEYWORD), `月份 ${month} 的结果备注应含“咖啡”`);
    }
    assertSameRecordSet(result, expected, `月份 ${month} + 关键词“咖啡”`);
    assertDateDescending(result, `月份 ${month} + 关键词“咖啡”`);
    total += result.length;
  }

  // 各月“咖啡”结果之和等于全量“咖啡”结果（无遗漏无重复）
  const allCoffee = await query({ keyword: KEYWORD });
  assert.strictEqual(total, allCoffee.length, '各月“咖啡”结果之和应等于全量“咖啡”结果');

  await resetRealStorage();
});

test('关键词“咖啡”配合分类筛选：结果与源数据期望集合逐条一致', async () => {
  await resetRealStorage();
  await seedRealStorage(D1_RECORDS);

  let total = 0;
  for (const categoryId of SOURCE_CATEGORY_IDS) {
    const expected = expectedFromSource(SOURCE, { categoryId, keyword: KEYWORD });
    const result = await query({ category_id: categoryId, keyword: KEYWORD });

    for (const record of result) {
      assert.strictEqual(record.category_id, categoryId, `分类 ${categoryId} 的结果不应跨分类`);
      assert.ok(record.note.includes(KEYWORD), `分类 ${categoryId} 的结果备注应含“咖啡”`);
    }
    assertSameRecordSet(result, expected, `分类 ${categoryId} + 关键词“咖啡”`);
    total += result.length;
  }

  const allCoffee = await query({ keyword: KEYWORD });
  assert.strictEqual(total, allCoffee.length, '各分类“咖啡”结果之和应等于全量“咖啡”结果');

  await resetRealStorage();
});

test('F-06 验收：不超过 5 次操作、60 秒内得到全部且仅匹配的“咖啡”记录', async () => {
  await resetRealStorage();
  await seedRealStorage(D1_RECORDS);

  const expected = expectedFromSource(SOURCE, { keyword: KEYWORD });

  // 操作计数：每次调用 C6 查询接口算 1 次操作（月份切换 / 分类筛选 / 关键词输入各算一次）
  let operations = 0;
  const startedAt = Date.now();

  // 操作 1：打开列表，读取可选月份（月份切换控件的数据源）
  const all = await query({});
  operations += 1;
  const months = listMonths(all);
  assert.strictEqual(months.length, MONTH_COUNT, '月份切换控件应有 12 个月可选');

  // 操作 2：切到最新月份
  const latestMonth = months[0];
  const latestList = await query({ month: latestMonth });
  operations += 1;
  assert.ok(latestList.length > 0, `最新月份 ${latestMonth} 应有记录`);

  // 操作 3：输入关键词“咖啡”，得到全部且仅匹配的记录
  const coffee = await query({ keyword: KEYWORD });
  operations += 1;

  // 操作 4：切到另一个月份并保留关键词（月份切换 + 关键词组合）
  const otherMonth = months[months.length - 1];
  const coffeeInOtherMonth = await query({ month: otherMonth, keyword: KEYWORD });
  operations += 1;

  // 操作 5：按分类筛选并保留关键词
  const categoryId = SOURCE_CATEGORY_IDS[0];
  const coffeeInCategory = await query({ category_id: categoryId, keyword: KEYWORD });
  operations += 1;

  const elapsedMs = Date.now() - startedAt;

  // 操作次数不超过 5
  assert.ok(
    operations <= MAX_OPERATIONS,
    `从开始查询到得到结果的操作次数应不超过 ${MAX_OPERATIONS}，实际 ${operations}`
  );

  // 耗时小于 60 秒
  assert.ok(
    elapsedMs < MAX_DURATION_MS,
    `查询耗时应小于 ${MAX_DURATION_MS} 毫秒，实际 ${elapsedMs} 毫秒`
  );

  // 结果正确性：全部且仅匹配（逐条比对源数据期望集合）
  assertSameRecordSet(coffee, expected, 'F-06 关键词“咖啡”');
  assertSameRecordSet(
    coffeeInOtherMonth,
    expectedFromSource(SOURCE, { month: otherMonth, keyword: KEYWORD }),
    `F-06 月份 ${otherMonth} + 关键词“咖啡”`
  );
  assertSameRecordSet(
    coffeeInCategory,
    expectedFromSource(SOURCE, { categoryId, keyword: KEYWORD }),
    `F-06 分类 ${categoryId} + 关键词“咖啡”`
  );

  // 列表行视图可正常渲染“咖啡”结果（金额带符号、备注原样透出）
  for (const record of coffee) {
    const row = toRowView(record, record.category_id);
    assert.strictEqual(row.id, record.id, '列表行应保留记录编号');
    assert.strictEqual(row.note, record.note, '列表行备注应原样透出');
    assert.ok(
      row.amountText.startsWith('\u2212') || row.amountText.startsWith('+'),
      `列表行金额应带收支符号：${row.amountText}`
    );
  }

  await resetRealStorage();
});

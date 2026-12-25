'use strict';

// W5-08 测试数据生成器自检（F-06 / N-02 / M5）
//
// 覆盖：
//   1. 生成记录总数为 1000；
//   2. 覆盖 12 个不同月份，且为连续 12 个月；
//   3. 每条记录字段符合 D1 记录模型（走真实 createRecord 校验）；
//   4. 备注含“咖啡”的记录数与导出常量一致，且分布在不少于 2 个月份、多个分类；
//   5. 两次生成结果完全相同（确定性，无随机源）；
//   6. 期望命中集合常量与真实数据一致（用真实 searchByKeyword 交叉验证）。
//
// 仅使用 node:test + node:assert，不引入第三方依赖，不发起网络请求。

const test = require('node:test');
const assert = require('node:assert');
const path = require('node:path');

const FIXTURE_PATH = path.join(__dirname, '..', 'fixtures', 'list-records.js');
const fixture = require(FIXTURE_PATH);

const { createRecord } = require('../../src/record.js');
const { searchByKeyword } = require('../../src/list/searchKeyword.js');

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

/** 取记录月份键 YYYY-MM */
function monthOf(record) {
  return record.date.slice(0, 7);
}

/** 去重并升序 */
function uniqueSorted(values) {
  return Array.from(new Set(values)).sort();
}

// ------------------------------------------------------------ 导出接口

test('导出 buildRecords 函数与期望常量', () => {
  assert.strictEqual(typeof buildRecords, 'function');
  assert.strictEqual(typeof TOTAL_RECORDS, 'number');
  assert.strictEqual(typeof COFFEE_COUNT, 'number');
  assert.ok(Array.isArray(MONTHS));
  assert.ok(Array.isArray(COFFEE_IDS));
  assert.ok(Array.isArray(COFFEE_MONTHS));
  assert.ok(Array.isArray(COFFEE_CATEGORY_IDS));
  assert.strictEqual(typeof COFFEE_BY_MONTH, 'object');
  assert.strictEqual(typeof COFFEE_BY_CATEGORY, 'object');
});

test('buildRecords() 返回数组', () => {
  const records = buildRecords();
  assert.ok(Array.isArray(records));
});

// ------------------------------------------------------------ 总数

test('生成记录总数为 1000', () => {
  const records = buildRecords();
  assert.strictEqual(records.length, 1000);
  assert.strictEqual(TOTAL_RECORDS, 1000);
  assert.strictEqual(records.length, TOTAL_RECORDS);
});

test('记录 id 唯一', () => {
  const records = buildRecords();
  const ids = records.map((record) => record.id);
  assert.strictEqual(new Set(ids).size, ids.length, 'id 不应重复');
});

// ------------------------------------------------------------ 月份覆盖

test('覆盖 12 个不同月份', () => {
  const records = buildRecords();
  const months = uniqueSorted(records.map(monthOf));
  assert.strictEqual(months.length, 12);
  assert.strictEqual(MONTH_COUNT, 12);
  assert.strictEqual(MONTHS.length, 12);
});

test('覆盖的月份为连续 12 个月且与 MONTHS 常量一致', () => {
  const records = buildRecords();
  const months = uniqueSorted(records.map(monthOf));
  assert.deepStrictEqual(months, MONTHS.slice().sort());

  // 连续性：相邻月份差 1（跨年时 12 → 1）
  for (let i = 1; i < months.length; i += 1) {
    const prev = months[i - 1];
    const curr = months[i];
    const prevYear = Number(prev.slice(0, 4));
    const prevMonth = Number(prev.slice(5, 7));
    const currYear = Number(curr.slice(0, 4));
    const currMonth = Number(curr.slice(5, 7));
    const expectedYear = prevMonth === 12 ? prevYear + 1 : prevYear;
    const expectedMonth = prevMonth === 12 ? 1 : prevMonth + 1;
    assert.strictEqual(currYear, expectedYear, '月份应连续：' + prev + ' → ' + curr);
    assert.strictEqual(currMonth, expectedMonth, '月份应连续：' + prev + ' → ' + curr);
  }
});

test('每个月都有记录', () => {
  const records = buildRecords();
  const counts = {};
  for (const record of records) {
    const key = monthOf(record);
    counts[key] = (counts[key] || 0) + 1;
  }
  for (const month of MONTHS) {
    assert.ok(counts[month] > 0, '月份 ' + month + ' 应有记录');
  }
  const sum = Object.keys(counts).reduce((acc, key) => acc + counts[key], 0);
  assert.strictEqual(sum, 1000);
});

// ------------------------------------------------------------ D1 字段

test('每条记录字段符合 D1 记录模型', () => {
  const records = buildRecords();
  for (const record of records) {
    const validated = createRecord(record);
    assert.ok(validated.record, '记录应通过 D1 校验：' + JSON.stringify(record));
    assert.deepStrictEqual(
      Object.keys(validated.record).sort(),
      ['amount_cents', 'category_id', 'date', 'id', 'note', 'type'],
      '字段集合应为 D1 六字段'
    );
    assert.strictEqual(validated.record.id, record.id);
    assert.strictEqual(validated.record.date, record.date);
    assert.strictEqual(validated.record.type, record.type);
    assert.strictEqual(validated.record.amount_cents, record.amount_cents);
    assert.strictEqual(validated.record.category_id, record.category_id);
    assert.strictEqual(validated.record.note, record.note);
  }
});

test('记录日期落在其所属月份内且为真实日历日期', () => {
  const records = buildRecords();
  for (const record of records) {
    assert.match(record.date, /^\d{4}-\d{2}-\d{2}$/);
    assert.ok(MONTHS.indexOf(monthOf(record)) !== -1, '日期月份应在 12 个月之内');
    const day = Number(record.date.slice(8, 10));
    assert.ok(day >= 1 && day <= 31, '日期应在 1~31 之间');
  }
});

test('收支类型与分类归属一致', () => {
  const records = buildRecords();
  for (const record of records) {
    assert.ok(record.type === 'expense' || record.type === 'income');
    if (record.type === 'expense') {
      assert.ok(record.category_id.indexOf('expense_') === 0, '支出记录应使用支出分类');
    } else {
      assert.ok(record.category_id.indexOf('income_') === 0, '收入记录应使用收入分类');
    }
  }
});

// ------------------------------------------------------------ “咖啡”命中集合

test('备注含“咖啡”的记录数与期望常量一致', () => {
  const records = buildRecords();
  const hits = records.filter((record) => record.note.indexOf(COFFEE_KEYWORD) !== -1);
  assert.strictEqual(hits.length, COFFEE_COUNT);
  assert.ok(COFFEE_COUNT > 0, '“咖啡”记录数应大于 0');
  assert.strictEqual(COFFEE_IDS.length, COFFEE_COUNT);
});

test('期望命中 id 集合与真实数据一致', () => {
  const records = buildRecords();
  const actualIds = records
    .filter((record) => record.note.indexOf(COFFEE_KEYWORD) !== -1)
    .map((record) => record.id);
  assert.deepStrictEqual(actualIds, COFFEE_IDS);
});

test('真实 searchByKeyword 命中的记录与期望常量一致', () => {
  const records = buildRecords();
  const hits = searchByKeyword(records, COFFEE_KEYWORD);
  assert.strictEqual(hits.length, COFFEE_COUNT);
  assert.deepStrictEqual(
    hits.map((record) => record.id),
    COFFEE_IDS
  );
});

test('“咖啡”记录分布在不少于 2 个月份', () => {
  const records = buildRecords();
  const hits = records.filter((record) => record.note.indexOf(COFFEE_KEYWORD) !== -1);
  const months = uniqueSorted(hits.map(monthOf));
  assert.ok(months.length >= 2, '“咖啡”记录应分布在不少于 2 个月份，实际：' + months.length);
  assert.deepStrictEqual(months, COFFEE_MONTHS);
});

test('“咖啡”记录分布在多个分类', () => {
  const records = buildRecords();
  const hits = records.filter((record) => record.note.indexOf(COFFEE_KEYWORD) !== -1);
  const categories = uniqueSorted(hits.map((record) => record.category_id));
  assert.ok(categories.length >= 2, '“咖啡”记录应分布在多个分类，实际：' + categories.length);
  assert.deepStrictEqual(categories, COFFEE_CATEGORY_IDS);
});

test('“咖啡”记录的月份分布常量与真实数据一致', () => {
  const records = buildRecords();
  const hits = records.filter((record) => record.note.indexOf(COFFEE_KEYWORD) !== -1);
  const byMonth = {};
  for (const record of hits) {
    const key = monthOf(record);
    byMonth[key] = (byMonth[key] || 0) + 1;
  }
  assert.deepStrictEqual(byMonth, COFFEE_BY_MONTH);
  const sum = Object.keys(COFFEE_BY_MONTH).reduce((acc, key) => acc + COFFEE_BY_MONTH[key], 0);
  assert.strictEqual(sum, COFFEE_COUNT);
});

test('“咖啡”记录的分类分布常量与真实数据一致', () => {
  const records = buildRecords();
  const hits = records.filter((record) => record.note.indexOf(COFFEE_KEYWORD) !== -1);
  const byCategory = {};
  for (const record of hits) {
    byCategory[record.category_id] = (byCategory[record.category_id] || 0) + 1;
  }
  assert.deepStrictEqual(byCategory, COFFEE_BY_CATEGORY);
  const sum = Object.keys(COFFEE_BY_CATEGORY).reduce(
    (acc, key) => acc + COFFEE_BY_CATEGORY[key],
    0
  );
  assert.strictEqual(sum, COFFEE_COUNT);
});

test('不含“咖啡”的记录备注确实不含关键词', () => {
  const records = buildRecords();
  const others = records.filter((record) => COFFEE_IDS.indexOf(record.id) === -1);
  assert.strictEqual(others.length, TOTAL_RECORDS - COFFEE_COUNT);
  for (const record of others) {
    assert.strictEqual(
      record.note.indexOf(COFFEE_KEYWORD),
      -1,
      '非命中记录不应含关键词：' + record.id
    );
  }
});

// ------------------------------------------------------------ 确定性

test('两次生成结果完全相同', () => {
  const first = buildRecords();
  const second = buildRecords();
  assert.deepStrictEqual(second, first);
  assert.strictEqual(JSON.stringify(second), JSON.stringify(first));
});

test('两次生成返回不同数组与不同对象（不共享引用）', () => {
  const first = buildRecords();
  const second = buildRecords();
  assert.notStrictEqual(second, first);
  assert.notStrictEqual(second[0], first[0]);
});

test('修改一次生成结果不影响下一次生成', () => {
  const first = buildRecords();
  first[0].note = '被修改';
  first[0].amount_cents = 1;
  first.length = 0;

  const second = buildRecords();
  assert.strictEqual(second.length, 1000);
  assert.notStrictEqual(second[0].note, '被修改');
  assert.notStrictEqual(second[0].amount_cents, 1);
});

test('生成过程不依赖 Math.random 与 Date.now', () => {
  const originalRandom = Math.random;
  const originalNow = Date.now;
  let randomCalls = 0;
  let nowCalls = 0;
  Math.random = () => {
    randomCalls += 1;
    return 0.5;
  };
  Date.now = () => {
    nowCalls += 1;
    return 0;
  };
  try {
    const records = buildRecords();
    assert.strictEqual(records.length, 1000);
    assert.strictEqual(randomCalls, 0, '不应调用 Math.random');
    assert.strictEqual(nowCalls, 0, '不应调用 Date.now');
  } finally {
    Math.random = originalRandom;
    Date.now = originalNow;
  }
});
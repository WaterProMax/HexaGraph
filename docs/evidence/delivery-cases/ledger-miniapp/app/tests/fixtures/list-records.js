'use strict';

/**
 * 列表页测试数据生成器（W5-08 / F-06 / N-02 / M5）。
 *
 * 目标：为列表查询、筛选、搜索、汇总等用例提供一份**确定性**的大样本数据：
 *   - 连续 12 个月（2024-01 ~ 2024-12），共 1000 条记录；
 *   - 字段严格符合 D1 记录模型（id / date / type / amount_cents / category_id / note）；
 *   - 备注含“咖啡”的记录数量固定，且分布在多个月份、多个分类；
 *   - 固定种子、纯函数式生成：同一进程内多次调用、跨进程调用结果完全一致，
 *     不使用 Math.random / Date.now / 随机 UUID。
 *
 * 导出：
 *   buildRecords()             → Array<object>  1000 条记录（每次返回新数组与新对象）
 *   TOTAL_RECORDS              → 1000
 *   MONTHS                     → ['2024-01', ..., '2024-12']
 *   MONTH_COUNT                → 12
 *   COFFEE_KEYWORD             → '咖啡'
 *   COFFEE_COUNT               → 备注含“咖啡”的记录条数
 *   COFFEE_IDS                 → 备注含“咖啡”的记录 id（按生成顺序）
 *   COFFEE_MONTHS              → 备注含“咖啡”的记录覆盖的月份（升序去重）
 *   COFFEE_CATEGORY_IDS        → 备注含“咖啡”的记录覆盖的分类（升序去重）
 *   COFFEE_BY_MONTH            → { 'YYYY-MM': 条数 }
 *   COFFEE_BY_CATEGORY         → { category_id: 条数 }
 *   COFFEE_BY_MONTH_CATEGORY   → { 'YYYY-MM': { category_id: 条数 } }
 *   SEED                       → 固定种子
 *
 * 说明：本文件只生成数据，不实现任何业务逻辑，也不读写存储。
 */

const { createRecord } = require('../../src/record.js');

/** 固定种子（仅用于文档化“确定性”，生成过程本身是纯算术） */
const SEED = 20240101;

/** 记录总数 */
const TOTAL_RECORDS = 1000;

/** 覆盖的连续 12 个月 */
const MONTHS = [
  '2024-01',
  '2024-02',
  '2024-03',
  '2024-04',
  '2024-05',
  '2024-06',
  '2024-07',
  '2024-08',
  '2024-09',
  '2024-10',
  '2024-11',
  '2024-12'
];

/** 月份数量 */
const MONTH_COUNT = MONTHS.length;

/** 备注关键词 */
const COFFEE_KEYWORD = '咖啡';

/** 支出分类（与 D2 配置一致，id 以 expense_ 开头） */
const EXPENSE_CATEGORY_IDS = [
  'expense_food',
  'expense_transport',
  'expense_shopping',
  'expense_housing',
  'expense_entertainment',
  'expense_medical',
  'expense_education',
  'expense_communication',
  'expense_other'
];

/** 收入分类（与 D2 配置一致，id 以 income_ 开头） */
const INCOME_CATEGORY_IDS = [
  'income_salary',
  'income_bonus',
  'income_investment',
  'income_parttime',
  'income_other'
];

/** 含“咖啡”的备注模板（均包含关键词“咖啡”） */
const COFFEE_NOTES = [
  '早上咖啡',
  '下午咖啡续杯',
  '咖啡豆',
  '咖啡和蛋糕',
  '加班咖啡'
];

/** 不含“咖啡”的备注模板 */
const PLAIN_NOTES = [
  '',
  '午饭',
  '地铁通勤',
  '超市采购',
  '房租',
  '看电影',
  '买药',
  '网课',
  '话费充值',
  '打车回家',
  '朋友聚餐',
  '水电费'
];

/**
 * 确定性伪随机序列：基于线性同余生成器（LCG），种子固定。
 * 只用于在生成过程中打散分布，不引入任何外部随机源。
 *
 * @param {number} seed 初始种子
 * @returns {() => number} 返回 [0, 1) 的确定性序列
 */
function createSequence(seed) {
  let state = seed >>> 0;
  return function next() {
    // 数值参数取自 Numerical Recipes 的常用 LCG 常量
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return state / 4294967296;
  };
}

/**
 * 取某年某月的天数（2024 为闰年，2 月 29 天）。
 *
 * @param {number} year
 * @param {number} month 1-12
 * @returns {number}
 */
function daysInMonth(year, month) {
  return new Date(Date.UTC(year, month, 0)).getUTCDate();
}

/**
 * 两位补零。
 *
 * @param {number} value
 * @returns {string}
 */
function pad2(value) {
  return value < 10 ? '0' + value : String(value);
}

/**
 * 生成一条记录（走真实记录模型校验，保证字段符合 D1）。
 *
 * @param {object} spec 记录规格
 * @returns {object} 规范化后的记录
 */
function makeRecord(spec) {
  const created = createRecord(spec);
  if (!created.record) {
    throw new Error(
      'fixture 记录不符合 D1 模型：' + created.error + ' @ ' + created.field
    );
  }
  return created.record;
}

/**
 * 生成 1000 条确定性记录。
 *
 * 生成规则（纯算术，无随机源）：
 *   - 第 i 条记录（i 从 0 开始）落在月份 MONTHS[i % 12]，因此 12 个月各 83~84 条；
 *   - 日期在当月内按 i 递增轮转，保证同月内日期分散；
 *   - 每 10 条中有 1 条（i % 10 === 0）备注含“咖啡”，共 100 条；
 *     这些记录按 i 轮转分布到 12 个月与多个分类；
 *   - 其余记录备注取自不含“咖啡”的模板；
 *   - 金额为确定性正整数（分），收入/支出按 i 轮转。
 *
 * @returns {Array<object>} 1000 条记录（新数组、新对象）
 */
function buildRecords() {
  const next = createSequence(SEED);
  const records = [];

  for (let i = 0; i < TOTAL_RECORDS; i += 1) {
    const monthIndex = i % MONTH_COUNT;
    const monthKey = MONTHS[monthIndex];
    const year = Number(monthKey.slice(0, 4));
    const month = Number(monthKey.slice(5, 7));
    const maxDay = daysInMonth(year, month);
    // 同月内日期轮转：第 k 条同月记录落在第 (k % maxDay) + 1 天
    const day = (Math.floor(i / MONTH_COUNT) % maxDay) + 1;
    const date = monthKey + '-' + pad2(day);

    const isCoffee = i % 10 === 0;
    const isIncome = i % 7 === 3;

    const categoryId = isIncome
      ? INCOME_CATEGORY_IDS[i % INCOME_CATEGORY_IDS.length]
      : EXPENSE_CATEGORY_IDS[i % EXPENSE_CATEGORY_IDS.length];

    const note = isCoffee
      ? COFFEE_NOTES[i % COFFEE_NOTES.length]
      : PLAIN_NOTES[i % PLAIN_NOTES.length];

    // 金额：确定性正整数（分），支出 100~100000，收入 100000~1000000
    const jitter = Math.floor(next() * 1000);
    const amountCents = isIncome
      ? 100000 + (i % 900) * 1000 + jitter
      : 100 + (i % 999) * 100 + jitter;

    records.push(
      makeRecord({
        id: 'rec-' + pad4(i + 1),
        date,
        type: isIncome ? 'income' : 'expense',
        amount_cents: amountCents,
        category_id: categoryId,
        note
      })
    );
  }

  return records;
}

/**
 * 四位补零（记录 id 用）。
 *
 * @param {number} value
 * @returns {string}
 */
function pad4(value) {
  let text = String(value);
  while (text.length < 4) text = '0' + text;
  return text;
}

/**
 * 判断记录备注是否含关键词“咖啡”。
 *
 * @param {object} record
 * @returns {boolean}
 */
function hasCoffeeNote(record) {
  return (
    record !== null &&
    typeof record === 'object' &&
    typeof record.note === 'string' &&
    record.note.indexOf(COFFEE_KEYWORD) !== -1
  );
}

/** 期望命中集合：备注含“咖啡”的记录（由同一生成器派生，保证与数据一致） */
const COFFEE_RECORDS = buildRecords().filter(hasCoffeeNote);

/** 期望命中条数 */
const COFFEE_COUNT = COFFEE_RECORDS.length;

/** 期望命中记录的 id（按生成顺序） */
const COFFEE_IDS = COFFEE_RECORDS.map((record) => record.id);

/** 期望命中记录覆盖的月份（升序去重） */
const COFFEE_MONTHS = Array.from(
  new Set(COFFEE_RECORDS.map((record) => record.date.slice(0, 7)))
).sort();

/** 期望命中记录覆盖的分类（升序去重） */
const COFFEE_CATEGORY_IDS = Array.from(
  new Set(COFFEE_RECORDS.map((record) => record.category_id))
).sort();

/** 期望命中记录按月份的条数分布 */
const COFFEE_BY_MONTH = COFFEE_RECORDS.reduce((acc, record) => {
  const key = record.date.slice(0, 7);
  acc[key] = (acc[key] || 0) + 1;
  return acc;
}, {});

/** 期望命中记录按分类的条数分布 */
const COFFEE_BY_CATEGORY = COFFEE_RECORDS.reduce((acc, record) => {
  acc[record.category_id] = (acc[record.category_id] || 0) + 1;
  return acc;
}, {});

/** 期望命中记录按“月份 → 分类”的条数分布 */
const COFFEE_BY_MONTH_CATEGORY = COFFEE_RECORDS.reduce((acc, record) => {
  const monthKey = record.date.slice(0, 7);
  if (!acc[monthKey]) acc[monthKey] = {};
  acc[monthKey][record.category_id] = (acc[monthKey][record.category_id] || 0) + 1;
  return acc;
}, {});

module.exports = {
  SEED,
  TOTAL_RECORDS,
  MONTHS,
  MONTH_COUNT,
  COFFEE_KEYWORD,
  COFFEE_COUNT,
  COFFEE_IDS,
  COFFEE_MONTHS,
  COFFEE_CATEGORY_IDS,
  COFFEE_BY_MONTH,
  COFFEE_BY_CATEGORY,
  COFFEE_BY_MONTH_CATEGORY,
  EXPENSE_CATEGORY_IDS,
  INCOME_CATEGORY_IDS,
  buildRecords,
  hasCoffeeNote
};
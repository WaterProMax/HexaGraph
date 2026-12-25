'use strict';

const test = require('node:test');
const assert = require('node:assert');

const { queryRecords } = require('../../src/list/query.js');
const adapter = require('../../src/storage/adapter.js');

/** 构造一条最小记录 */
function rec(id, date, extra) {
  return Object.assign(
    { id, date, type: 'expense', amount_cents: 100, category_id: 'food', note: '' },
    extra
  );
}

/** 取出 id 序列，便于断言顺序 */
function ids(records) {
  return records.map((r) => r.id);
}

/** 覆盖多月份、多分类、多关键词的样本数据 */
function sample() {
  return [
    rec('a1', '2024-05-01', { category_id: 'food', note: '早餐 咖啡' }),
    rec('a2', '2024-05-20', { category_id: 'food', note: '午餐 咖啡' }),
    rec('a3', '2024-05-31', { category_id: 'food', note: '晚餐' }),
    rec('b1', '2024-05-10', { category_id: 'transport', note: '地铁 咖啡' }),
    rec('b2', '2024-05-25', { category_id: 'transport', note: '打车' }),
    rec('c1', '2024-06-02', { category_id: 'food', note: '咖啡 续杯' }),
    rec('c2', '2024-06-18', { category_id: 'transport', note: '公交' }),
    rec('d1', '2024-04-30', { category_id: 'food', note: '咖啡 豆' })
  ];
}

/** 全部记录按日期倒序（同日期按 id 倒序）的期望 id 序列 */
const ALL_DESC = ['c2', 'c1', 'a3', 'b2', 'a2', 'b1', 'a1', 'd1'];

test('导出 queryRecords 函数', () => {
  assert.strictEqual(typeof queryRecords, 'function');
});

test('C6 契约：单参调用 queryRecords({...}) 即可工作', () => {
  const records = sample();
  // 只传一个条件对象，记录数组由第二个可选参数显式提供
  const result = queryRecords({ month: '2024-05', category_id: 'food', keyword: '咖啡' }, records);
  assert.deepStrictEqual(ids(result), ['a2', 'a1']);
});

test('无条件：返回全部记录并按日期倒序', () => {
  const records = sample();
  assert.deepStrictEqual(ids(queryRecords({}, records)), ALL_DESC);
});

test('无条件：省略 query 参数或传空值同样返回全部记录倒序', () => {
  const records = sample();
  assert.deepStrictEqual(ids(queryRecords(undefined, records)), ALL_DESC);
  assert.deepStrictEqual(ids(queryRecords(null, records)), ALL_DESC);
  assert.deepStrictEqual(
    ids(queryRecords({ month: '', category_id: '', keyword: '' }, records)),
    ALL_DESC
  );
});

test('单条件：仅按月份过滤，结果倒序', () => {
  const records = sample();
  assert.deepStrictEqual(ids(queryRecords({ month: '2024-05' }, records)), [
    'a3',
    'b2',
    'a2',
    'b1',
    'a1'
  ]);
  assert.deepStrictEqual(ids(queryRecords({ month: '2024-06' }, records)), ['c2', 'c1']);
  assert.deepStrictEqual(ids(queryRecords({ month: '2024-04' }, records)), ['d1']);
});

test('单条件：仅按分类筛选，结果倒序', () => {
  const records = sample();
  assert.deepStrictEqual(ids(queryRecords({ category_id: 'food' }, records)), [
    'c1',
    'a3',
    'a2',
    'a1',
    'd1'
  ]);
  assert.deepStrictEqual(ids(queryRecords({ category_id: 'transport' }, records)), [
    'c2',
    'b2',
    'b1'
  ]);
});

test('单条件：仅按备注关键词搜索，结果倒序', () => {
  const records = sample();
  assert.deepStrictEqual(ids(queryRecords({ keyword: '咖啡' }, records)), [
    'c1',
    'a2',
    'b1',
    'a1',
    'd1'
  ]);
});

test('两条件组合：月份 + 分类', () => {
  const records = sample();
  assert.deepStrictEqual(
    ids(queryRecords({ month: '2024-05', category_id: 'food' }, records)),
    ['a3', 'a2', 'a1']
  );
  assert.deepStrictEqual(
    ids(queryRecords({ month: '2024-06', category_id: 'transport' }, records)),
    ['c2']
  );
});

test('两条件组合：月份 + 关键词', () => {
  const records = sample();
  assert.deepStrictEqual(ids(queryRecords({ month: '2024-05', keyword: '咖啡' }, records)), [
    'a2',
    'b1',
    'a1'
  ]);
});

test('两条件组合：分类 + 关键词', () => {
  const records = sample();
  assert.deepStrictEqual(
    ids(queryRecords({ category_id: 'food', keyword: '咖啡' }, records)),
    ['c1', 'a2', 'a1', 'd1']
  );
});

test('三条件组合：返回三者交集且按日期倒序', () => {
  const records = sample();
  assert.deepStrictEqual(
    ids(queryRecords({ month: '2024-05', category_id: 'food', keyword: '咖啡' }, records)),
    ['a2', 'a1']
  );
  assert.deepStrictEqual(
    ids(queryRecords({ month: '2024-06', category_id: 'food', keyword: '咖啡' }, records)),
    ['c1']
  );
});

test('三条件组合：结果与入参顺序无关', () => {
  const records = sample();
  const shuffled = records.slice().reverse();
  const query = { month: '2024-05', category_id: 'food', keyword: '咖啡' };
  assert.deepStrictEqual(ids(queryRecords(query, records)), ['a2', 'a1']);
  assert.deepStrictEqual(ids(queryRecords(query, shuffled)), ['a2', 'a1']);
});

test('三条件组合：同日期按 id 倒序，保证稳定', () => {
  const records = [
    rec('id-1', '2024-05-10', { category_id: 'food', note: '咖啡' }),
    rec('id-3', '2024-05-10', { category_id: 'food', note: '咖啡' }),
    rec('id-2', '2024-05-10', { category_id: 'food', note: '咖啡' })
  ];
  assert.deepStrictEqual(
    ids(queryRecords({ month: '2024-05', category_id: 'food', keyword: '咖啡' }, records)),
    ['id-3', 'id-2', 'id-1']
  );
});

test('无命中：月份无记录返回空数组且不抛错', () => {
  const records = sample();
  const result = queryRecords({ month: '2024-07' }, records);
  assert.ok(Array.isArray(result));
  assert.strictEqual(result.length, 0);
});

test('无命中：分类无记录返回空数组且不抛错', () => {
  const records = sample();
  assert.deepStrictEqual(queryRecords({ category_id: 'unknown' }, records), []);
});

test('无命中：关键词无匹配返回空数组且不抛错', () => {
  const records = sample();
  assert.deepStrictEqual(queryRecords({ keyword: '不存在的词' }, records), []);
});

test('无命中：三条件互斥时返回空数组且不抛错', () => {
  const records = sample();
  assert.deepStrictEqual(
    queryRecords({ month: '2024-06', category_id: 'transport', keyword: '咖啡' }, records),
    []
  );
  assert.deepStrictEqual(
    queryRecords({ month: '2024-04', category_id: 'transport', keyword: '咖啡' }, records),
    []
  );
});

test('空记录数组：任意条件组合均返回空数组', () => {
  assert.deepStrictEqual(queryRecords({}, []), []);
  assert.deepStrictEqual(queryRecords({ month: '2024-05' }, []), []);
  assert.deepStrictEqual(
    queryRecords({ month: '2024-05', category_id: 'food', keyword: '咖啡' }, []),
    []
  );
});

test('非数组记录入参不抛错，退化为数据层查询结果', async () => {
  for (const bad of [null, 'records', 42, {}]) {
    const result = await queryRecords({ month: '2024-05' }, bad);
    assert.ok(Array.isArray(result), '必须返回数组');
    assert.deepStrictEqual(result, []);
  }
});

test('不修改入参数组与记录对象，且返回新数组', () => {
  const records = sample();
  const snapshot = JSON.parse(JSON.stringify(records));
  const result = queryRecords(
    { month: '2024-05', category_id: 'food', keyword: '咖啡' },
    records
  );

  assert.deepStrictEqual(records, snapshot, '入参数组与元素不能被修改');
  assert.notStrictEqual(result, records, '必须返回新数组');
  assert.strictEqual(records.length, 8, '入参数组长度不变');
});

test('无条件时也返回新数组，元素仍是原记录引用', () => {
  const records = sample();
  const result = queryRecords({}, records);
  assert.notStrictEqual(result, records);
  assert.strictEqual(result.length, records.length);
  // 倒序后首元素是入参中日期最晚的记录（索引 6 的 c2）
  assert.strictEqual(result[0], records[6], '元素应保持原记录引用');
  assert.strictEqual(result[0].id, 'c2');
});

test('跳过非法记录，不影响其它条件组合', () => {
  const records = [
    rec('ok', '2024-05-15', { category_id: 'food', note: '咖啡' }),
    null,
    undefined,
    'not-a-record',
    { id: 'no-date', category_id: 'food', note: '咖啡' },
    rec('bad-date', '2024-05-32', { category_id: 'food', note: '咖啡' })
  ];
  assert.deepStrictEqual(
    ids(queryRecords({ month: '2024-05', category_id: 'food', keyword: '咖啡' }, records)),
    ['ok']
  );
});

test('关键词首尾空白被 trim 后仍可命中', () => {
  const records = sample();
  assert.deepStrictEqual(
    ids(queryRecords({ month: '2024-05', category_id: 'food', keyword: '  咖啡  ' }, records)),
    ['a2', 'a1']
  );
});

test('纯空白关键词视为无条件，不参与过滤', () => {
  const records = sample();
  assert.deepStrictEqual(
    ids(queryRecords({ month: '2024-05', category_id: 'food', keyword: '   ' }, records)),
    ['a3', 'a2', 'a1']
  );
});

test('数据层无记录时，单参调用返回空数组且不抛错', async () => {
  // 未写入任何数据：数据层读取为空，入口不应抛错
  const result = await queryRecords({ month: '2024-05', category_id: 'food', keyword: '咖啡' });
  assert.ok(Array.isArray(result));
  assert.strictEqual(result.length, 0);
});

test('数据层有记录时，单参调用按条件返回交集', async () => {
  const records = sample();
  await adapter.setItem('records', records);
  try {
    assert.deepStrictEqual(
      ids(await queryRecords({ month: '2024-05', category_id: 'food', keyword: '咖啡' })),
      ['a2', 'a1']
    );
    assert.deepStrictEqual(ids(await queryRecords({})), ALL_DESC);
  } finally {
    await adapter.removeItem('records');
  }
});
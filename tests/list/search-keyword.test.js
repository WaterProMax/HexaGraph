'use strict';

// W5-04 备注关键词搜索单测（F-06 / F-08）
//
// 覆盖：
//   1. 关键词“咖啡”返回全部且仅包含备注含“咖啡”的记录（无遗漏、无多余）；
//   2. 备注为空的记录在关键词非空时不命中；
//   3. 关键词为空字符串时返回全部记录；
//   4. 关键词首尾空白被 trim 后仍能命中；
//   5. 纯字符串包含语义（不做分词、区分大小写）与纯函数语义。
//
// 仅使用 node:test + node:assert，不引入第三方依赖，不发起网络请求。

const test = require('node:test');
const assert = require('node:assert');
const path = require('node:path');

const MODULE_PATH = path.join(__dirname, '..', '..', 'src', 'list', 'searchKeyword.js');
const { searchByKeyword } = require(MODULE_PATH);

/** 构造测试记录 */
function rec(id, note) {
  return {
    id,
    date: '2024-05-01',
    type: 'expense',
    amount_cents: 1000,
    category_id: 'food',
    note
  };
}

const RECORDS = [
  rec('r1', '早上咖啡 18 元'),
  rec('r2', '午饭'),
  rec('r3', '下午咖啡和蛋糕'),
  rec('r4', ''),
  rec('r5', '打车回家'),
  rec('r6', '咖啡豆')
];

/** 取 id 列表，便于断言顺序与集合 */
function ids(list) {
  return list.map((item) => item.id);
}

// ------------------------------------------------------------ 导出接口

test('导出 searchByKeyword 函数', () => {
  assert.strictEqual(typeof searchByKeyword, 'function');
});

// ------------------------------------------------------- 关键词“咖啡”

test('关键词“咖啡”返回全部且仅包含备注含“咖啡”的记录', () => {
  const result = searchByKeyword(RECORDS, '咖啡');
  assert.deepStrictEqual(ids(result), ['r1', 'r3', 'r6']);
  for (const item of result) {
    assert.ok(item.note.indexOf('咖啡') !== -1, '命中的记录备注应含关键词');
  }
  const expected = RECORDS.filter((item) => item.note.indexOf('咖啡') !== -1);
  assert.strictEqual(result.length, expected.length, '不应有遗漏或多条');
});

test('关键词“咖啡”不命中备注为空的记录', () => {
  const result = searchByKeyword(RECORDS, '咖啡');
  assert.ok(ids(result).indexOf('r4') === -1, '空备注记录不应命中');
});

test('关键词无匹配时返回空数组', () => {
  assert.deepStrictEqual(searchByKeyword(RECORDS, '火锅'), []);
});

// ------------------------------------------------------- 空关键词

test('空字符串关键词返回全部记录', () => {
  const result = searchByKeyword(RECORDS, '');
  assert.strictEqual(result.length, RECORDS.length);
  assert.deepStrictEqual(ids(result), ids(RECORDS));
});

test('未传关键词时返回全部记录', () => {
  const result = searchByKeyword(RECORDS);
  assert.deepStrictEqual(ids(result), ids(RECORDS));
});

test('仅空白的关键词返回全部记录', () => {
  for (const blank of [' ', '   ', '\t', '\n', ' \t\n ']) {
    const result = searchByKeyword(RECORDS, blank);
    assert.deepStrictEqual(ids(result), ids(RECORDS), '空白关键词应返回全部: ' + JSON.stringify(blank));
  }
});

// ------------------------------------------------------- 首尾空白关键词

test('首尾空白关键词被 trim 后命中', () => {
  const result = searchByKeyword(RECORDS, '  咖啡  ');
  assert.deepStrictEqual(ids(result), ['r1', 'r3', 'r6']);
});

test('首尾空白关键词 trim 后为空则返回全部', () => {
  const result = searchByKeyword(RECORDS, '   ');
  assert.deepStrictEqual(ids(result), ids(RECORDS));
});

// ------------------------------------------------------- 匹配语义

test('纯字符串包含：不做分词，子串即可命中', () => {
  const records = [rec('a', '买咖啡豆'), rec('b', '咖啡'), rec('c', '咖 啡')];
  assert.deepStrictEqual(ids(searchByKeyword(records, '咖啡')), ['a', 'b']);
});

test('匹配区分大小写', () => {
  const records = [rec('a', 'Coffee'), rec('b', 'coffee')];
  assert.deepStrictEqual(ids(searchByKeyword(records, 'coffee')), ['b']);
});

test('备注为 null / undefined / 非字符串时不命中非空关键词', () => {
  const records = [rec('a', null), rec('b', undefined), rec('c', 123), rec('d', '咖啡')];
  assert.deepStrictEqual(ids(searchByKeyword(records, '咖啡')), ['d']);
});

// ------------------------------------------------------- 纯函数语义

test('不修改入参，返回新数组', () => {
  const snapshot = RECORDS.map((item) => item.id);
  const result = searchByKeyword(RECORDS, '咖啡');
  assert.deepStrictEqual(ids(RECORDS), snapshot, '入参被修改');
  assert.notStrictEqual(result, RECORDS);
  const all = searchByKeyword(RECORDS, '');
  assert.notStrictEqual(all, RECORDS, '空关键词也应返回新数组');
});

test('空列表或非数组输入返回空数组', () => {
  assert.deepStrictEqual(searchByKeyword([], '咖啡'), []);
  assert.deepStrictEqual(searchByKeyword(null, '咖啡'), []);
  assert.deepStrictEqual(searchByKeyword(undefined, ''), []);
});
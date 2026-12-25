/**
 * 端到端测试基座自检（W8-01）
 * 校验夹具生成器的条数、月份覆盖、金额整数性、备注长度与可复现性。
 */

import test from 'node:test';
import assert from 'node:assert';

import * as fixtures from './fixtures.js';

test('生成结果恰为 1000 条记录', () => {
  const records = fixtures.buildRecords();
  assert.strictEqual(records.length, 1000);
  assert.strictEqual(fixtures.DEFAULT_RECORD_COUNT, 1000);
});

test('覆盖 12 个不同月份', () => {
  const records = fixtures.buildRecords();
  const months = new Set(records.map((record) => record.date.slice(0, 7)));
  assert.strictEqual(months.size, 12);
  assert.strictEqual(fixtures.DEFAULT_MONTH_COUNT, 12);
});

test('每笔金额均为整数分', () => {
  const records = fixtures.buildRecords();
  for (const record of records) {
    assert.strictEqual(typeof record.amountCents, 'number', `金额类型错误: ${record.id}`);
    assert.ok(Number.isInteger(record.amountCents), `金额不是整数分: ${record.id}`);
    assert.ok(record.amountCents > 0, `金额应为正数: ${record.id}`);
  }
});

test('所有备注长度不超过 50 字', () => {
  const records = fixtures.buildRecords();
  for (const record of records) {
    assert.strictEqual(typeof record.note, 'string', `备注类型错误: ${record.id}`);
    assert.ok(record.note.length <= 50, `备注超长: ${record.id} -> ${record.note.length}`);
  }
});

test('备注含“咖啡”的记录若干且分布在多个月份', () => {
  const records = fixtures.buildRecords();
  const coffee = fixtures.coffeeRecords(records);
  assert.ok(coffee.length > 0, '应存在备注含“咖啡”的记录');
  const months = new Set(coffee.map((record) => record.date.slice(0, 7)));
  assert.ok(months.size >= 2, '“咖啡”记录应分布在不少于 2 个月份');
});

test('分类取自 C3 且收支归属正确', () => {
  const records = fixtures.buildRecords();
  const expenseIds = new Set(fixtures.EXPENSE_CATEGORIES.map((item) => item.id));
  const incomeIds = new Set(fixtures.INCOME_CATEGORIES.map((item) => item.id));
  assert.ok(expenseIds.size >= 8, '支出分类不少于 8 个');
  assert.ok(incomeIds.size >= 4, '收入分类不少于 4 个');
  for (const id of expenseIds) {
    assert.ok(!incomeIds.has(id), `收支分类 id 不应重叠: ${id}`);
  }
  for (const record of records) {
    if (record.type === 'income') {
      assert.ok(incomeIds.has(record.categoryId), `收入记录分类非法: ${record.id}`);
    } else {
      assert.strictEqual(record.type, 'expense');
      assert.ok(expenseIds.has(record.categoryId), `支出记录分类非法: ${record.id}`);
    }
  }
});

test('记录字段符合 D1 结构且日期格式合法', () => {
  const records = fixtures.buildRecords();
  const ids = new Set();
  for (const record of records) {
    assert.match(record.date, /^\d{4}-\d{2}-\d{2}$/, `日期格式非法: ${record.id}`);
    assert.ok(!ids.has(record.id), `记录编号重复: ${record.id}`);
    ids.add(record.id);
    assert.deepStrictEqual(Object.keys(record).sort(), [
      'amountCents',
      'categoryId',
      'date',
      'id',
      'note',
      'type',
    ]);
  }
});

test('生成器可复现：两次生成结果完全相同', () => {
  const first = fixtures.buildRecords();
  const second = fixtures.buildRecords();
  assert.deepStrictEqual(first, second);
});

test('存储初始化与清空辅助函数可用', () => {
  const { storage, records } = fixtures.setupStorage();
  assert.strictEqual(storage.count(), 1000);
  assert.strictEqual(records.length, 1000);

  fixtures.resetStorage(storage);
  assert.strictEqual(storage.count(), 0);
  assert.deepStrictEqual(storage.getAll(), []);

  storage.add({ id: 'x', date: '2024-01-01', type: 'expense', amountCents: 100, categoryId: 'exp_food', note: '' });
  assert.strictEqual(storage.count(), 1);
  assert.strictEqual(storage.replaceAll(records).restoredCount, 1000);
  assert.strictEqual(storage.count(), 1000);
});
'use strict';

/**
 * 导出文本收支字段映射与往返兼容性测试（F-10 / C8 / N-05）。
 *
 * 背景：M1 记录的 type 为 'expense' / 'income'，而 L5 line-parser 只接受
 * '支出' / '收入'。若 exportText 原样写入英文 type，则 importText 无法恢复
 * 自身导出的文本（parseLine 返回 invalid_format）。
 *
 * 覆盖点：
 *   1. 导出文本的收支字段为 '支出' / '收入'，不含 'expense' / 'income'；
 *   2. 每一行都能被真实 parseLine 解析成功，且解析出的收支与原文一致；
 *   3. exportText → importText 往返无损：记录条数与各字段与原数据完全一致；
 *   4. 既有行为回归：行数等于记录条数、末尾无多余空行、N = 0 返回 ''、
 *      逐条序列化（每条记录恰对应一行且字段映射正确）、
 *      M1 下划线字段到 L3 驼峰字段映射、
 *      错误码 invalid_storage / query_failed / serialize_failed。
 *
 * 说明：全部断言针对真实业务模块（export-text / line-parser / import-text），
 * 存储对象通过参数注入，不写文件、不发起网络请求。
 */

const test = require('node:test');
const assert = require('node:assert');

const { exportText } = require('../src/records/export-text.js');
const { parseLine, ALLOWED_TYPES } = require('../src/records/line-parser.js');
const { importText } = require('../src/records/import-text.js');
const { DELIMITER, LINE_SEPARATOR, FIELD_COUNT } = require('../src/records/export-format.js');

/**
 * 构造一个返回固定记录的假存储（模拟 M1 queryRecords 的异步返回契约）。
 *
 * @param {Array<object>} records 记录数组
 * @returns {{queryRecords: function(): Promise<{success: true, records: Array<object>}>}}
 */
function makeStorage(records) {
  return {
    queryRecords: async () => ({ success: true, records })
  };
}

/**
 * 构造一笔 M1 形态的记录（下划线字段）。
 *
 * @param {object} overrides 覆盖字段
 * @returns {object}
 */
function makeRecord(overrides) {
  return Object.assign(
    {
      id: 'r1',
      date: '2024-03-01',
      type: 'expense',
      amount_cents: 1234,
      category_id: 'food',
      note: '午餐'
    },
    overrides
  );
}

/**
 * 构造一个记录 C2 调用情况的假存储（供 importText 使用）。
 *
 * @param {number} count restoreRecords 返回的恢复条数
 * @returns {{storage: object, calls: Array<Array<object>>}}
 */
function makeRestoreStorage(count) {
  const calls = [];
  const storage = {
    restoreRecords: async (records) => {
      calls.push(records);
      return { restored_count: count };
    }
  };
  return { storage, calls };
}

test('导出文本的收支字段为 支出 / 收入，且与 line-parser 的 ALLOWED_TYPES 一致', async () => {
  assert.deepStrictEqual(ALLOWED_TYPES.slice().sort(), ['支出', '收入'].sort(), '前置条件：解析器只接受中文收支');

  const records = [
    makeRecord({ id: 'r1', date: '2024-03-01', type: 'expense', amount_cents: 100, note: '早餐' }),
    makeRecord({ id: 'r2', date: '2024-03-02', type: 'income', amount_cents: 500000, note: '工资' }),
    makeRecord({ id: 'r3', date: '2024-03-03', type: 'expense', amount_cents: 5, note: '' })
  ];

  const text = await exportText(makeStorage(records));
  const lines = text.split(LINE_SEPARATOR);

  assert.strictEqual(lines.length, records.length, '行数必须等于记录条数');

  const expectedTypes = ['支出', '收入', '支出'];
  for (let i = 0; i < lines.length; i += 1) {
    const fields = lines[i].split(DELIMITER);
    assert.strictEqual(fields.length, FIELD_COUNT, '第 ' + (i + 1) + ' 行必须恰有 5 个字段');
    assert.strictEqual(fields[1], expectedTypes[i], '第 ' + (i + 1) + ' 行收支字段必须是中文文本');
    assert.ok(ALLOWED_TYPES.includes(fields[1]), '第 ' + (i + 1) + ' 行收支必须在 ALLOWED_TYPES 内');
  }

  assert.ok(!text.includes('expense'), '导出文本不能出现英文 expense');
  assert.ok(!text.includes('income'), '导出文本不能出现英文 income');
});

test('导出文本每一行都能被真实 parseLine 解析成功', async () => {
  const records = [
    makeRecord({ id: 'r1', date: '2024-01-01', type: 'expense', amount_cents: 1, category_id: 'food', note: '一分钱' }),
    makeRecord({ id: 'r2', date: '2024-01-31', type: 'income', amount_cents: 10000, category_id: 'salary', note: '整月工资' }),
    makeRecord({ id: 'r3', date: '2024-02-29', type: 'expense', amount_cents: 1234, category_id: 'transport', note: '' }),
    makeRecord({ id: 'r4', date: '2024-03-15', type: 'expense', amount_cents: 99999, category_id: 'shopping', note: '备'.repeat(50) }),
    makeRecord({ id: 'r5', date: '2024-04-01', type: 'income', amount_cents: 8888, category_id: 'invest', note: '理财收益' })
  ];

  const text = await exportText(makeStorage(records));
  const lines = text.split(LINE_SEPARATOR);
  assert.strictEqual(lines.length, records.length);

  for (let i = 0; i < lines.length; i += 1) {
    const parsed = parseLine(lines[i]);
    assert.strictEqual(parsed.ok, true, '第 ' + (i + 1) + ' 行必须能被 parseLine 解析：' + JSON.stringify(lines[i]));
    assert.strictEqual(parsed.record.date, records[i].date, '第 ' + (i + 1) + ' 行日期必须一致');
    assert.strictEqual(parsed.record.amountCents, records[i].amount_cents, '第 ' + (i + 1) + ' 行金额（分）必须一致');
    assert.strictEqual(parsed.record.categoryId, records[i].category_id, '第 ' + (i + 1) + ' 行分类必须一致');
    assert.strictEqual(parsed.record.note, records[i].note, '第 ' + (i + 1) + ' 行备注必须一致');

    const expectedType = records[i].type === 'expense' ? '支出' : '收入';
    assert.strictEqual(parsed.record.type, expectedType, '第 ' + (i + 1) + ' 行收支必须映射为中文');
  }
});

test('exportText → importText 往返无损：条数与各字段与原数据完全一致', async () => {
  const note50 = '一二三四五六七八九十'.repeat(5);
  assert.strictEqual(Array.from(note50).length, 50, '前置条件：备注恰为 50 字');

  const records = [
    makeRecord({ id: 'r1', date: '2024-01-01', type: 'expense', amount_cents: 1, category_id: 'food', note: '一分钱' }),
    makeRecord({ id: 'r2', date: '2024-01-31', type: 'income', amount_cents: 10000, category_id: 'salary', note: '整月工资' }),
    makeRecord({ id: 'r3', date: '2024-02-29', type: 'expense', amount_cents: 1234, category_id: 'transport', note: '' }),
    makeRecord({ id: 'r4', date: '2024-03-15', type: 'expense', amount_cents: 99999, category_id: 'shopping', note: note50 }),
    makeRecord({ id: 'r5', date: '2024-04-01', type: 'income', amount_cents: 8888, category_id: 'invest', note: '理财收益' }),
    makeRecord({ id: 'r6', date: '2023-12-31', type: 'income', amount_cents: 123456789, category_id: 'bonus', note: '年终奖' })
  ];

  const text = await exportText(makeStorage(records));

  const { storage, calls } = makeRestoreStorage(records.length);
  const result = await importText(storage, text);

  assert.deepStrictEqual(result, { ok: true, restoredCount: records.length }, '往返恢复必须成功且条数一致');
  assert.strictEqual(calls.length, 1, 'C2 覆盖恢复接口只能被调用一次');

  const written = calls[0];
  assert.strictEqual(written.length, records.length, '恢复后记录条数必须与原数据一致');

  for (let i = 0; i < records.length; i += 1) {
    const original = records[i];
    const restored = written[i];
    assert.strictEqual(restored.date, original.date, '第 ' + (i + 1) + ' 条日期必须一致');
    assert.strictEqual(restored.type, original.type, '第 ' + (i + 1) + ' 条收支必须一致');
    assert.strictEqual(restored.amount_cents, original.amount_cents, '第 ' + (i + 1) + ' 条金额（分）必须一致');
    assert.strictEqual(restored.category_id, original.category_id, '第 ' + (i + 1) + ' 条分类必须一致');
    assert.strictEqual(restored.note, original.note, '第 ' + (i + 1) + ' 条备注必须一致');
  }
});

test('既有行为回归：N = 0 返回空字符串，且末尾无多余空行', async () => {
  const empty = await exportText(makeStorage([]));
  assert.strictEqual(typeof empty, 'string', '成功路径必须返回纯字符串');
  assert.strictEqual(empty, '', '无记录时必须返回空字符串');

  const text = await exportText(
    makeStorage([
      makeRecord({ id: 'r1', type: 'expense' }),
      makeRecord({ id: 'r2', type: 'income' })
    ])
  );
  assert.ok(!text.endsWith(LINE_SEPARATOR), '末尾不能有多余空行');
  assert.ok(!text.startsWith(LINE_SEPARATOR), '开头不能有空行');
  assert.strictEqual(text.split(LINE_SEPARATOR).length, 2, '行数必须等于记录条数');
});

test('既有行为回归：逐条序列化，且 M1 下划线字段映射为 L3 驼峰字段', async () => {
  // 每条记录恰对应一行，且该行字段由该记录的驼峰字段（含中文收支）序列化而来，
  // 等价于逐条调用 serializeRecord：条数、顺序、字段映射任一不符都会失败。
  const records = [
    makeRecord({ id: 'r1', date: '2024-03-05', type: 'income', amount_cents: 3500, category_id: 'salary', note: '工资' }),
    makeRecord({ id: 'r2', date: '2024-03-06', type: 'expense', amount_cents: 5, category_id: 'transport', note: '' }),
    makeRecord({ id: 'r3', date: '2024-03-07', type: 'expense', amount_cents: 0, category_id: 'other', note: '零元' })
  ];

  const text = await exportText(makeStorage(records));
  const lines = text.split(LINE_SEPARATOR);

  assert.strictEqual(lines.length, records.length, '必须每条记录恰输出一行');

  // 逐行整体比对：日期、收支（中文）、金额（两位小数）、分类、备注
  assert.strictEqual(lines[0], ['2024-03-05', '收入', '35.00', 'salary', '工资'].join(DELIMITER));
  assert.strictEqual(lines[1], ['2024-03-06', '支出', '0.05', 'transport', ''].join(DELIMITER));
  assert.strictEqual(lines[2], ['2024-03-07', '支出', '0.00', 'other', '零元'].join(DELIMITER));

  // 逐行字段级断言，确认 M1 下划线字段被正确映射（而非原样透传）
  for (let i = 0; i < records.length; i += 1) {
    const fields = lines[i].split(DELIMITER);
    assert.strictEqual(fields[0], records[i].date, '第 ' + (i + 1) + ' 行日期映射正确');
    assert.strictEqual(fields[3], records[i].category_id, '第 ' + (i + 1) + ' 行 category_id 映射为分类字段');
    assert.strictEqual(fields[4], records[i].note, '第 ' + (i + 1) + ' 行备注映射正确');
    assert.ok(!lines[i].includes('amount_cents'), '不能把下划线字段名原样写入文本');
    assert.ok(!lines[i].includes('category_id'), '不能把下划线字段名原样写入文本');
  }
});

test('既有行为回归：错误码 invalid_storage / query_failed / serialize_failed', async () => {
  await assert.rejects(
    () => exportText(null),
    (err) => {
      assert.ok(err instanceof Error);
      assert.strictEqual(err.code, 'invalid_storage');
      return true;
    }
  );

  await assert.rejects(
    () => exportText({}),
    (err) => {
      assert.ok(err instanceof Error);
      assert.strictEqual(err.code, 'invalid_storage');
      return true;
    }
  );

  await assert.rejects(
    () => exportText({ queryRecords: async () => ({ success: false, error: 'storage_write_failed' }) }),
    (err) => {
      assert.ok(err instanceof Error);
      assert.strictEqual(err.code, 'query_failed');
      return true;
    }
  );

  await assert.rejects(
    () => exportText(makeStorage([makeRecord({ id: 'r1', amount_cents: 'not-a-number' })])),
    (err) => {
      assert.ok(err instanceof Error);
      assert.strictEqual(err.code, 'serialize_failed');
      return true;
    }
  );
});

'use strict';

/**
 * 全量导出纯文本行为测试（F-10 / N-05 / N-06 / C1 / C8）。
 *
 * 覆盖点：
 *   1. N = 0 时返回空字符串 ''（纯字符串，不是对象）；
 *   2. N > 1 时行数恰等于记录条数，末尾无多余空行；
 *   3. M1 下划线字段（amount_cents / category_id）正确映射为 L3 驼峰字段
 *      （amountCents / categoryId），金额格式化为两位小数；
 *   4. 序列化失败分支抛出 Error，err.code === 'serialize_failed'；
 *   5. 存储非法 / 查询失败分别抛出 invalid_storage / query_failed；
 *   6. 与真实 M1 存储（src/record-store.js）联调，导出条数与查询条数一致；
 *   7. 【F-10 核心】10 条覆盖不同日期 / 收支 / 金额（含 0.01 与整数元）/
 *      分类 / 备注（含空备注与 50 字备注）的记录，导出恰为 10 行，
 *      每行 5 个字段，逐行字段值与输入记录完全一致，金额恒为两位小数。
 *
 * 收支文本契约：M1 记录的 type 为 'expense' / 'income'，导出文本的收支字段
 * 必须是 '支出' / '收入'（与 line-parser 的 ALLOWED_TYPES 一致），
 * 以保证 exportText → importText 往返无损。因此本文件中原始记录仍用英文枚举，
 * 而文本期望一律使用中文。
 *
 * 说明：全部断言针对真实业务模块 src/records/export-text.js，
 * 存储对象通过参数注入，不写文件、不发起网络请求。
 */

const test = require('node:test');
const assert = require('node:assert');

const { exportText } = require('../src/records/export-text.js');
const { DELIMITER, LINE_SEPARATOR, FIELD_COUNT } = require('../src/records/export-format.js');

const STORE_PATH = require.resolve('../src/record-store.js');
const ADAPTER_PATH = require.resolve('../src/storage/adapter.js');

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
 * 把 M1 记录的英文收支枚举映射为导出文本的中文收支字段
 * （测试侧独立实现，不复用业务模块，避免用被测代码自证）。
 *
 * @param {string} type 'expense' / 'income'
 * @returns {string} '支出' / '收入'
 */
function expectedTypeText(type) {
  return type === 'expense' ? '支出' : '收入';
}

/**
 * 把整数分格式化为两位小数字符串（测试侧独立实现，不复用业务模块，
 * 避免用被测代码自证）。
 *
 * @param {number} cents 整数分
 * @returns {string} 形如 '0.01' / '35.00'
 */
function expectedAmountText(cents) {
  const intPart = Math.floor(cents / 100);
  const fracPart = cents % 100;
  return String(intPart) + '.' + String(fracPart).padStart(2, '0');
}

/** 清空底层存储，保证与真实 store 联调的用例互不影响。 */
async function resetStorage() {
  const adapter = require(ADAPTER_PATH);
  await adapter.removeItem('records');
}

test('N = 0 时返回空字符串', async () => {
  const text = await exportText(makeStorage([]));
  assert.strictEqual(typeof text, 'string', '成功路径必须返回纯字符串');
  assert.strictEqual(text, '', '无记录时必须返回空字符串');
});

test('N > 1 时行数恰等于记录条数且末尾无多余空行', async () => {
  const records = [
    makeRecord({ id: 'r1', date: '2024-03-01', amount_cents: 100, note: '早餐' }),
    makeRecord({ id: 'r2', date: '2024-03-02', amount_cents: 250, note: '午餐' }),
    makeRecord({ id: 'r3', date: '2024-03-03', amount_cents: 999, note: '晚餐' })
  ];

  const text = await exportText(makeStorage(records));

  assert.strictEqual(typeof text, 'string', '成功路径必须返回纯字符串');
  assert.ok(!text.endsWith(LINE_SEPARATOR), '末尾不能有多余空行');
  assert.ok(!text.startsWith(LINE_SEPARATOR), '开头不能有空行');

  const lines = text.split(LINE_SEPARATOR);
  assert.strictEqual(lines.length, records.length, '行数必须等于记录条数 N');
  for (const line of lines) {
    assert.notStrictEqual(line, '', '不能出现空行');
    assert.strictEqual(line.split(DELIMITER).length, FIELD_COUNT, '每行字段数必须固定');
  }
});

test('M1 下划线字段映射为 L3 驼峰字段并按字段顺序输出', async () => {
  const records = [
    makeRecord({
      id: 'r1',
      date: '2024-03-05',
      type: 'income',
      amount_cents: 3500,
      category_id: 'salary',
      note: '工资'
    }),
    makeRecord({
      id: 'r2',
      date: '2024-03-06',
      type: 'expense',
      amount_cents: 5,
      category_id: 'transport',
      note: ''
    })
  ];

  const text = await exportText(makeStorage(records));
  const lines = text.split(LINE_SEPARATOR);

  assert.strictEqual(lines.length, 2);
  // 日期、收支（中文文本）、金额（两位小数）、分类、备注
  assert.strictEqual(lines[0], ['2024-03-05', '收入', '35.00', 'salary', '工资'].join(DELIMITER));
  assert.strictEqual(lines[1], ['2024-03-06', '支出', '0.05', 'transport', ''].join(DELIMITER));
});

test('10 条记录导出恰 10 行且逐行字段一致（F-10）', async () => {
  // 50 字备注（按 Unicode 码点计，恰为上限）
  const note50 = '一二三四五六七八九十'.repeat(5);
  assert.strictEqual(Array.from(note50).length, 50, '前置条件：备注恰为 50 字');

  const records = [
    // 金额 0.01（最小非零金额）
    makeRecord({
      id: 'r01',
      date: '2024-01-01',
      type: 'expense',
      amount_cents: 1,
      category_id: 'food',
      note: '一分钱'
    }),
    // 整数元
    makeRecord({
      id: 'r02',
      date: '2024-01-31',
      type: 'income',
      amount_cents: 10000,
      category_id: 'salary',
      note: '整月工资'
    }),
    // 空备注
    makeRecord({
      id: 'r03',
      date: '2024-02-29',
      type: 'expense',
      amount_cents: 1234,
      category_id: 'transport',
      note: ''
    }),
    // 50 字备注
    makeRecord({
      id: 'r04',
      date: '2024-03-15',
      type: 'expense',
      amount_cents: 99999,
      category_id: 'shopping',
      note: note50
    }),
    // 金额 0 分
    makeRecord({
      id: 'r05',
      date: '2024-04-01',
      type: 'income',
      amount_cents: 0,
      category_id: 'other',
      note: '零元'
    }),
    // 跨年日期 + 大额
    makeRecord({
      id: 'r06',
      date: '2023-12-31',
      type: 'income',
      amount_cents: 123456789,
      category_id: 'bonus',
      note: '年终奖'
    }),
    // 分位为 0 的金额
    makeRecord({
      id: 'r07',
      date: '2024-05-20',
      type: 'expense',
      amount_cents: 500,
      category_id: 'food',
      note: '五元'
    }),
    // 分位非 0 的金额
    makeRecord({
      id: 'r08',
      date: '2024-06-07',
      type: 'expense',
      amount_cents: 7,
      category_id: 'snack',
      note: '七分'
    }),
    // 中文备注 + 收入
    makeRecord({
      id: 'r09',
      date: '2024-07-08',
      type: 'income',
      amount_cents: 8888,
      category_id: 'invest',
      note: '理财收益'
    }),
    // 金额 1 元
    makeRecord({
      id: 'r10',
      date: '2024-08-09',
      type: 'expense',
      amount_cents: 100,
      category_id: 'utilities',
      note: '水电费'
    })
  ];

  assert.strictEqual(records.length, 10, '前置条件：输入恰为 10 条记录');

  const text = await exportText(makeStorage(records));

  // 1) 返回纯字符串，末尾无多余空行
  assert.strictEqual(typeof text, 'string', '成功路径必须返回纯字符串');
  assert.ok(!text.endsWith(LINE_SEPARATOR), '末尾不能有多余空行');

  // 2) 恰为 10 行
  const lines = text.split(LINE_SEPARATOR);
  assert.strictEqual(lines.length, 10, '10 条记录必须导出恰 10 行');

  // 3) 逐行 5 个字段，且字段值与输入记录完全一致（收支字段为中文文本）
  for (let i = 0; i < records.length; i += 1) {
    const record = records[i];
    const fields = lines[i].split(DELIMITER);

    assert.strictEqual(fields.length, FIELD_COUNT, '第 ' + (i + 1) + ' 行必须恰有 5 个字段');
    assert.strictEqual(fields.length, 5, '每行字段数固定为 5');

    assert.strictEqual(fields[0], record.date, '第 ' + (i + 1) + ' 行日期必须与输入一致');
    assert.strictEqual(
      fields[1],
      expectedTypeText(record.type),
      '第 ' + (i + 1) + ' 行收支必须映射为中文文本'
    );
    assert.strictEqual(
      fields[2],
      expectedAmountText(record.amount_cents),
      '第 ' + (i + 1) + ' 行金额必须为两位小数且与输入一致'
    );
    assert.strictEqual(fields[3], record.category_id, '第 ' + (i + 1) + ' 行分类必须与输入一致');
    assert.strictEqual(fields[4], record.note, '第 ' + (i + 1) + ' 行备注必须与输入一致');

    // 金额格式：恒为两位小数
    assert.match(fields[2], /^\d+\.\d{2}$/, '第 ' + (i + 1) + ' 行金额必须是两位小数格式');
  }

  // 4) 关键边界值显式断言
  assert.strictEqual(lines[0].split(DELIMITER)[2], '0.01', '0.01 元必须输出为 0.01');
  assert.strictEqual(lines[1].split(DELIMITER)[2], '100.00', '整数元必须补足两位小数');
  assert.strictEqual(lines[2].split(DELIMITER)[4], '', '空备注必须输出为空字段');
  assert.strictEqual(
    lines[3].split(DELIMITER)[4],
    note50,
    '50 字备注必须完整输出且不被截断'
  );
  assert.strictEqual(lines[4].split(DELIMITER)[2], '0.00', '0 分必须输出为 0.00');

  // 5) 行序与输入记录顺序一致（逐行整体比对；原始记录用英文枚举，文本期望用中文）
  const expectedLines = records.map((record) =>
    [
      record.date,
      expectedTypeText(record.type),
      expectedAmountText(record.amount_cents),
      record.category_id,
      record.note
    ].join(DELIMITER)
  );
  assert.deepStrictEqual(lines, expectedLines, '导出文本必须逐行与输入记录完全一致');
});

test('空存储导出为空字符串（F-10 边界）', async () => {
  const text = await exportText(makeStorage([]));
  assert.strictEqual(text, '', '空存储必须导出为空字符串');
  assert.strictEqual(text.split(LINE_SEPARATOR).length, 1, '空字符串不含任何行分隔符');
});

test('序列化失败时抛出 Error 且 err.code 为 serialize_failed', async () => {
  const records = [
    makeRecord({ id: 'r1', amount_cents: 100 }),
    // 金额不是整数分，L3 序列化会失败
    makeRecord({ id: 'r2', amount_cents: 'not-a-number' })
  ];

  await assert.rejects(
    () => exportText(makeStorage(records)),
    (err) => {
      assert.ok(err instanceof Error, '失败必须抛出 Error');
      assert.strictEqual(err.code, 'serialize_failed');
      return true;
    }
  );
});

test('存储对象非法时抛出 invalid_storage', async () => {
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
});

test('查询失败时抛出 query_failed', async () => {
  const storage = {
    queryRecords: async () => ({ success: false, error: 'storage_write_failed' })
  };

  await assert.rejects(
    () => exportText(storage),
    (err) => {
      assert.ok(err instanceof Error);
      assert.strictEqual(err.code, 'query_failed');
      return true;
    }
  );
});

test('与真实 M1 存储联调：导出行数等于查询到的记录条数', async () => {
  await resetStorage();

  const store = require(STORE_PATH);
  const inputs = [
    { date: '2024-04-01', type: 'expense', amount_cents: 1234, category_id: 'food', note: '早餐' },
    { date: '2024-04-02', type: 'income', amount_cents: 500000, category_id: 'salary', note: '工资' },
    { date: '2024-04-03', type: 'expense', amount_cents: 90, category_id: 'transport', note: '公交' }
  ];

  for (const input of inputs) {
    const added = await store.addRecord(input);
    assert.strictEqual(added.success, true, '写入记录必须成功');
  }

  const queried = await store.queryRecords();
  assert.strictEqual(queried.success, true);
  const n = queried.records.length;
  assert.strictEqual(n, inputs.length);

  const text = await exportText(store);
  assert.strictEqual(typeof text, 'string');
  assert.ok(!text.endsWith(LINE_SEPARATOR), '末尾不能有多余空行');

  const lines = text.split(LINE_SEPARATOR);
  assert.strictEqual(lines.length, n, '导出行数必须等于记录条数');

  // 每条记录都能在导出文本中找到对应行（按日期 + 金额 + 分类对齐；收支为中文文本）
  for (const input of inputs) {
    const expectedLine = [
      input.date,
      expectedTypeText(input.type),
      expectedAmountText(input.amount_cents),
      input.category_id,
      input.note
    ].join(DELIMITER);
    assert.ok(lines.includes(expectedLine), '导出文本必须包含记录行：' + expectedLine);
  }

  await resetStorage();
});

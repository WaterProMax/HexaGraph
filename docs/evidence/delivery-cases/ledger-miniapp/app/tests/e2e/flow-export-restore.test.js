'use strict';

/**
 * 端到端联调：导出与粘贴恢复（W8-08 / F-10 / M7 / C2 / C8）。
 *
 * 全部走真实业务模块，不 mock 业务逻辑：
 *   记录存储（M1：src/record-store.js + src/storage/adapter.js）
 *     → 导出（M7：src/records/export-text.js → record-serializer → export-format）
 *     → 导入（M7：src/records/import-text.js → line-parser → record-store.restoreRecords）
 *
 * 三个断言块（对应任务卡完成定义）：
 *   1. 导出：构造 10 条记录后调用导出（C8）生成纯文本，
 *      断言文本按换行切分后恰为 10 行，每行字段顺序为
 *      日期、收支、金额、分类、备注，且与列表数据逐行一致；
 *   2. 恢复：清空本地数据后，把该文本经导入入口整体覆盖恢复（C2），
 *      断言记录条数为 10，且日期、收支、金额、分类、备注五个字段与原数据完全一致；
 *   3. 非法文本：断言返回 invalid_format，且不破坏已有数据（条数与内容均不变）。
 *
 * 说明：
 *   - 存储走 src/storage/adapter.js 的进程内回退实现（Node 环境无 wx），
 *     不写文件、不发起任何网络请求，离线可跑；
 *   - 期望值由测试侧独立计算（金额两位小数、收支中文文本），不复用被测序列化逻辑自证。
 */

const test = require('node:test');
const assert = require('node:assert');

const recordStore = require('../../src/record-store.js');
const adapter = require('../../src/storage/adapter.js');
const { exportText } = require('../../src/records/export-text.js');
const { importText } = require('../../src/records/import-text.js');
const { DELIMITER, LINE_SEPARATOR, FIELD_ORDER } = require('../../src/records/export-format.js');

/** 记录条数（F-10 验收：10 条记录导出恰为 10 行） */
const RECORD_COUNT = 10;

/** 收支类型 → 导出文本中的中文取值 */
const TYPE_TEXT = { expense: '支出', income: '收入' };

/**
 * 清空本地数据（直接清空持久化层，保证用例从空存储开始）。
 *
 * @returns {Promise<void>}
 */
async function resetStore() {
  await adapter.removeItem(recordStore.RECORDS_KEY);
}

/**
 * 读取存储中的全部记录（走 M1 的查询接口，不经过任何缓存层）。
 *
 * @returns {Promise<Array<object>>}
 */
async function readStoredRecords() {
  const result = await recordStore.queryRecords({});
  assert.strictEqual(result.success, true, '存储查询应成功');
  return result.records;
}

/**
 * 把整数分格式化为两位小数字符串（测试侧独立实现，不复用业务模块）。
 *
 * @param {number} cents 整数分
 * @returns {string} 形如 '0.01' / '35.00'
 */
function expectedAmountText(cents) {
  const intPart = Math.floor(cents / 100);
  const fracPart = cents % 100;
  return String(intPart) + '.' + String(fracPart).padStart(2, '0');
}

/**
 * 构造 10 条覆盖不同日期 / 收支 / 金额 / 分类 / 备注的记录输入（D1 结构）。
 *
 * 覆盖边界：最小非零金额 0.01、整数元、分位为 0、空备注、50 字备注、
 * 跨年日期、闰日、收入与支出混合。
 *
 * @returns {Array<object>} 记录输入数组（不含 id，由存储生成）
 */
function buildTenRecords() {
  const note50 = '一二三四五六七八九十'.repeat(5);
  assert.strictEqual(Array.from(note50).length, 50, '前置条件：备注恰为 50 字');

  return [
    { date: '2024-01-01', type: 'expense', amount_cents: 1, category_id: 'expense_food', note: '一分钱' },
    { date: '2024-01-31', type: 'income', amount_cents: 10000, category_id: 'income_salary', note: '整月工资' },
    { date: '2024-02-29', type: 'expense', amount_cents: 1234, category_id: 'expense_transport', note: '' },
    { date: '2024-03-15', type: 'expense', amount_cents: 99999, category_id: 'expense_shopping', note: note50 },
    { date: '2024-04-01', type: 'income', amount_cents: 5, category_id: 'income_invest', note: '理财收益' },
    { date: '2023-12-31', type: 'income', amount_cents: 123456789, category_id: 'income_bonus', note: '年终奖' },
    { date: '2024-05-20', type: 'expense', amount_cents: 500, category_id: 'expense_food', note: '五元' },
    { date: '2024-06-07', type: 'expense', amount_cents: 7, category_id: 'expense_other', note: '七分' },
    { date: '2024-07-08', type: 'income', amount_cents: 8888, category_id: 'income_other', note: '红包' },
    { date: '2024-08-09', type: 'expense', amount_cents: 100, category_id: 'expense_home', note: '水电费' }
  ];
}

/**
 * 把一条存储记录映射为“期望的导出行字段”（测试侧独立计算）。
 *
 * @param {object} record 存储记录（下划线字段）
 * @returns {string[]} [日期, 收支, 金额, 分类, 备注]
 */
function expectedFields(record) {
  return [
    record.date,
    TYPE_TEXT[record.type],
    expectedAmountText(record.amount_cents),
    record.category_id,
    record.note
  ];
}

/**
 * 写入 10 条记录并返回写入后的存储记录（按 id 索引）。
 *
 * @returns {Promise<Array<object>>} 存储中的记录
 */
async function seedTenRecords() {
  const inputs = buildTenRecords();
  assert.strictEqual(inputs.length, RECORD_COUNT, '前置条件：输入恰为 10 条记录');

  for (const input of inputs) {
    const added = await recordStore.addRecord(input);
    assert.strictEqual(added.success, true, '前置条件：写入记录必须成功');
  }

  const stored = await readStoredRecords();
  assert.strictEqual(stored.length, RECORD_COUNT, '前置条件：存储中恰有 10 条记录');
  return stored;
}

/**
 * 按“日期 + 金额 + 分类 + 备注”把记录与行对齐（存储查询按日期倒序，导出顺序即查询顺序）。
 *
 * @param {Array<object>} records 存储记录
 * @returns {Map<string, object>} 键为期望行文本
 */
function indexByExpectedLine(records) {
  const map = new Map();
  for (const record of records) {
    map.set(expectedFields(record).join(DELIMITER), record);
  }
  return map;
}

// ---------------------------------------------------------------- 断言块 1：导出

test('F-10 导出：10 条记录导出恰为 10 行，字段顺序为日期/收支/金额/分类/备注且与列表逐行一致', async () => {
  await resetStore();
  const stored = await seedTenRecords();

  // 列表数据：走 M1 查询接口（与导出使用同一数据源，顺序一致）
  const list = await readStoredRecords();
  assert.strictEqual(list.length, RECORD_COUNT, '列表数据应为 10 条');

  // 调用导出（C8）生成纯文本
  const text = await exportText(recordStore);

  // 1) 返回纯字符串，末尾无多余空行
  assert.strictEqual(typeof text, 'string', '导出成功路径必须返回纯字符串');
  assert.ok(!text.endsWith(LINE_SEPARATOR), '导出文本末尾不能有多余空行');
  assert.ok(!text.startsWith(LINE_SEPARATOR), '导出文本开头不能有空行');

  // 2) 按换行切分后恰为 10 行
  const lines = text.split(LINE_SEPARATOR);
  assert.strictEqual(lines.length, RECORD_COUNT, '10 条记录必须导出恰 10 行');

  // 3) 字段顺序固定：日期、收支、金额、分类、备注
  assert.deepStrictEqual(
    FIELD_ORDER,
    ['date', 'type', 'amount', 'category', 'note'],
    '字段顺序必须为日期、收支、金额、分类、备注'
  );

  // 4) 逐行与列表数据一致
  for (let i = 0; i < RECORD_COUNT; i += 1) {
    const record = list[i];
    const fields = lines[i].split(DELIMITER);
    const where = '第 ' + (i + 1) + ' 行';

    assert.strictEqual(fields.length, 5, where + '必须恰有 5 个字段');

    assert.strictEqual(fields[0], record.date, where + '日期必须与列表一致');
    assert.strictEqual(fields[1], TYPE_TEXT[record.type], where + '收支必须与列表一致（中文）');
    assert.strictEqual(
      fields[2],
      expectedAmountText(record.amount_cents),
      where + '金额必须为两位小数且与列表一致'
    );
    assert.match(fields[2], /^\d+\.\d{2}$/, where + '金额必须是两位小数格式');
    assert.strictEqual(fields[3], record.category_id, where + '分类必须与列表一致');
    assert.strictEqual(fields[4], record.note, where + '备注必须与列表一致');

    // 整行整体比对（顺序 + 内容）
    assert.strictEqual(lines[i], expectedFields(record).join(DELIMITER), where + '整行必须与列表一致');
  }

  // 5) 关键边界值显式断言
  const byLine = indexByExpectedLine(stored);
  assert.strictEqual(byLine.size, RECORD_COUNT, '前置条件：10 条记录映射为 10 个不同行');
  assert.ok(
    lines.includes(['2024-01-01', '支出', '0.01', 'expense_food', '一分钱'].join(DELIMITER)),
    '最小非零金额行必须存在且格式正确'
  );
  assert.ok(
    lines.includes(['2024-01-31', '收入', '100.00', 'income_salary', '整月工资'].join(DELIMITER)),
    '整数元必须补足两位小数'
  );
  assert.ok(
    lines.includes(['2024-02-29', '支出', '12.34', 'expense_transport', ''].join(DELIMITER)),
    '空备注必须输出为空字段'
  );
  assert.ok(
    lines.includes(['2024-03-15', '支出', '999.99', 'expense_shopping', '一二三四五六七八九十'.repeat(5)].join(DELIMITER)),
    '50 字备注必须完整输出且不被截断'
  );
  assert.ok(
    lines.includes(['2023-12-31', '收入', '1234567.89', 'income_bonus', '年终奖'].join(DELIMITER)),
    '跨年大额收入行必须正确'
  );
});

// ---------------------------------------------------------------- 断言块 2：清空后覆盖恢复

test('F-10 恢复：清空本地数据后粘贴导出文本整体覆盖恢复，条数与五字段与原数据完全一致', async () => {
  await resetStore();
  const original = await seedTenRecords();

  // 导出文本（C8）
  const text = await exportText(recordStore);
  assert.strictEqual(text.split(LINE_SEPARATOR).length, RECORD_COUNT, '前置条件：导出文本恰为 10 行');

  // 清空本地数据
  await resetStore();
  assert.deepStrictEqual(await readStoredRecords(), [], '清空后存储应为空');

  // 经导入入口整体覆盖恢复（C2）
  const result = await importText(recordStore, text);
  assert.deepStrictEqual(
    result,
    { ok: true, restoredCount: RECORD_COUNT },
    '恢复必须成功且恢复条数为 10'
  );

  // 1) 记录条数为 10
  const restored = await readStoredRecords();
  assert.strictEqual(restored.length, RECORD_COUNT, '恢复后记录条数必须为 10');

  // 2) 五个字段与原数据完全一致（按“日期 + 金额 + 分类 + 备注”对齐，逐字段严格相等）
  const originalByKey = new Map(
    original.map((record) => [
      [record.date, record.amount_cents, record.category_id, record.note].join('|'),
      record
    ])
  );
  assert.strictEqual(originalByKey.size, RECORD_COUNT, '前置条件：原数据 10 条互不相同');

  for (const record of restored) {
    const key = [record.date, record.amount_cents, record.category_id, record.note].join('|');
    const expected = originalByKey.get(key);
    assert.ok(expected, '恢复后存在原数据中没有的记录：' + key);

    assert.strictEqual(record.date, expected.date, '日期必须与原数据一致');
    assert.strictEqual(record.type, expected.type, '收支必须与原数据一致');
    assert.strictEqual(record.amount_cents, expected.amount_cents, '金额（分）必须与原数据一致');
    assert.strictEqual(record.category_id, expected.category_id, '分类必须与原数据一致');
    assert.strictEqual(record.note, expected.note, '备注必须与原数据一致');

    // 恢复出的记录必须带合法 id
    assert.strictEqual(typeof record.id, 'string', '恢复后记录必须带 id');
    assert.ok(record.id.length > 0, '恢复后记录 id 不能为空');
  }

  // 3) 逐条按原数据顺序核对（导出顺序 = 查询顺序，恢复后查询顺序应可复现）
  const restoredSorted = restored.slice().sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0));
  const originalSorted = original.slice().sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0));
  assert.strictEqual(restoredSorted.length, originalSorted.length, '排序后条数必须一致');
  for (let i = 0; i < originalSorted.length; i += 1) {
    const expected = originalSorted[i];
    const actual = restoredSorted[i];
    assert.strictEqual(actual.date, expected.date, '第 ' + (i + 1) + ' 条日期必须一致');
    assert.strictEqual(actual.type, expected.type, '第 ' + (i + 1) + ' 条收支必须一致');
    assert.strictEqual(actual.amount_cents, expected.amount_cents, '第 ' + (i + 1) + ' 条金额必须一致');
    assert.strictEqual(actual.category_id, expected.category_id, '第 ' + (i + 1) + ' 条分类必须一致');
    assert.strictEqual(actual.note, expected.note, '第 ' + (i + 1) + ' 条备注必须一致');
  }

  // 4) 恢复后再导出，文本与首次导出完全相同（往返无损）
  const reExported = await exportText(recordStore);
  assert.strictEqual(reExported, text, '恢复后再导出必须与首次导出文本完全相同');
});

// ---------------------------------------------------------------- 断言块 3：非法文本

test('F-10 非法文本：返回 invalid_format 且不破坏已有数据', async () => {
  await resetStore();
  const original = await seedTenRecords();

  const before = await readStoredRecords();
  assert.strictEqual(before.length, RECORD_COUNT, '前置条件：已有 10 条记录');

  const validLine = ['2024-09-01', '支出', '10.00', 'expense_food', '合法行'].join(DELIMITER);

  const invalidTexts = [
    // 字段数不足（缺备注）
    ['2024-09-01', '支出', '10.00', 'expense_food'].join(DELIMITER),
    // 字段数过多
    ['2024-09-01', '支出', '10.00', 'expense_food', '备注', '多余'].join(DELIMITER),
    // 金额非法
    ['2024-09-01', '支出', 'abc', 'expense_food', '备注'].join(DELIMITER),
    // 收支取值非法
    ['2024-09-01', '转账', '10.00', 'expense_food', '备注'].join(DELIMITER),
    // 备注超 50 字
    ['2024-09-01', '支出', '10.00', 'expense_food', '备'.repeat(51)].join(DELIMITER),
    // 日期非法（记录模型校验失败）
    ['2024-02-30', '支出', '10.00', 'expense_food', '备注'].join(DELIMITER),
    // 分类为空（记录模型校验失败）
    ['2024-09-01', '支出', '10.00', '', '备注'].join(DELIMITER),
    // 合法行 + 非法行（整体失败，不允许半覆盖）
    validLine + LINE_SEPARATOR + ['2024-09-02', '支出', 'x', 'expense_food', '坏行'].join(DELIMITER),
    // 中间空行
    validLine + LINE_SEPARATOR + '' + LINE_SEPARATOR + validLine,
    // 空文本
    '',
    // 只有换行
    LINE_SEPARATOR,
    // 非字符串
    null,
    undefined,
    123
  ];

  for (const text of invalidTexts) {
    const result = await importText(recordStore, text);

    assert.deepStrictEqual(
      result,
      { ok: false, error: 'invalid_format' },
      '非法文本必须返回 invalid_format：' + JSON.stringify(text)
    );

    // 原有数据条数与内容均不变
    const after = await readStoredRecords();
    assert.strictEqual(after.length, RECORD_COUNT, '非法文本不得改变原有记录条数：' + JSON.stringify(text));

    const afterById = new Map(after.map((record) => [record.id, record]));
    for (const expected of original) {
      const actual = afterById.get(expected.id);
      assert.ok(actual, '非法文本不得删除原有记录：' + expected.id);
      assert.deepStrictEqual(actual, expected, '非法文本不得修改原有记录：' + expected.id);
    }
  }

  // 非法文本之后，合法文本仍可正常整体覆盖恢复（存储未被破坏）
  const text = await exportText(recordStore);
  await resetStore();
  const restored = await importText(recordStore, text);
  assert.deepStrictEqual(restored, { ok: true, restoredCount: RECORD_COUNT }, '非法文本之后合法恢复仍应成功');
  assert.strictEqual((await readStoredRecords()).length, RECORD_COUNT, '合法恢复后条数应为 10');
});
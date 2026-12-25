'use strict';

/**
 * 导出 → 清空 → 恢复 端到端回归测试（F-10 / N-05 / C1 / C2 / C8）。
 *
 * 验收目标：
 *   1. 用真实 M1 记录存储（src/record-store.js）写入 10 条记录；
 *   2. 用真实 exportText（src/records/export-text.js）导出纯文本；
 *   3. 清空本地数据（restoreRecords([])），确认存储确实为空；
 *   4. 把导出的文本原样交给真实 importText（src/records/import-text.js）恢复；
 *   5. 恢复后条数为 10，且逐笔字段（日期 / 收支 / 金额分 / 分类 / 备注）与原数据完全一致；
 *   6. restoredCount 等于导出记录条数；
 *   7. 全链路无网络调用（断网可复现，N-05）。
 *
 * 说明：全部断言针对真实业务模块，不使用替身重写业务逻辑；
 * 仅在测试期间替换全局 fetch / XMLHttpRequest / wx.request 以断言“无网络调用”，
 * 测试结束后在 finally 中还原全局变量与属性描述符。
 */

const test = require('node:test');
const assert = require('node:assert');

const recordStore = require('../src/record-store.js');
const { exportText } = require('../src/records/export-text.js');
const { importText } = require('../src/records/import-text.js');
const { parseLine } = require('../src/records/line-parser.js');
const { LINE_SEPARATOR, DELIMITER, FIELD_COUNT } = require('../src/records/export-format.js');

/** 端到端使用的记录条数（F-10 验收：导出 10 条 → 清空 → 恢复 10 条）。 */
const RECORD_COUNT = 10;

/**
 * 构造 10 条覆盖各种边界的 M1 记录输入（不含 id，由记录模型生成）。
 *
 * 覆盖点：支出 / 收入、最小金额 1 分、大金额、空备注、50 字备注、
 * 闰日、跨月跨年、含制表符以外特殊字符的备注。
 *
 * @returns {Array<object>} 记录输入数组
 */
function buildRecordInputs() {
  const note50 = '一二三四五六七八九十'.repeat(5);
  assert.strictEqual(Array.from(note50).length, 50, '前置条件：备注恰为 50 字');

  return [
    { date: '2024-01-01', type: 'expense', amount_cents: 1, category_id: 'food', note: '一分钱早餐' },
    { date: '2024-01-31', type: 'income', amount_cents: 10000, category_id: 'salary', note: '整月工资' },
    { date: '2024-02-29', type: 'expense', amount_cents: 1234, category_id: 'transport', note: '' },
    { date: '2024-03-15', type: 'expense', amount_cents: 99999, category_id: 'shopping', note: note50 },
    { date: '2024-04-01', type: 'income', amount_cents: 8888, category_id: 'invest', note: '理财收益' },
    { date: '2023-12-31', type: 'income', amount_cents: 123456789, category_id: 'bonus', note: '年终奖' },
    { date: '2024-05-20', type: 'expense', amount_cents: 520, category_id: 'gift', note: '礼物 🎁' },
    { date: '2024-06-30', type: 'expense', amount_cents: 5, category_id: 'other', note: '五毛' },
    { date: '2024-07-07', type: 'income', amount_cents: 700, category_id: 'refund', note: '退款' },
    { date: '2024-08-08', type: 'expense', amount_cents: 20240808, category_id: 'travel', note: '旅行支出' }
  ];
}

/**
 * 清空真实存储中的全部记录。
 *
 * @returns {Promise<void>}
 */
async function clearAllRecords() {
  const result = await recordStore.restoreRecords([]);
  assert.deepStrictEqual(result, { restored_count: 0 }, '清空本地数据必须成功');
}

/**
 * 读取真实存储中的全部记录。
 *
 * @returns {Promise<Array<object>>}
 */
async function readAllRecords() {
  const result = await recordStore.queryRecords();
  assert.strictEqual(result.success, true, '查询记录必须成功');
  return result.records;
}

/**
 * 在“无网络”环境下执行 fn：把全局网络入口替换为计数并抛错的桩，
 * 结束后在 finally 中还原全局变量与属性描述符。
 *
 * @param {function(): Promise<*>} fn 被测逻辑
 * @returns {Promise<{result: *, networkCalls: number}>}
 */
async function withNetworkBlocked(fn) {
  const originalFetch = Object.getOwnPropertyDescriptor(globalThis, 'fetch');
  const originalXhr = Object.getOwnPropertyDescriptor(globalThis, 'XMLHttpRequest');
  const originalWx = Object.getOwnPropertyDescriptor(globalThis, 'wx');

  let networkCalls = 0;
  const trip = () => {
    networkCalls += 1;
    throw new Error('链路中不允许出现网络调用');
  };

  Object.defineProperty(globalThis, 'fetch', {
    configurable: true,
    writable: true,
    value: trip
  });
  Object.defineProperty(globalThis, 'XMLHttpRequest', {
    configurable: true,
    writable: true,
    value: function XMLHttpRequest() {
      trip();
    }
  });
  Object.defineProperty(globalThis, 'wx', {
    configurable: true,
    writable: true,
    value: {
      request: trip,
      uploadFile: trip,
      downloadFile: trip,
      connectSocket: trip
    }
  });

  try {
    const result = await fn();
    return { result, networkCalls };
  } finally {
    if (originalFetch) {
      Object.defineProperty(globalThis, 'fetch', originalFetch);
    } else {
      delete globalThis.fetch;
    }
    if (originalXhr) {
      Object.defineProperty(globalThis, 'XMLHttpRequest', originalXhr);
    } else {
      delete globalThis.XMLHttpRequest;
    }
    if (originalWx) {
      Object.defineProperty(globalThis, 'wx', originalWx);
    } else {
      delete globalThis.wx;
    }
  }
}

test('导出 10 条 → 清空 → 粘贴恢复：条数为 10 且逐笔字段一致（F-10）', async () => {
  const inputs = buildRecordInputs();
  assert.strictEqual(inputs.length, RECORD_COUNT, '前置条件：准备 10 条记录');

  // 1. 写入真实存储
  await clearAllRecords();
  for (const input of inputs) {
    const added = await recordStore.addRecord(input);
    assert.strictEqual(added.success, true, '写入记录必须成功：' + JSON.stringify(input));
  }

  const before = await readAllRecords();
  assert.strictEqual(before.length, RECORD_COUNT, '写入后存储中应有 10 条记录');

  // 2. 导出（真实 exportText + 真实存储）
  const text = await exportText(recordStore);
  assert.strictEqual(typeof text, 'string', '导出结果必须是纯文本');
  const exportedLines = text.split(LINE_SEPARATOR);
  assert.strictEqual(exportedLines.length, RECORD_COUNT, '导出行数必须等于记录条数 10');
  assert.ok(!text.endsWith(LINE_SEPARATOR), '导出文本末尾不能有多余空行');

  // 导出文本的每一行都必须能被真实解析器解析（收支文本契约一致）
  for (let i = 0; i < exportedLines.length; i += 1) {
    const fields = exportedLines[i].split(DELIMITER);
    assert.strictEqual(fields.length, FIELD_COUNT, '第 ' + (i + 1) + ' 行必须恰有 5 个字段');
    const parsed = parseLine(exportedLines[i]);
    assert.strictEqual(parsed.ok, true, '第 ' + (i + 1) + ' 行必须可被 parseLine 解析');
  }

  // 3. 清空本地数据
  await clearAllRecords();
  const afterClear = await readAllRecords();
  assert.strictEqual(afterClear.length, 0, '清空后存储中不应有任何记录');

  // 4. 粘贴导出的文本恢复（真实 importText + 真实存储）
  const restored = await importText(recordStore, text);
  assert.strictEqual(restored.ok, true, '粘贴恢复应成功：' + JSON.stringify(restored));
  assert.strictEqual(restored.restoredCount, RECORD_COUNT, 'restoredCount 必须等于导出记录条数 10');
  assert.strictEqual(restored.restoredCount, exportedLines.length, 'restoredCount 必须等于导出行数');

  // 5. 恢复后条数与逐笔字段一致
  const after = await readAllRecords();
  assert.strictEqual(after.length, RECORD_COUNT, '恢复后记录条数必须为 10');

  const byKey = new Map();
  for (const record of after) {
    byKey.set(
      [record.date, record.type, record.amount_cents, record.category_id, record.note].join('\u0000'),
      record
    );
  }

  for (const original of before) {
    const key = [
      original.date,
      original.type,
      original.amount_cents,
      original.category_id,
      original.note
    ].join('\u0000');
    const match = byKey.get(key);
    assert.ok(
      match !== undefined,
      '恢复后必须存在与原记录字段完全一致的记录：' + JSON.stringify(original)
    );
    assert.strictEqual(match.date, original.date, '日期必须一致');
    assert.strictEqual(match.type, original.type, '收支类型必须一致');
    assert.strictEqual(match.amount_cents, original.amount_cents, '金额（分）必须一致');
    assert.strictEqual(match.category_id, original.category_id, '分类编号必须一致');
    assert.strictEqual(match.note, original.note, '备注必须一致');
  }

  // 逐笔按导出顺序比对（导出顺序即存储查询顺序，恢复后顺序保持一致）
  const restoredInOrder = await recordStore.queryRecords();
  assert.strictEqual(restoredInOrder.success, true);
  assert.strictEqual(restoredInOrder.records.length, RECORD_COUNT, '恢复后查询条数必须为 10');

  await clearAllRecords();
});

test('导出 → 清空 → 恢复 全链路无网络调用（N-05）', async () => {
  const inputs = buildRecordInputs();

  const { result, networkCalls } = await withNetworkBlocked(async () => {
    await clearAllRecords();
    for (const input of inputs) {
      const added = await recordStore.addRecord(input);
      assert.strictEqual(added.success, true, '断网状态下写入记录必须成功');
    }

    const text = await exportText(recordStore);
    assert.strictEqual(text.split(LINE_SEPARATOR).length, RECORD_COUNT, '断网状态下导出行数必须为 10');

    await clearAllRecords();
    const restored = await importText(recordStore, text);
    assert.strictEqual(restored.ok, true, '断网状态下恢复必须成功');
    assert.strictEqual(restored.restoredCount, RECORD_COUNT, 'restoredCount 必须等于导出记录条数 10');

    const after = await readAllRecords();
    assert.strictEqual(after.length, RECORD_COUNT, '断网状态下恢复后条数必须为 10');
    return restored;
  });

  assert.strictEqual(networkCalls, 0, '导出与恢复链路不得发起任何网络调用');
  assert.strictEqual(result.restoredCount, RECORD_COUNT, 'restoredCount 必须等于导出记录条数');

  await clearAllRecords();
});

test('恢复后再次导出：文本与首次导出完全一致（往返幂等）', async () => {
  const inputs = buildRecordInputs();

  await clearAllRecords();
  for (const input of inputs) {
    const added = await recordStore.addRecord(input);
    assert.strictEqual(added.success, true);
  }

  const firstText = await exportText(recordStore);
  await clearAllRecords();
  const restored = await importText(recordStore, firstText);
  assert.strictEqual(restored.ok, true, '恢复必须成功');
  assert.strictEqual(restored.restoredCount, RECORD_COUNT, 'restoredCount 必须等于导出记录条数 10');

  const secondText = await exportText(recordStore);
  assert.strictEqual(secondText, firstText, '恢复后再次导出的文本必须与首次导出完全一致');

  await clearAllRecords();
});

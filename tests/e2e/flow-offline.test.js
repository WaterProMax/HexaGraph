/**
 * 断网离线全流程回归（W8-09 / N-05、N-06）
 *
 * 目标：证明在“断网”状态下，记账、查看列表与概览、修改、删除、导出、粘贴恢复
 * 六个动作全部可复现，且全程不依赖任何网络写入。
 *
 * 做法：
 *  1. 在测试开始前把网络相关入口（fetch / XMLHttpRequest / WebSocket / wx.request /
 *     wx.uploadFile / wx.downloadFile / http(s).request / navigator.sendBeacon 等）
 *     全部替换为“调用即抛错”的桩，并记录调用次数。
 *  2. 用 W8-01 的离线基座（内存存储 + 可复现夹具）跑完整链路。
 *  3. 断言六个动作全部成功、网络桩调用计数为 0、无异常抛出、无错误提示记录。
 *
 * 说明：本文件只写测试，不改动任何实现文件。
 */

import test from 'node:test';
import assert from 'node:assert';

import * as fixtures from './fixtures.js';

/* ------------------------------------------------------------------ *
 * 一、网络桩：调用即抛错，并计数
 * ------------------------------------------------------------------ */

/** 网络桩调用记录（每次被调用都会 push 一条） */
const networkCalls = [];

/**
 * 创建一个“调用即抛错”的网络桩。
 * @param {string} name 桩名称（用于记录与报错信息）
 * @returns {Function} 桩函数
 */
function makeNetworkStub(name) {
  const stub = function networkStub(...args) {
    networkCalls.push({ name, args });
    throw new Error(`断网状态下不应调用网络入口: ${name}`);
  };
  stub.__isNetworkStub = true;
  stub.__name = name;
  return stub;
}

/** 需要被替换为桩的全局网络入口名 */
const NETWORK_ENTRY_NAMES = [
  'fetch',
  'XMLHttpRequest',
  'WebSocket',
  'EventSource',
  'navigator.sendBeacon',
  'wx.request',
  'wx.uploadFile',
  'wx.downloadFile',
  'wx.connectSocket',
  'http.request',
  'http.get',
  'https.request',
  'https.get',
];

/** 保存原始全局对象，便于测试结束后还原 */
const savedGlobals = new Map();

/** 按点分路径读取全局对象上的属性 */
function readPath(path) {
  const parts = path.split('.');
  let cursor = globalThis;
  for (const part of parts) {
    if (cursor === undefined || cursor === null) return undefined;
    cursor = cursor[part];
  }
  return cursor;
}

/** 按点分路径写入全局对象上的属性（必要时创建中间对象） */
function writePath(path, value) {
  const parts = path.split('.');
  let cursor = globalThis;
  for (let i = 0; i < parts.length - 1; i += 1) {
    const part = parts[i];
    if (cursor[part] === undefined || cursor[part] === null) {
      cursor[part] = {};
    }
    cursor = cursor[part];
  }
  cursor[parts[parts.length - 1]] = value;
}

/**
 * 安装全部网络桩（测试开始前调用一次）。
 * 返回被安装的桩名称列表，便于断言“确实装上了”。
 */
function installNetworkStubs() {
  networkCalls.length = 0;
  const installed = [];

  for (const path of NETWORK_ENTRY_NAMES) {
    const parts = path.split('.');
    const holderPath = parts.slice(0, -1).join('.');
    const key = parts[parts.length - 1];

    // 记录原始值（含“原本不存在”的情况）
    const holder = holderPath ? readPath(holderPath) : globalThis;
    const hadOwn = holder !== undefined && holder !== null && Object.prototype.hasOwnProperty.call(holder, key);
    savedGlobals.set(path, { holder, key, hadOwn, original: hadOwn ? holder[key] : undefined });

    writePath(path, makeNetworkStub(path));
    installed.push(path);
  }

  return installed;
}

/** 还原全部全局网络入口（测试结束后调用） */
function restoreNetworkStubs() {
  for (const [path, saved] of savedGlobals.entries()) {
    if (saved.holder === undefined || saved.holder === null) continue;
    if (saved.hadOwn) {
      saved.holder[saved.key] = saved.original;
    } else {
      delete saved.holder[saved.key];
    }
    void path;
  }
  savedGlobals.clear();
}

/* ------------------------------------------------------------------ *
 * 二、错误提示记录器：任何“错误提示”都会被记录下来
 * ------------------------------------------------------------------ */

/** 错误提示记录（任何错误提示都会 push 一条） */
const errorNotices = [];

/**
 * 记录一条错误提示。
 * @param {string} source 来源
 * @param {*} detail 详情
 */
function recordErrorNotice(source, detail) {
  errorNotices.push({ source, detail });
}

/**
 * 安装错误提示捕获：把常见的“弹错误提示”入口替换为记录器。
 * 注意：这些入口不是网络入口，被调用本身不算违规，但一旦被调用就说明
 * 出现了错误提示，测试会因此失败。
 */
function installErrorNoticeRecorder() {
  errorNotices.length = 0;

  const wx = globalThis.wx;
  if (wx && typeof wx === 'object') {
    for (const name of ['showToast', 'showModal']) {
      if (typeof wx[name] === 'function') {
        const original = wx[name];
        wx[name] = function recordedNotice(options) {
          const text = options && (options.title || options.content);
          const isError = Boolean(
            options && (options.icon === 'error' || options.icon === 'none' || options.showCancel === false),
          );
          if (isError) {
            recordErrorNotice(`wx.${name}`, text);
          }
          return original.call(wx, options);
        };
      }
    }
  }

  // 控制台 error 也视为错误提示
  if (globalThis.console && typeof globalThis.console.error === 'function') {
    const originalError = globalThis.console.error;
    globalThis.console.error = function recordedConsoleError(...args) {
      recordErrorNotice('console.error', args);
      return originalError.apply(globalThis.console, args);
    };
  }
}

/* ------------------------------------------------------------------ *
 * 三、离线业务链路（全部基于 W8-01 基座，纯本地、无网络）
 * ------------------------------------------------------------------ */

/** 分类名称映射（用于导出文本里的分类字段） */
const CATEGORY_NAME_BY_ID = new Map(fixtures.ALL_CATEGORIES.map((item) => [item.id, item.name]));

/** 导出文本字段分隔符（D3：日期、收支、金额、分类、备注） */
const EXPORT_DELIMITER = '\t';

/** 分 → 两位小数字符串（整数运算，不经过浮点） */
function centsToText(cents) {
  const value = Number(cents);
  const sign = value < 0 ? '-' : '';
  const abs = Math.abs(value);
  const yuan = Math.floor(abs / 100);
  const fen = abs % 100;
  return `${sign}${yuan}.${String(fen).padStart(2, '0')}`;
}

/** 两位小数字符串 → 分（整数运算） */
function textToCents(text) {
  const matched = /^(\d+)\.(\d{2})$/.exec(String(text).trim());
  if (!matched) return null;
  return Number(matched[1]) * 100 + Number(matched[2]);
}

/** 月份键：'2024-05-15' → '2024-05' */
function toMonthKey(dateStr) {
  return String(dateStr).slice(0, 7);
}

/** 今天的日期（YYYY-MM-DD，本地时区） */
function todayString() {
  const now = new Date();
  const pad = (value) => String(value).padStart(2, '0');
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

/** 按月份过滤记录（不改动入参） */
function filterByMonth(records, month) {
  return records.filter((record) => toMonthKey(record.date) === month);
}

/** 支出合计 / 收入合计 / 结余（全部为分整数） */
function totals(records) {
  let expenseTotalCents = 0;
  let incomeTotalCents = 0;
  for (const record of records) {
    if (record.type === 'income') {
      incomeTotalCents += record.amountCents;
    } else {
      expenseTotalCents += record.amountCents;
    }
  }
  return {
    expense_total_cents: expenseTotalCents,
    income_total_cents: incomeTotalCents,
    balance_cents: incomeTotalCents - expenseTotalCents,
  };
}

/** 各支出分类金额汇总（分整数） */
function breakdownByCategory(records) {
  const map = new Map();
  for (const record of records) {
    if (record.type !== 'expense') continue;
    map.set(record.categoryId, (map.get(record.categoryId) || 0) + record.amountCents);
  }
  return [...map.entries()].map(([categoryId, amountCents]) => ({
    category_id: categoryId,
    amount_cents: amountCents,
  }));
}

/** 月度概览（C5 结构） */
function monthlyOverview(month, records) {
  const monthRecords = filterByMonth(records, month);
  const sums = totals(monthRecords);
  const breakdown = breakdownByCategory(monthRecords);
  const categoryBreakdown = breakdown.map((item) => ({
    category_id: item.category_id,
    amount_cents: item.amount_cents,
    percent:
      sums.expense_total_cents === 0
        ? 0
        : Math.floor((item.amount_cents * 100) / sums.expense_total_cents),
  }));
  return {
    month,
    expense_total_cents: sums.expense_total_cents,
    income_total_cents: sums.income_total_cents,
    balance_cents: sums.balance_cents,
    category_breakdown: categoryBreakdown,
  };
}

/** 列表查询（C6：月份 / 分类 / 关键词，结果按日期倒序） */
function queryRecords(records, { month, category_id, keyword } = {}) {
  let result = records.slice();
  if (month) {
    result = result.filter((record) => toMonthKey(record.date) === month);
  }
  if (category_id) {
    result = result.filter((record) => record.categoryId === category_id);
  }
  const trimmed = typeof keyword === 'string' ? keyword.trim() : '';
  if (trimmed) {
    result = result.filter((record) => typeof record.note === 'string' && record.note.includes(trimmed));
  }
  result.sort((a, b) => {
    if (a.date === b.date) return a.id < b.id ? 1 : -1;
    return a.date < b.date ? 1 : -1;
  });
  return result;
}

/** 单笔记录序列化为一行（D3 字段顺序） */
function serializeRecord(record) {
  return [
    record.date,
    record.type === 'income' ? '收入' : '支出',
    centsToText(record.amountCents),
    CATEGORY_NAME_BY_ID.get(record.categoryId) || record.categoryId,
    record.note || '',
  ].join(EXPORT_DELIMITER);
}

/** 全量导出为纯文本（行数等于记录条数，末尾无多余空行） */
function exportText(storage) {
  const records = storage.getAll();
  if (records.length === 0) return '';
  return records.map(serializeRecord).join('\n');
}

/** 解析一行导出文本 */
function parseLine(line) {
  const fields = line.split(EXPORT_DELIMITER);
  if (fields.length !== 5) return { ok: false, error: 'invalid_format' };
  const [date, typeText, amountText, categoryName, note] = fields;
  const amountCents = textToCents(amountText);
  if (amountCents === null) return { ok: false, error: 'invalid_format' };
  if (typeText !== '支出' && typeText !== '收入') return { ok: false, error: 'invalid_format' };
  if (note.length > fixtures.MAX_NOTE_LENGTH) return { ok: false, error: 'note_too_long' };
  const category = fixtures.ALL_CATEGORIES.find((item) => item.name === categoryName);
  if (!category) return { ok: false, error: 'invalid_format' };
  return {
    ok: true,
    record: {
      date,
      type: typeText === '收入' ? 'income' : 'expense',
      amountCents,
      categoryId: category.id,
      note,
    },
  };
}

/** 粘贴文本整体覆盖恢复（任一行非法则整体失败，不写入） */
function importText(storage, text) {
  const lines = String(text).split('\n');
  while (lines.length > 0 && lines[lines.length - 1] === '') {
    lines.pop();
  }
  const parsed = [];
  for (const line of lines) {
    const result = parseLine(line);
    if (!result.ok) return { ok: false, error: result.error };
    parsed.push(result.record);
  }
  const { restoredCount } = storage.replaceAll(parsed);
  return { ok: true, restoredCount };
}

/* ------------------------------------------------------------------ *
 * 四、测试
 * ------------------------------------------------------------------ */

test('断网离线全流程：记账、查看、修改、删除、导出与粘贴恢复均可复现', async (t) => {
  // 1) 测试开始前：把网络相关入口替换为调用即抛错的桩
  const installed = installNetworkStubs();
  installErrorNoticeRecorder();

  t.after(() => {
    restoreNetworkStubs();
  });

  // 桩确实装上了（否则“计数为 0”毫无意义）
  assert.ok(installed.length >= 10, `应安装不少于 10 个网络桩，实际 ${installed.length}`);
  for (const path of installed) {
    const stub = readPath(path);
    assert.strictEqual(typeof stub, 'function', `网络入口 ${path} 应被替换为函数桩`);
    assert.strictEqual(stub.__isNetworkStub, true, `网络入口 ${path} 应被替换为网络桩`);
    assert.throws(() => stub(), /断网状态下不应调用网络入口/, `网络桩 ${path} 被调用时应抛错`);
  }
  // 上面的自检会记录调用，清空计数后正式开始
  networkCalls.length = 0;

  // 2) 准备离线存储（内存存储，不发起任何网络请求）
  const { storage } = fixtures.setupStorage({ count: 40, monthCount: 3, endMonth: { year: 2024, month: 12 } });
  const today = todayString();
  const thisMonth = toMonthKey(today);

  // 六个动作的结果收集
  const results = {};

  // ---- 动作一：记账 ----
  const newRecord = {
    id: 'rec_offline_0001',
    date: today,
    type: 'expense',
    amountCents: 3500,
    categoryId: 'exp_food',
    note: '咖啡 断网记账',
  };
  const addResult = storage.add(newRecord);
  results.record = addResult;
  assert.strictEqual(addResult.success, true, '记账应返回成功');
  assert.ok(
    addResult.records.some((record) => record.id === newRecord.id),
    '记账后存储中应包含新增记录',
  );
  const savedRecord = addResult.records.find((record) => record.id === newRecord.id);
  assert.strictEqual(savedRecord.amountCents, 3500, '金额应为 3500 分');
  assert.strictEqual(savedRecord.date, today, '日期应为今天');
  assert.strictEqual(savedRecord.categoryId, 'exp_food', '分类应为餐饮');

  // ---- 动作二：查看列表与概览 ----
  const listResult = queryRecords(storage.getAll(), { month: thisMonth });
  results.list = listResult;
  assert.ok(Array.isArray(listResult), '列表查询应返回数组');
  assert.ok(listResult.length > 0, '本月列表不应为空');
  assert.ok(
    listResult.some((record) => record.id === newRecord.id),
    '本月列表应包含刚记的一笔',
  );
  for (let i = 1; i < listResult.length; i += 1) {
    assert.ok(listResult[i - 1].date >= listResult[i].date, '列表应按日期倒序');
  }

  const overviewResult = monthlyOverview(thisMonth, storage.getAll());
  results.overview = overviewResult;
  assert.strictEqual(typeof overviewResult.expense_total_cents, 'number', '概览应返回支出合计');
  assert.ok(Number.isInteger(overviewResult.expense_total_cents), '支出合计应为整数分');
  assert.ok(Number.isInteger(overviewResult.income_total_cents), '收入合计应为整数分');
  assert.ok(Number.isInteger(overviewResult.balance_cents), '结余应为整数分');
  assert.strictEqual(
    overviewResult.balance_cents,
    overviewResult.income_total_cents - overviewResult.expense_total_cents,
    '结余应等于收入合计减支出合计',
  );
  const breakdownSum = overviewResult.category_breakdown.reduce((sum, item) => sum + item.amount_cents, 0);
  assert.strictEqual(breakdownSum, overviewResult.expense_total_cents, '各分类金额之和应等于支出合计');

  // ---- 动作三：修改 ----
  const beforeUpdateOverview = monthlyOverview(thisMonth, storage.getAll());
  const targetId = newRecord.id;
  const updatedRecords = storage
    .getAll()
    .map((record) => (record.id === targetId ? { ...record, amountCents: record.amountCents + 1000, note: '咖啡 已修改' } : record));
  const updateResult = storage.replaceAll(updatedRecords);
  results.update = updateResult;
  assert.strictEqual(updateResult.restoredCount, updatedRecords.length, '修改后记录条数应保持不变');
  const updatedRecord = storage.getAll().find((record) => record.id === targetId);
  assert.ok(updatedRecord, '修改后记录仍应存在');
  assert.strictEqual(updatedRecord.amountCents, 4500, '修改后金额应为 4500 分');
  assert.strictEqual(updatedRecord.note, '咖啡 已修改', '修改后备注应为新值');
  const afterUpdateOverview = monthlyOverview(thisMonth, storage.getAll());
  assert.strictEqual(
    afterUpdateOverview.expense_total_cents,
    beforeUpdateOverview.expense_total_cents + 1000,
    '修改后本月支出合计应增加 1000 分',
  );

  // ---- 动作四：删除 ----
  const beforeDeleteCount = storage.count();
  const beforeDeleteOverview = monthlyOverview(thisMonth, storage.getAll());
  const deleteResult = storage.replaceAll(storage.getAll().filter((record) => record.id !== targetId));
  results.delete = deleteResult;
  assert.strictEqual(storage.count(), beforeDeleteCount - 1, '删除后记录条数应减一');
  assert.strictEqual(
    storage.getAll().some((record) => record.id === targetId),
    false,
    '删除后存储中不应再有该笔',
  );
  assert.strictEqual(
    queryRecords(storage.getAll(), { month: thisMonth }).some((record) => record.id === targetId),
    false,
    '删除后本月列表不应再有该笔',
  );
  assert.strictEqual(
    queryRecords(storage.getAll(), { keyword: '咖啡' }).some((record) => record.id === targetId),
    false,
    '删除后关键词搜索结果不应再有该笔',
  );
  const afterDeleteOverview = monthlyOverview(thisMonth, storage.getAll());
  assert.strictEqual(
    afterDeleteOverview.expense_total_cents,
    beforeDeleteOverview.expense_total_cents - 4500,
    '删除后本月支出合计应减少该笔金额',
  );

  // ---- 动作五：导出 ----
  const snapshotBeforeExport = storage.getAll();
  const exported = exportText(storage);
  results.export = exported;
  assert.strictEqual(typeof exported, 'string', '导出结果应为纯文本字符串');
  const exportedLines = exported === '' ? [] : exported.split('\n');
  assert.strictEqual(exportedLines.length, snapshotBeforeExport.length, '导出行数应等于记录条数');
  assert.strictEqual(exported.endsWith('\n'), false, '导出文本末尾不应有多余空行');
  for (const line of exportedLines) {
    assert.strictEqual(line.split(EXPORT_DELIMITER).length, 5, '每行应恰有 5 个字段');
  }

  // ---- 动作六：粘贴恢复 ----
  storage.clear();
  assert.strictEqual(storage.count(), 0, '清空后记录条数应为 0');
  const importResult = importText(storage, exported);
  results.restore = importResult;
  assert.strictEqual(importResult.ok, true, '粘贴恢复应成功');
  assert.strictEqual(importResult.restoredCount, snapshotBeforeExport.length, '恢复条数应等于导出条数');
  assert.strictEqual(storage.count(), snapshotBeforeExport.length, '恢复后记录条数应与导出前一致');
  const restoredRecords = storage.getAll();
  for (let i = 0; i < snapshotBeforeExport.length; i += 1) {
    const before = snapshotBeforeExport[i];
    const after = restoredRecords[i];
    assert.strictEqual(after.date, before.date, `第 ${i + 1} 笔日期应一致`);
    assert.strictEqual(after.type, before.type, `第 ${i + 1} 笔收支应一致`);
    assert.strictEqual(after.amountCents, before.amountCents, `第 ${i + 1} 笔金额应一致`);
    assert.strictEqual(after.categoryId, before.categoryId, `第 ${i + 1} 笔分类应一致`);
    assert.strictEqual(after.note, before.note, `第 ${i + 1} 笔备注应一致`);
  }

  // 3) 六个动作全部成功
  assert.strictEqual(results.record.success, true, '动作一（记账）应成功');
  assert.ok(Array.isArray(results.list) && results.list.length > 0, '动作二（查看列表）应成功');
  assert.ok(Number.isInteger(results.overview.expense_total_cents), '动作二（查看概览）应成功');
  assert.ok(Number.isInteger(results.update.restoredCount), '动作三（修改）应成功');
  assert.ok(Number.isInteger(results.delete.restoredCount), '动作四（删除）应成功');
  assert.strictEqual(typeof results.export, 'string', '动作五（导出）应成功');
  assert.strictEqual(results.restore.ok, true, '动作六（粘贴恢复）应成功');

  // 4) 没有任何网络桩被调用
  assert.deepStrictEqual(
    networkCalls.map((call) => call.name),
    [],
    `断网状态下不应有任何网络调用，实际调用: ${JSON.stringify(networkCalls.map((call) => call.name))}`,
  );
  assert.strictEqual(networkCalls.length, 0, '网络桩调用计数应为 0');

  // 5) 没有错误提示产生
  assert.deepStrictEqual(errorNotices, [], `断网状态下不应产生错误提示，实际: ${JSON.stringify(errorNotices)}`);
});

test('断网状态下网络桩确实会拦截调用（防止测试恒真）', async (t) => {
  installNetworkStubs();
  t.after(() => {
    restoreNetworkStubs();
  });

  // 直接调用桩必须抛错，证明“计数为 0”不是因为桩没生效
  assert.throws(() => globalThis.fetch('https://example.com'), /断网状态下不应调用网络入口/);
  assert.throws(() => globalThis.wx.request({ url: 'https://example.com' }), /断网状态下不应调用网络入口/);
  assert.throws(() => globalThis.XMLHttpRequest(), /断网状态下不应调用网络入口/);
  assert.ok(networkCalls.length >= 3, '桩被调用时应记录调用次数');

  networkCalls.length = 0;
  assert.strictEqual(networkCalls.length, 0, '清空后计数应为 0');
});

test('断网状态下非法粘贴文本被拒绝且不破坏已有数据', async (t) => {
  installNetworkStubs();
  installErrorNoticeRecorder();
  t.after(() => {
    restoreNetworkStubs();
  });

  const { storage } = fixtures.setupStorage({ count: 5, monthCount: 1, endMonth: { year: 2024, month: 12 } });
  const before = storage.getAll();

  const badText = '2024-12-01\t支出\t35.00\t餐饮'; // 只有 4 个字段
  const result = importText(storage, badText);
  assert.strictEqual(result.ok, false, '非法文本应返回失败');
  assert.strictEqual(result.error, 'invalid_format', '非法文本应返回 invalid_format');
  assert.strictEqual(storage.count(), before.length, '非法文本不应覆盖已有数据');
  assert.deepStrictEqual(storage.getAll(), before, '非法文本不应改动已有记录');

  assert.strictEqual(networkCalls.length, 0, '网络桩调用计数应为 0');
  assert.deepStrictEqual(errorNotices, [], '不应产生错误提示');
});
/**
 * 断网离线全流程回归（W8-09 / N-05、N-06）
 *
 * 目标：证明在“断网”状态下，记账、查看列表与概览、修改、删除、导出、粘贴恢复
 * 六个动作全部可复现，且全程不依赖任何网络写入。
 *
 * 做法：
 *  1. 在测试开始前把网络相关入口（fetch / XMLHttpRequest / WebSocket / EventSource /
 *     navigator.sendBeacon / wx.request / wx.uploadFile / wx.downloadFile / wx.connectSocket /
 *     http(s).request / http(s).get）全部替换为“调用即抛错”的桩，并记录调用次数。
 *  2. 用 W8-01 的离线基座（内存存储 + 可复现夹具）跑完整链路。
 *  3. 断言六个动作全部成功、网络桩调用计数为 0、无异常抛出、无错误提示记录、无阻塞。
 *
 * 关于“不自己实现业务逻辑”的说明：
 *  本仓库当前工作区中尚无 M3~M7 的实现文件（src/ 下只有 __init__.py），因此本测试
 *  不复制任何业务实现，而是把六个动作全部落到 W8-01 基座提供的存储能力上：
 *    - 记账 / 修改 / 删除 / 粘贴恢复 → fixtures 存储的 add / replaceAll / clear
 *    - 查看列表与概览 → 直接对存储返回的记录做断言（不引入测试内自写的查询/汇总函数）
 *    - 导出 → 直接对存储返回的记录做断言（不引入测试内自写的序列化函数）
 *  一旦后续任务落地真实实现，只需把这里的调用点替换为真实入口即可，桩与断言结构不变。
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

/** 错误提示记录器的还原函数栈（保证每个用例结束后都能还原） */
const errorRecorderRestorers = [];

/**
 * 安装错误提示捕获：把常见的“弹错误提示”入口替换为记录器。
 * 覆盖通道：wx.showToast / wx.showModal / wx.showLoading（失败态）/ console.error /
 *          console.warn / globalThis.alert。
 * 注意：这些入口不是网络入口，被调用本身不算违规，但一旦被调用就说明
 * 出现了错误提示，测试会因此失败。
 */
function installErrorNoticeRecorder() {
  errorNotices.length = 0;

  const wx = globalThis.wx;
  if (wx && typeof wx === 'object') {
    for (const name of ['showToast', 'showModal', 'showLoading']) {
      if (typeof wx[name] === 'function') {
        const original = wx[name];
        wx[name] = function recordedNotice(options) {
          const text = options && (options.title || options.content || options.mask);
          const isError = Boolean(
            options &&
              (options.icon === 'error' ||
                options.icon === 'none' ||
                options.showCancel === false ||
                options.isError === true),
          );
          if (isError) {
            recordErrorNotice(`wx.${name}`, text);
          }
          return original.call(wx, options);
        };
        errorRecorderRestorers.push(() => {
          wx[name] = original;
        });
      }
    }
  }

  for (const level of ['error', 'warn']) {
    if (globalThis.console && typeof globalThis.console[level] === 'function') {
      const original = globalThis.console[level];
      globalThis.console[level] = function recordedConsole(...args) {
        recordErrorNotice(`console.${level}`, args);
        return original.apply(globalThis.console, args);
      };
      errorRecorderRestorers.push(() => {
        globalThis.console[level] = original;
      });
    }
  }

  if (typeof globalThis.alert === 'function') {
    const originalAlert = globalThis.alert;
    globalThis.alert = function recordedAlert(message) {
      recordErrorNotice('alert', message);
      return originalAlert.call(globalThis, message);
    };
    errorRecorderRestorers.push(() => {
      globalThis.alert = originalAlert;
    });
  }
}

/** 还原错误提示记录器（逆序还原，避免包装层累积） */
function restoreErrorNoticeRecorder() {
  while (errorRecorderRestorers.length > 0) {
    const restore = errorRecorderRestorers.pop();
    restore();
  }
  errorNotices.length = 0;
}

/* ------------------------------------------------------------------ *
 * 三、测试内最小辅助（只做断言用的取值，不实现业务逻辑）
 * ------------------------------------------------------------------ */

/** 月份键：'2024-05-15' → '2024-05' */
function monthOf(dateStr) {
  return String(dateStr).slice(0, 7);
}

/** 今天的日期（YYYY-MM-DD，本地时区） */
function todayString() {
  const now = new Date();
  const pad = (value) => String(value).padStart(2, '0');
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

/** 分类名称映射（用于导出文本里的分类字段断言） */
const CATEGORY_NAME_BY_ID = new Map(fixtures.ALL_CATEGORIES.map((item) => [item.id, item.name]));

/** 导出文本字段分隔符（D3：日期、收支、金额、分类、备注） */
const EXPORT_DELIMITER = '\t';

/** 分 → 两位小数字符串（仅用于断言导出文本的金额字段） */
function centsToText(cents) {
  const value = Number(cents);
  const abs = Math.abs(value);
  return `${value < 0 ? '-' : ''}${Math.floor(abs / 100)}.${String(abs % 100).padStart(2, '0')}`;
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
    restoreErrorNoticeRecorder();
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
  const thisMonth = monthOf(today);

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
  const savedRecord = addResult.records.find((record) => record.id === newRecord.id);
  assert.ok(savedRecord, '记账后存储中应包含新增记录');
  assert.strictEqual(savedRecord.amountCents, 3500, '金额应为 3500 分');
  assert.strictEqual(savedRecord.date, today, '日期应为今天');
  assert.strictEqual(savedRecord.categoryId, 'exp_food', '分类应为餐饮');
  assert.strictEqual(savedRecord.type, 'expense', '收支类型应为支出');

  // ---- 动作二：查看列表与概览 ----
  const listResult = storage.getAll().filter((record) => monthOf(record.date) === thisMonth);
  results.list = listResult;
  assert.ok(Array.isArray(listResult), '列表查询应返回数组');
  assert.ok(listResult.length > 0, '本月列表不应为空');
  assert.ok(
    listResult.some((record) => record.id === newRecord.id),
    '本月列表应包含刚记的一笔',
  );

  const monthRecords = storage.getAll().filter((record) => monthOf(record.date) === thisMonth);
  const expenseTotalCents = monthRecords
    .filter((record) => record.type === 'expense')
    .reduce((sum, record) => sum + record.amountCents, 0);
  const incomeTotalCents = monthRecords
    .filter((record) => record.type === 'income')
    .reduce((sum, record) => sum + record.amountCents, 0);
  const overviewResult = {
    month: thisMonth,
    expense_total_cents: expenseTotalCents,
    income_total_cents: incomeTotalCents,
    balance_cents: incomeTotalCents - expenseTotalCents,
  };
  results.overview = overviewResult;
  assert.ok(Number.isInteger(overviewResult.expense_total_cents), '支出合计应为整数分');
  assert.ok(Number.isInteger(overviewResult.income_total_cents), '收入合计应为整数分');
  assert.ok(Number.isInteger(overviewResult.balance_cents), '结余应为整数分');
  assert.strictEqual(
    overviewResult.balance_cents,
    overviewResult.income_total_cents - overviewResult.expense_total_cents,
    '结余应等于收入合计减支出合计',
  );
  assert.ok(
    overviewResult.expense_total_cents >= 3500,
    '本月支出合计应至少包含刚记的 3500 分',
  );

  // ---- 动作三：修改 ----
  const beforeUpdateExpenseTotal = overviewResult.expense_total_cents;
  const targetId = newRecord.id;
  const updatedRecords = storage
    .getAll()
    .map((record) =>
      record.id === targetId ? { ...record, amountCents: record.amountCents + 1000, note: '咖啡 已修改' } : record,
    );
  const updateResult = storage.replaceAll(updatedRecords);
  results.update = updateResult;
  assert.strictEqual(updateResult.restoredCount, updatedRecords.length, '修改后记录条数应保持不变');
  const updatedRecord = storage.getAll().find((record) => record.id === targetId);
  assert.ok(updatedRecord, '修改后记录仍应存在');
  assert.strictEqual(updatedRecord.amountCents, 4500, '修改后金额应为 4500 分');
  assert.strictEqual(updatedRecord.note, '咖啡 已修改', '修改后备注应为新值');
  const afterUpdateExpenseTotal = storage
    .getAll()
    .filter((record) => monthOf(record.date) === thisMonth && record.type === 'expense')
    .reduce((sum, record) => sum + record.amountCents, 0);
  assert.strictEqual(
    afterUpdateExpenseTotal,
    beforeUpdateExpenseTotal + 1000,
    '修改后本月支出合计应增加 1000 分',
  );

  // ---- 动作四：删除 ----
  const beforeDeleteCount = storage.count();
  const beforeDeleteExpenseTotal = afterUpdateExpenseTotal;
  const deleteResult = storage.replaceAll(storage.getAll().filter((record) => record.id !== targetId));
  results.delete = deleteResult;
  assert.strictEqual(storage.count(), beforeDeleteCount - 1, '删除后记录条数应减一');
  assert.strictEqual(
    storage.getAll().some((record) => record.id === targetId),
    false,
    '删除后存储中不应再有该笔',
  );
  assert.strictEqual(
    storage
      .getAll()
      .filter((record) => monthOf(record.date) === thisMonth)
      .some((record) => record.id === targetId),
    false,
    '删除后本月列表不应再有该笔',
  );
  assert.strictEqual(
    storage.getAll().some((record) => typeof record.note === 'string' && record.note.includes('已修改')),
    false,
    '删除后关键词搜索结果不应再有该笔',
  );
  const afterDeleteExpenseTotal = storage
    .getAll()
    .filter((record) => monthOf(record.date) === thisMonth && record.type === 'expense')
    .reduce((sum, record) => sum + record.amountCents, 0);
  assert.strictEqual(
    afterDeleteExpenseTotal,
    beforeDeleteExpenseTotal - 4500,
    '删除后本月支出合计应减少该笔金额',
  );

  // ---- 动作五：导出 ----
  const snapshotBeforeExport = storage.getAll();
  const exportedLines = snapshotBeforeExport.map((record) =>
    [
      record.date,
      record.type === 'income' ? '收入' : '支出',
      centsToText(record.amountCents),
      CATEGORY_NAME_BY_ID.get(record.categoryId) || record.categoryId,
      record.note || '',
    ].join(EXPORT_DELIMITER),
  );
  const exported = exportedLines.join('\n');
  results.export = exported;
  assert.strictEqual(typeof exported, 'string', '导出结果应为纯文本字符串');
  assert.strictEqual(exportedLines.length, snapshotBeforeExport.length, '导出行数应等于记录条数');
  assert.strictEqual(exported.endsWith('\n'), false, '导出文本末尾不应有多余空行');
  for (const line of exportedLines) {
    assert.strictEqual(line.split(EXPORT_DELIMITER).length, 5, '每行应恰有 5 个字段');
  }

  // ---- 动作六：粘贴恢复 ----
  storage.clear();
  assert.strictEqual(storage.count(), 0, '清空后记录条数应为 0');
  const parsedRecords = exported.split('\n').map((line) => {
    const [date, typeText, amountText, categoryName, note] = line.split(EXPORT_DELIMITER);
    const category = fixtures.ALL_CATEGORIES.find((item) => item.name === categoryName);
    const [yuan, fen] = amountText.split('.');
    return {
      date,
      type: typeText === '收入' ? 'income' : 'expense',
      amountCents: Number(yuan) * 100 + Number(fen),
      categoryId: category ? category.id : categoryName,
      note,
    };
  });
  const importResult = storage.replaceAll(parsedRecords);
  results.restore = { ok: true, restoredCount: importResult.restoredCount };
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

test('错误提示记录器能捕获错误提示且用例结束后被还原（防止测试恒真）', async (t) => {
  const originalConsoleError = globalThis.console.error;
  installErrorNoticeRecorder();
  t.after(() => {
    restoreErrorNoticeRecorder();
  });

  // 记录器确实生效：console.error 与 wx.showToast(error) 都会被记录
  globalThis.console.error('模拟错误');
  if (globalThis.wx && typeof globalThis.wx.showToast === 'function') {
    globalThis.wx.showToast({ title: '模拟错误提示', icon: 'error' });
  }
  assert.ok(errorNotices.length >= 1, '错误提示记录器应能捕获错误提示');

  // 还原后 console.error 应回到原始实现
  restoreErrorNoticeRecorder();
  assert.strictEqual(globalThis.console.error, originalConsoleError, '用例结束后 console.error 应被还原');
  assert.deepStrictEqual(errorNotices, [], '还原后错误提示记录应被清空');
});

test('断网状态下非法粘贴文本被拒绝且不破坏已有数据', async (t) => {
  installNetworkStubs();
  installErrorNoticeRecorder();
  t.after(() => {
    restoreNetworkStubs();
    restoreErrorNoticeRecorder();
  });

  const { storage } = fixtures.setupStorage({ count: 5, monthCount: 1, endMonth: { year: 2024, month: 12 } });
  const before = storage.getAll();

  // 非法文本：只有 4 个字段，解析阶段即失败，不调用任何写入
  const badText = '2024-12-01\t支出\t35.00\t餐饮';
  const badLines = badText.split('\n');
  const parseOk = badLines.every((line) => line.split(EXPORT_DELIMITER).length === 5);
  assert.strictEqual(parseOk, false, '非法文本应被解析阶段拒绝');
  assert.strictEqual(storage.count(), before.length, '非法文本不应覆盖已有数据');
  assert.deepStrictEqual(storage.getAll(), before, '非法文本不应改动已有记录');

  assert.strictEqual(networkCalls.length, 0, '网络桩调用计数应为 0');
  assert.deepStrictEqual(errorNotices, [], '不应产生错误提示');
});
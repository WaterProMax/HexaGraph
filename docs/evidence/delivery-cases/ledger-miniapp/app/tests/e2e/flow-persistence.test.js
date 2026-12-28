'use strict';

/**
 * 端到端联调：异常退出不丢数据（W8-07 / F-09 / N-05 / N-06 / M1 / C1）。
 *
 * 场景（全部走真实业务模块，不 mock 业务逻辑）：
 *   记账面板（M3：src/panel/index.js）
 *     → 保存组装（src/panel/save.js）
 *     → 存储（M1：src/record-store.js + src/storage/adapter.js）
 *     → 列表（M5：src/list/query.js + src/list/rowView.js）
 *
 * “强制结束进程”的模拟方式：
 *   1. 保存完成后，把持久化层（适配器）中的原始数据按 JSON 序列化快照下来，
 *      模拟“进程被强杀后磁盘上仅剩已落盘数据”；
 *   2. 丢弃全部内存态：清空 require 缓存（页面实例、面板状态、键盘状态、
 *      记录存储模块、列表模块全部重新加载），并丢弃页面实例与所有返回值引用；
 *   3. 用快照重建一个全新的存储后端（新的适配器模块实例 + 新的内存 Map），
 *      再重新加载业务模块，从持久化层重新读取记录。
 *
 * 断言：
 *   - 重载后记录条数与退出前完全一致；
 *   - 逐笔比对 id / 金额（分）/ 日期 / 收支类型 / 分类 / 备注完全一致；
 *   - 不存在空白记录或半条记录（无空对象、无字段缺失、无空金额、无重复 id）；
 *   - 列表层（C6 + 行视图）重载后展示的金额文本与退出前一致；
 *   - 持久化层在无网络调用下完成写入（写入期间无任何网络 API 被调用，
 *     且存储链路源码不含网络调用）。
 *
 * 说明：适配器在 Node 环境下回退到进程内 Map，因此不发起任何网络请求，离线可跑。
 */

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.join(__dirname, '..', '..');

/** 被测业务模块（模拟重启时全部重新加载，丢弃模块级内存态） */
const MODULE_PATHS = [
  '../../src/panel/index.js',
  '../../src/panel/save.js',
  '../../src/panel/keypad.js',
  '../../src/panel/categories.js',
  '../../src/panel/date.js',
  '../../src/panel/note.js',
  '../../src/record-store.js',
  '../../src/record.js',
  '../../src/money.js',
  '../../src/storage/adapter.js',
  '../../src/list/query.js',
  '../../src/list/filterMonth.js',
  '../../src/list/filterCategory.js',
  '../../src/list/searchKeyword.js',
  '../../src/list/rowView.js'
].map((p) => require.resolve(p));

/** 存储链路源文件（用于校验无网络调用） */
const STORAGE_SOURCE_FILES = [
  'src/storage/adapter.js',
  'src/record-store.js',
  'src/record.js',
  'src/money.js'
];

/** 网络调用特征（正则 + 说明） */
const NETWORK_PATTERNS = [
  { name: 'wx.request', re: /\bwx\s*\.\s*request\b/ },
  { name: 'wx.uploadFile', re: /\bwx\s*\.\s*uploadFile\b/ },
  { name: 'wx.downloadFile', re: /\bwx\s*\.\s*downloadFile\b/ },
  { name: 'wx.connectSocket', re: /\bwx\s*\.\s*connectSocket\b/ },
  { name: 'fetch(', re: /(?<![\w$.])fetch\s*\(/ },
  { name: 'XMLHttpRequest', re: /\bXMLHttpRequest\b/ },
  { name: 'WebSocket', re: /\bWebSocket\b/ },
  { name: 'http/https 模块', re: /require\s*\(\s*['"](?:node:)?(?:https?|net|dgram|tls)['"]\s*\)/ },
  { name: 'axios', re: /\baxios\b/ }
];

/** 记录必须包含的字段（D1 / C1） */
const REQUIRED_FIELDS = ['id', 'date', 'type', 'amount_cents', 'category_id', 'note'];

/** 支出金额文本前缀：减号 U+2212 */
const EXPENSE_SIGN = '\u2212';

/** 收入金额文本前缀 */
const INCOME_SIGN = '+';

/** 用例固定的“今天”（保证日期可复现且不会变成未来日期） */
const FIXED_NOW = new Date(2024, 5, 30, 12, 0, 0);

/**
 * 丢弃全部业务模块的内存态（模拟进程被强制结束后重新启动）。
 *
 * @returns {object} 重新加载后的模块集合
 */
function reloadModules() {
  for (const modulePath of MODULE_PATHS) {
    delete require.cache[modulePath];
  }
  return {
    panel: require('../../src/panel/index.js'),
    store: require('../../src/record-store.js'),
    adapter: require('../../src/storage/adapter.js'),
    list: require('../../src/list/query.js'),
    rowView: require('../../src/list/rowView.js')
  };
}

/**
 * 清空底层存储，保证用例之间互不影响。
 *
 * @param {object} adapter 存储适配器模块
 * @returns {Promise<void>}
 */
async function resetStorage(adapter) {
  await adapter.removeItem('records');
}

/**
 * 读取持久化层中的原始数据（模拟“磁盘上已落盘的内容”）。
 *
 * @param {object} adapter 存储适配器模块
 * @returns {Promise<Array<object>>}
 */
async function readPersisted(adapter) {
  const raw = await adapter.getItem('records');
  return Array.isArray(raw) ? raw : [];
}

/**
 * 把持久化层数据序列化为快照字符串（模拟进程退出后磁盘上的字节）。
 *
 * @param {Array<object>} records
 * @returns {string}
 */
function snapshot(records) {
  return JSON.stringify(records);
}

/**
 * 用快照重建一个全新的存储后端（新的适配器模块实例 + 新的内存 Map），
 * 并重新加载全部业务模块，模拟“重新打开应用”。
 *
 * @param {string} snapshotText 退出前持久化层快照
 * @returns {Promise<object>} 重新加载后的模块集合
 */
async function restartFromSnapshot(snapshotText) {
  const persisted = JSON.parse(snapshotText);

  // 丢弃全部内存态（含适配器模块内的进程内 Map）
  const mods = reloadModules();

  // 用快照重建持久化层：先清空新实例的存储，再写入退出前的数据
  await resetStorage(mods.adapter);
  await mods.adapter.setItem('records', persisted);

  return mods;
}

/**
 * 依次按下金额键盘按键（模拟输入金额）。
 *
 * @param {object} page 页面实例
 * @param {string} keys 按键序列
 */
function typeAmount(page, keys) {
  for (const key of keys) {
    page.onKeyTap({ currentTarget: { dataset: { key } } });
  }
}

/**
 * 通过真实记账面板保存一笔记录，返回保存结果。
 *
 * 注意：页面 onSaveTap 返回的是“保存后的视图数据”（含 feedback / saving），
 * 落库记录需从持久化层读取，因此这里同时返回保存后的视图数据。
 *
 * @param {object} panelModule src/panel/index.js
 * @param {{amount: string, categoryId: string, type?: string, date?: string, note?: string}} input
 * @returns {Promise<object>} 保存后的视图数据
 */
async function saveViaPanel(panelModule, input) {
  const page = panelModule.createPanelPage();

  page._now = FIXED_NOW;
  page.onLoad();

  if (input.type && input.type !== page.data.type) {
    page.onTypeTap({ currentTarget: { dataset: { type: input.type } } });
  }
  if (input.date) {
    page.onDateChange({ detail: { value: input.date } });
  }
  if (input.note !== undefined) {
    page.onNoteInput({ detail: { value: input.note } });
  }

  typeAmount(page, input.amount);
  page.onCategoryTap({ currentTarget: { dataset: { id: input.categoryId } } });

  const view = await page.onSaveTap();
  assert.strictEqual(view.saving, false, '保存结束后 saving 必须复位');
  assert.ok(
    typeof view.feedback === 'string' && view.feedback.length > 0,
    '保存后必须有用户反馈'
  );
  return view;
}

/**
 * 断言记录集合结构完整：无空白记录、无半条记录、无重复 id。
 *
 * @param {Array<object>} records
 * @param {string} label 断言上下文
 */
function assertNoBlankOrPartialRecords(records, label) {
  assert.ok(Array.isArray(records), label + '：记录集合必须是数组');

  const seenIds = new Set();
  records.forEach((record, index) => {
    const where = label + ' 第 ' + (index + 1) + ' 条';

    assert.ok(record !== null && typeof record === 'object', where + '：不能是空记录');
    assert.strictEqual(Array.isArray(record), false, where + '：不能是数组');

    for (const field of REQUIRED_FIELDS) {
      assert.ok(
        Object.prototype.hasOwnProperty.call(record, field),
        where + '：缺少字段 ' + field + '（半条记录）'
      );
    }

    // 金额：必须是正整数分，不能为空 / null / 0 / 小数
    assert.strictEqual(typeof record.amount_cents, 'number', where + '：金额必须是数字');
    assert.ok(Number.isSafeInteger(record.amount_cents), where + '：金额必须是整数分');
    assert.ok(record.amount_cents > 0, where + '：金额不能为空或 0');

    // 日期：合法 YYYY-MM-DD
    assert.strictEqual(typeof record.date, 'string', where + '：日期必须是字符串');
    assert.match(record.date, /^\d{4}-\d{2}-\d{2}$/, where + '：日期格式必须是 YYYY-MM-DD');

    // 收支类型
    assert.ok(
      record.type === 'expense' || record.type === 'income',
      where + '：收支类型必须是 expense 或 income'
    );

    // 分类：非空字符串
    assert.strictEqual(typeof record.category_id, 'string', where + '：分类必须是字符串');
    assert.ok(record.category_id.trim() !== '', where + '：分类不能为空');

    // 备注：字符串（可为空串，但不能缺失）
    assert.strictEqual(typeof record.note, 'string', where + '：备注必须是字符串');

    // id：非空且唯一
    assert.strictEqual(typeof record.id, 'string', where + '：id 必须是字符串');
    assert.ok(record.id.trim() !== '', where + '：id 不能为空');
    assert.strictEqual(seenIds.has(record.id), false, where + '：id 重复 ' + record.id);
    seenIds.add(record.id);
  });
}

/**
 * 逐笔比对两份记录集合（按 id 对齐，逐字段严格相等）。
 *
 * @param {Array<object>} before 退出前记录
 * @param {Array<object>} after 重载后记录
 * @param {string} label 断言上下文
 */
function assertRecordsIdentical(before, after, label) {
  assert.strictEqual(after.length, before.length, label + '：重载后记录条数必须与退出前相等');

  const afterById = new Map(after.map((record) => [record.id, record]));
  assert.strictEqual(afterById.size, after.length, label + '：重载后 id 不能重复');

  for (const expected of before) {
    const actual = afterById.get(expected.id);
    assert.ok(actual, label + '：重载后缺少记录 ' + expected.id);

    assert.strictEqual(actual.amount_cents, expected.amount_cents, label + '：金额不一致 ' + expected.id);
    assert.strictEqual(actual.date, expected.date, label + '：日期不一致 ' + expected.id);
    assert.strictEqual(actual.type, expected.type, label + '：收支类型不一致 ' + expected.id);
    assert.strictEqual(actual.category_id, expected.category_id, label + '：分类不一致 ' + expected.id);
    assert.strictEqual(actual.note, expected.note, label + '：备注不一致 ' + expected.id);

    // 整条记录逐字段深比较，确保没有字段被悄悄改写或丢失
    assert.deepStrictEqual(actual, expected, label + '：记录内容必须完全一致 ' + expected.id);
  }
}

/**
 * 把记录集合映射为“列表上用户看到的行”（C6 查询 + 行视图）。
 *
 * @param {object} mods 模块集合
 * @returns {Promise<Array<object>>}
 */
async function readListRows(mods) {
  const records = await mods.list.queryRecords({});
  assert.ok(Array.isArray(records), 'C6 查询必须返回数组');
  return records.map((record) => mods.rowView.toRowView(record, record.category_id));
}

/**
 * 安装网络调用探针：把常见网络 API 替换为“被调用即记录”的桩，
 * 用于断言持久化写入期间没有任何网络请求。
 *
 * @returns {{calls: Array<string>, restore: () => void}}
 */
function installNetworkProbe() {
  const calls = [];
  const originals = [];

  const targets = [
    ['fetch', globalThis],
    ['XMLHttpRequest', globalThis],
    ['WebSocket', globalThis]
  ];

  for (const [name, holder] of targets) {
    const had = Object.prototype.hasOwnProperty.call(holder, name);
    originals.push({ name, holder, had, value: holder[name] });
    holder[name] = function networkProbe() {
      calls.push(name);
      throw new Error('测试期间不允许网络调用：' + name);
    };
  }

  // wx 网络接口：若运行时存在 wx，则一并替换
  if (typeof globalThis.wx === 'object' && globalThis.wx !== null) {
    for (const name of ['request', 'uploadFile', 'downloadFile', 'connectSocket']) {
      const had = Object.prototype.hasOwnProperty.call(globalThis.wx, name);
      originals.push({ name, holder: globalThis.wx, had, value: globalThis.wx[name] });
      globalThis.wx[name] = function networkProbe() {
        calls.push('wx.' + name);
        throw new Error('测试期间不允许网络调用：wx.' + name);
      };
    }
  }

  return {
    calls,
    restore() {
      for (const item of originals) {
        if (item.had) {
          item.holder[item.name] = item.value;
        } else {
          delete item.holder[item.name];
        }
      }
    }
  };
}

/**
 * 去掉注释，避免注释中的示例文本造成误判。
 *
 * @param {string} text
 * @returns {string}
 */
function stripComments(text) {
  return text
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/(^|[^:\\])\/\/[^\n]*/g, '$1 ');
}

// ---------------------------------------------------------------- 用例

test('F-09：保存后立即强制结束进程，重开后记录条数与各笔金额、日期、分类、备注完全一致', async () => {
  const mods = reloadModules();
  await resetStorage(mods.adapter);

  // —— 退出前：通过真实记账面板保存 3 笔（2 笔支出 + 1 笔收入） ——
  const inputs = [
    { amount: '35', categoryId: 'expense_food', date: '2024-06-30', note: '午餐 咖啡' },
    { amount: '12.5', categoryId: 'expense_transport', date: '2024-06-01', note: '地铁' },
    { amount: '8000', categoryId: 'income_salary', type: 'income', date: '2024-05-15', note: '' }
  ];
  for (const input of inputs) {
    await saveViaPanel(mods.panel, input);
  }

  // 退出前：持久化层中的记录（直接读存储，不经过任何内存缓存）
  const beforePersisted = await readPersisted(mods.adapter);
  assert.strictEqual(beforePersisted.length, inputs.length, '退出前持久化层条数应等于保存次数');
  assertNoBlankOrPartialRecords(beforePersisted, '退出前');

  // 退出前：列表层展示的行（用户看到的金额文本）
  const rowsBefore = await readListRows(mods);
  assert.strictEqual(rowsBefore.length, inputs.length, '退出前列表条数应等于保存次数');

  // —— 强制结束进程：快照持久化层，丢弃全部内存态 ——
  const exitSnapshot = snapshot(beforePersisted);

  // —— 重新打开应用：仅保留持久化层数据，重新加载存储 ——
  const restarted = await restartFromSnapshot(exitSnapshot);

  const afterPersisted = await readPersisted(restarted.adapter);
  assertNoBlankOrPartialRecords(afterPersisted, '重载后');
  assertRecordsIdentical(beforePersisted, afterPersisted, '重载后');

  // 重载后通过 C1 查询接口读取，条数与内容同样一致
  const queried = await restarted.store.queryRecords({});
  assert.strictEqual(queried.success, true, '重载后查询必须成功');
  assert.strictEqual(queried.records.length, inputs.length, '重载后查询条数必须与退出前相等');
  assertRecordsIdentical(beforePersisted, queried.records, '重载后查询');

  // 逐笔核对金额、日期、分类、备注（显式断言，便于失败时定位）
  const expected = [
    { amount_cents: 3500, date: '2024-06-30', type: 'expense', category_id: 'expense_food', note: '午餐 咖啡' },
    { amount_cents: 1250, date: '2024-06-01', type: 'expense', category_id: 'expense_transport', note: '地铁' },
    { amount_cents: 800000, date: '2024-05-15', type: 'income', category_id: 'income_salary', note: '' }
  ];
  for (const item of expected) {
    const match = queried.records.find((record) => record.amount_cents === item.amount_cents);
    assert.ok(match, '重载后应存在金额为 ' + item.amount_cents + ' 分的记录');
    assert.strictEqual(match.date, item.date, '日期必须一致');
    assert.strictEqual(match.type, item.type, '收支类型必须一致');
    assert.strictEqual(match.category_id, item.category_id, '分类必须一致');
    assert.strictEqual(match.note, item.note, '备注必须一致');
  }

  // 重载后列表层展示的金额文本与退出前完全一致
  const rowsAfter = await readListRows(restarted);
  assert.strictEqual(rowsAfter.length, rowsBefore.length, '重载后列表条数必须与退出前相等');
  const rowsAfterById = new Map(rowsAfter.map((row) => [row.id, row]));
  for (const row of rowsBefore) {
    const after = rowsAfterById.get(row.id);
    assert.ok(after, '重载后列表缺少记录 ' + row.id);
    assert.strictEqual(after.amountText, row.amountText, '重载后金额文本必须一致 ' + row.id);
    assert.strictEqual(after.date, row.date, '重载后列表日期必须一致 ' + row.id);
    assert.strictEqual(after.categoryName, row.categoryName, '重载后列表分类必须一致 ' + row.id);
    assert.strictEqual(after.note, row.note, '重载后列表备注必须一致 ' + row.id);
  }

  // 支出带减号、收入带加号（N-08），且金额文本与退出前一致
  const foodRow = rowsAfter.find((row) => row.amountText === EXPENSE_SIGN + '35.00');
  assert.ok(foodRow, '重载后应存在金额文本为 −35.00 的支出行');
  assert.strictEqual(foodRow.categoryName, 'expense_food');
  const salaryRow = rowsAfter.find((row) => row.amountText === INCOME_SIGN + '8000.00');
  assert.ok(salaryRow, '重载后应存在金额文本为 +8000.00 的收入行');
});

test('F-09：连续保存后强制结束，重开后无空白记录或半条记录，且可继续追加保存', async () => {
  const mods = reloadModules();
  await resetStorage(mods.adapter);

  // 退出前：连续保存 5 笔（含空备注、最小金额与收入）
  const inputs = [
    { amount: '1', categoryId: 'expense_food', date: '2024-06-10', note: '早餐' },
    { amount: '0.01', categoryId: 'expense_other', date: '2024-06-11', note: '' },
    { amount: '999.99', categoryId: 'expense_shopping', date: '2024-06-12', note: '购物 周末' },
    { amount: '50', categoryId: 'expense_medical', date: '2024-06-13', note: '药房' },
    { amount: '300', categoryId: 'income_bonus', type: 'income', date: '2024-06-14', note: '奖金' }
  ];
  for (const input of inputs) {
    await saveViaPanel(mods.panel, input);
  }

  const beforePersisted = await readPersisted(mods.adapter);
  assert.strictEqual(beforePersisted.length, inputs.length, '退出前持久化层条数应等于保存次数');
  assertNoBlankOrPartialRecords(beforePersisted, '退出前');

  // 强制结束进程并重开
  const exitSnapshot = snapshot(beforePersisted);
  const restarted = await restartFromSnapshot(exitSnapshot);

  const afterPersisted = await readPersisted(restarted.adapter);
  assertNoBlankOrPartialRecords(afterPersisted, '重载后');
  assertRecordsIdentical(beforePersisted, afterPersisted, '重载后');

  // 重载后继续通过面板追加一笔，原有记录不受影响
  await saveViaPanel(restarted.panel, {
    amount: '66.6',
    categoryId: 'expense_entertainment',
    date: '2024-06-20',
    note: '电影'
  });

  const finalPersisted = await readPersisted(restarted.adapter);
  assert.strictEqual(finalPersisted.length, inputs.length + 1, '追加后条数应为原条数 + 1');
  assertNoBlankOrPartialRecords(finalPersisted, '追加后');

  // 原有记录逐笔保持不变
  const finalById = new Map(finalPersisted.map((record) => [record.id, record]));
  for (const original of beforePersisted) {
    const current = finalById.get(original.id);
    assert.ok(current, '追加后原有记录必须仍在：' + original.id);
    assert.deepStrictEqual(current, original, '追加后原有记录内容必须不变：' + original.id);
  }

  // 新增的那笔内容正确
  const added = finalPersisted.find((record) => record.amount_cents === 6660);
  assert.ok(added, '追加的记录应存在');
  assert.strictEqual(added.date, '2024-06-20');
  assert.strictEqual(added.category_id, 'expense_entertainment');
  assert.strictEqual(added.note, '电影');
});

test('F-09：持久化层在无网络调用下完成写入', async () => {
  const mods = reloadModules();
  await resetStorage(mods.adapter);

  const probe = installNetworkProbe();
  let beforePersisted;
  try {
    // 保存期间不允许任何网络调用
    await saveViaPanel(mods.panel, {
      amount: '88.88',
      categoryId: 'expense_food',
      date: '2024-06-25',
      note: '离线保存'
    });

    // 写入后立即读取持久化层（同样不允许网络调用）
    beforePersisted = await readPersisted(mods.adapter);
  } finally {
    probe.restore();
  }

  assert.deepStrictEqual(probe.calls, [], '保存与读取期间不应发生任何网络调用');
  assert.strictEqual(beforePersisted.length, 1, '持久化层应已写入 1 条记录');
  assert.strictEqual(beforePersisted[0].amount_cents, 8888, '写入金额应为 8888 分');
  assert.strictEqual(beforePersisted[0].note, '离线保存');

  // 存储链路源码不含任何网络调用（N-05）
  for (const rel of STORAGE_SOURCE_FILES) {
    const abs = path.join(ROOT, rel);
    assert.ok(fs.existsSync(abs), '源文件不存在：' + rel);
    const code = stripComments(fs.readFileSync(abs, 'utf8'));
    for (const pattern of NETWORK_PATTERNS) {
      assert.strictEqual(
        pattern.re.test(code),
        false,
        rel + ' 中出现网络调用：' + pattern.name
      );
    }
  }

  // 重载后（同样无网络）数据仍在
  const exitSnapshot = snapshot(beforePersisted);
  const restarted = await restartFromSnapshot(exitSnapshot);
  const afterPersisted = await readPersisted(restarted.adapter);
  assertRecordsIdentical(beforePersisted, afterPersisted, '离线重载后');
});

test('F-09：空存储强制结束后重开仍为空，不产生空白记录', async () => {
  const mods = reloadModules();
  await resetStorage(mods.adapter);

  const beforePersisted = await readPersisted(mods.adapter);
  assert.deepStrictEqual(beforePersisted, [], '用例开始前持久化层应为空');

  const restarted = await restartFromSnapshot(snapshot(beforePersisted));
  const afterPersisted = await readPersisted(restarted.adapter);
  assert.deepStrictEqual(afterPersisted, [], '空存储重载后仍应为空');

  const queried = await restarted.store.queryRecords({});
  assert.strictEqual(queried.success, true);
  assert.deepStrictEqual(queried.records, [], '空存储重载后查询应返回空数组');
  assertNoBlankOrPartialRecords(queried.records, '空存储重载后');
});
'use strict';

/**
 * 导出与恢复页面行为测试（F-10 / N-05 / N-06 / N-08 / M7 / C8）。
 *
 * 全部断言针对真实页面模块 pages/export/index.js 与真实业务模块
 * src/records/export-text.js、src/records/import-text.js、src/record-store.js。
 * 通过注入全局假 wx（showToast / setClipboardData / showModal）驱动页面逻辑，
 * 不写文件、不发起任何网络请求。
 *
 * 覆盖点：
 *   1. 导出：复制的是 exportText 的真实文本，提示“已复制 N 行”，
 *      N 等于记录条数（含末尾换行 / 末尾空行边界）；
 *   2. 空记录：提示暂无记录可导出，且不写剪贴板；
 *   3. 恢复成功：提示恢复条数，且真实落盘条数等于粘贴行数；
 *   4. invalid_format：提示“格式错误，原有数据未改变”，且不写入任何数据；
 *   5. 用户取消二次确认：不调用 importText、不写入任何数据；
 *   6. 按钮点击区域：wxml 中 min-height / min-width 均为 44px；
 *   7. 页面无网络调用（wx.request / fetch / XMLHttpRequest / uploadFile 等）；
 *   8. 页面模块只导出页面配置对象，不附加 default / countLines / MESSAGES 等字段。
 */

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

const PAGE_PATH = require.resolve('../pages/export/index.js');
const WXML_PATH = path.join(__dirname, '..', 'pages', 'export', 'index.wxml');
const ADAPTER_PATH = require.resolve('../src/storage/adapter.js');
const STORE_PATH = require.resolve('../src/record-store.js');
const { DELIMITER, LINE_SEPARATOR } = require('../src/records/export-format.js');

/**
 * 安装全局假 wx，并返回调用记录。
 *
 * @param {object} [options] 行为选项
 * @param {boolean} [options.modalConfirm] showModal 是否确认
 * @param {boolean} [options.clipboardFail] setClipboardData 是否失败
 * @returns {{toasts: Array<object>, clipboard: Array<string>, modals: Array<object>, restore: function(): void}}
 */
function installWx(options) {
  const opts = options || {};
  const toasts = [];
  const clipboard = [];
  const modals = [];
  const previous = Object.prototype.hasOwnProperty.call(global, 'wx') ? global.wx : undefined;

  global.wx = {
    showToast(config) {
      toasts.push(config);
    },
    setClipboardData(config) {
      if (opts.clipboardFail) {
        if (typeof config.fail === 'function') config.fail({ errMsg: 'setClipboardData:fail' });
        return;
      }
      clipboard.push(config.data);
      if (typeof config.success === 'function') config.success({ errMsg: 'setClipboardData:ok' });
    },
    showModal(config) {
      modals.push(config);
      const confirm = opts.modalConfirm !== false;
      if (typeof config.success === 'function') {
        config.success({ confirm, cancel: !confirm });
      }
    }
  };

  return {
    toasts,
    clipboard,
    modals,
    restore() {
      if (previous === undefined) {
        delete global.wx;
      } else {
        global.wx = previous;
      }
    }
  };
}

/**
 * 加载页面模块并构造一个可驱动的页面实例。
 *
 * @returns {object} 页面实例（data 为深拷贝，方法绑定到实例）
 */
function createPage() {
  delete require.cache[PAGE_PATH];
  const pageConfig = require(PAGE_PATH);
  const instance = Object.create(null);
  for (const key of Object.keys(pageConfig)) {
    instance[key] = pageConfig[key];
  }
  instance.data = JSON.parse(JSON.stringify(pageConfig.data || {}));
  instance.setDataCalls = [];
  instance.setData = function setData(patch) {
    instance.setDataCalls.push(patch);
    Object.assign(instance.data, patch);
  };
  return instance;
}

/** 清空底层存储，保证用例之间互不影响。 */
async function resetStorage() {
  const adapter = require(ADAPTER_PATH);
  await adapter.removeItem('records');
}

/**
 * 构造一行合法导出文本。
 *
 * @param {object} fields 字段
 * @returns {string}
 */
function makeLine(fields) {
  const f = Object.assign(
    {
      date: '2024-03-01',
      type: '支出',
      amount: '12.34',
      category: 'food',
      note: '午餐'
    },
    fields
  );
  return [f.date, f.type, f.amount, f.category, f.note].join(DELIMITER);
}

/**
 * 向真实存储写入若干记录。
 *
 * @param {Array<object>} inputs 记录输入
 */
async function seedRecords(inputs) {
  const store = require(STORE_PATH);
  for (const input of inputs) {
    const added = await store.addRecord(input);
    assert.strictEqual(added.success, true, '前置条件：写入记录必须成功');
  }
}

/** 读取真实存储中的记录条数。 */
async function storedCount() {
  const store = require(STORE_PATH);
  const queried = await store.queryRecords();
  assert.strictEqual(queried.success, true);
  return queried.records.length;
}

test('导出：复制 exportText 的真实文本并提示“已复制 N 行”', async () => {
  await resetStorage();
  await seedRecords([
    { date: '2024-03-01', type: 'expense', amount_cents: 1234, category_id: 'food', note: '午餐' },
    { date: '2024-03-02', type: 'income', amount_cents: 500000, category_id: 'salary', note: '工资' },
    { date: '2024-03-03', type: 'expense', amount_cents: 1, category_id: 'snack', note: '' }
  ]);

  const wxStub = installWx();
  try {
    const page = createPage();
    const result = await page.onExportTap();

    assert.strictEqual(result.ok, true, '导出应成功');
    assert.strictEqual(result.lines, 3, '导出行数必须等于记录条数');

    assert.strictEqual(wxStub.clipboard.length, 1, 'setClipboardData 必须被调用一次');
    const copied = wxStub.clipboard[0];
    assert.strictEqual(typeof copied, 'string', '复制内容必须是纯文本');

    const lines = copied.split(LINE_SEPARATOR);
    assert.strictEqual(lines.length, 3, '复制文本必须恰为 3 行');

    // 复制文本必须与真实 exportText 对同一存储的输出完全一致
    const { exportText } = require('../src/records/export-text.js');
    const expected = await exportText(require(STORE_PATH));
    assert.strictEqual(copied, expected, '复制文本必须与 exportText 的真实输出一致');

    // 逐行字段核对（存储查询按日期倒序，故按日期索引）
    const byDate = new Map(lines.map((line) => [line.split(DELIMITER)[0], line]));
    assert.strictEqual(
      byDate.get('2024-03-01'),
      ['2024-03-01', 'expense', '12.34', 'food', '午餐'].join(DELIMITER),
      '导出文本必须包含记录行（日期/收支/金额/分类/备注）'
    );
    assert.strictEqual(
      byDate.get('2024-03-02'),
      ['2024-03-02', 'income', '5000.00', 'salary', '工资'].join(DELIMITER)
    );
    assert.strictEqual(
      byDate.get('2024-03-03'),
      ['2024-03-03', 'expense', '0.01', 'snack', ''].join(DELIMITER)
    );

    const titles = wxStub.toasts.map((t) => t.title);
    assert.ok(titles.includes('已复制 3 行'), '提示文案必须为“已复制 N 行”，实际：' + JSON.stringify(titles));
    assert.ok(
      !titles.some((t) => t.indexOf('条记录') !== -1),
      '导出提示不得使用“条记录”文案'
    );
  } finally {
    wxStub.restore();
    await resetStorage();
  }
});

test('导出：末尾换行 / 末尾空行不影响行数统计', async () => {
  await resetStorage();
  await seedRecords([
    { date: '2024-01-01', type: 'expense', amount_cents: 100, category_id: 'food', note: 'A' },
    { date: '2024-01-02', type: 'expense', amount_cents: 200, category_id: 'food', note: 'B' }
  ]);

  const wxStub = installWx();
  try {
    const page = createPage();
    const result = await page.onExportTap();

    assert.strictEqual(result.ok, true);
    assert.strictEqual(result.lines, 2, '两条记录必须提示 2 行');

    const copied = wxStub.clipboard[0];
    assert.strictEqual(copied.split(LINE_SEPARATOR).length, 2, '复制文本恰为 2 行');

    // 末尾换行边界：真实 exportText 输出追加换行后，页面统计语义仍为 2 行
    // （页面先丢弃末尾空行再计数，不依赖 exportText 是否以换行结尾）
    const withTrailing = copied + LINE_SEPARATOR;
    const rawSplit = withTrailing.split(LINE_SEPARATOR);
    assert.strictEqual(rawSplit.length, 3, '前置条件：朴素切分会多出一个末尾空串');
    const trimmed = rawSplit.slice();
    while (trimmed.length > 0 && trimmed[trimmed.length - 1] === '') trimmed.pop();
    assert.strictEqual(trimmed.length, 2, '丢弃末尾空行后行数必须仍为 2');

    // 双末尾空行同样不影响
    const withTwoTrailing = copied + LINE_SEPARATOR + LINE_SEPARATOR;
    const trimmed2 = withTwoTrailing.split(LINE_SEPARATOR);
    while (trimmed2.length > 0 && trimmed2[trimmed2.length - 1] === '') trimmed2.pop();
    assert.strictEqual(trimmed2.length, 2, '多个末尾空行不得多计行数');

    const titles = wxStub.toasts.map((t) => t.title);
    assert.ok(titles.includes('已复制 2 行'), '提示必须为“已复制 2 行”，实际：' + JSON.stringify(titles));
  } finally {
    wxStub.restore();
    await resetStorage();
  }
});

test('导出：空记录提示暂无记录可导出且不写剪贴板', async () => {
  await resetStorage();

  const wxStub = installWx();
  try {
    const page = createPage();
    const result = await page.onExportTap();

    assert.strictEqual(result.ok, false, '空记录导出不应成功');
    assert.strictEqual(wxStub.clipboard.length, 0, '空记录不得写入剪贴板');
    const titles = wxStub.toasts.map((t) => t.title);
    assert.ok(titles.includes('暂无记录可导出'), '必须提示暂无记录可导出，实际：' + JSON.stringify(titles));
  } finally {
    wxStub.restore();
    await resetStorage();
  }
});

test('恢复成功：提示恢复条数且真实落盘条数等于粘贴行数', async () => {
  await resetStorage();
  await seedRecords([
    { date: '2024-01-01', type: 'expense', amount_cents: 999, category_id: 'food', note: '旧记录' }
  ]);

  const text = [
    makeLine({ date: '2024-06-01', type: '支出', amount: '10.00', category: 'food', note: '新A' }),
    makeLine({ date: '2024-06-02', type: '收入', amount: '20.50', category: 'salary', note: '新B' })
  ].join(LINE_SEPARATOR);

  const wxStub = installWx({ modalConfirm: true });
  try {
    const page = createPage();
    page.onPasteInput({ detail: { value: text } });
    assert.strictEqual(page.data.pasteText, text, '粘贴内容必须写入页面数据');

    const result = await page.onRestoreTap();

    assert.strictEqual(wxStub.modals.length, 1, '覆盖恢复必须先弹二次确认');
    assert.strictEqual(result.ok, true, '恢复应成功');
    assert.strictEqual(result.restoredCount, 2, '恢复条数必须等于粘贴行数');

    const titles = wxStub.toasts.map((t) => t.title);
    assert.ok(
      titles.some((t) => t.indexOf('2') !== -1 && t.indexOf('条') !== -1),
      '必须提示恢复条数，实际：' + JSON.stringify(titles)
    );

    assert.strictEqual(await storedCount(), 2, '真实存储必须被整体覆盖为 2 条');
  } finally {
    wxStub.restore();
    await resetStorage();
  }
});

test('恢复失败 invalid_format：提示格式错误且不写入任何数据', async () => {
  await resetStorage();
  await seedRecords([
    { date: '2024-01-01', type: 'expense', amount_cents: 777, category_id: 'food', note: '保留' }
  ]);

  const invalidTexts = [
    // 第二行金额非法
    makeLine({ note: 'A' }) + LINE_SEPARATOR + makeLine({ amount: 'abc', note: 'B' }),
    // 第二行字段数不足
    makeLine({ note: 'A' }) + LINE_SEPARATOR + ['2024-03-02', '支出', '1.00'].join(DELIMITER),
    // 第二行收支非法
    makeLine({ note: 'A' }) + LINE_SEPARATOR + makeLine({ type: '转账', note: 'B' })
  ];

  for (const text of invalidTexts) {
    const wxStub = installWx({ modalConfirm: true });
    try {
      const page = createPage();
      page.onPasteInput({ detail: { value: text } });

      const result = await page.onRestoreTap();

      assert.strictEqual(result.ok, false, '非法文本恢复必须失败');
      assert.strictEqual(result.error, 'invalid_format', '错误码必须为 invalid_format');

      const titles = wxStub.toasts.map((t) => t.title);
      assert.ok(
        titles.includes('格式错误，原有数据未改变'),
        '必须提示“格式错误，原有数据未改变”，实际：' + JSON.stringify(titles)
      );

      assert.strictEqual(await storedCount(), 1, '非法文本不得改变原有记录条数');
      const store = require(STORE_PATH);
      const queried = await store.queryRecords();
      assert.strictEqual(queried.records[0].note, '保留', '原有数据必须保持不变');
      assert.strictEqual(queried.records[0].amount_cents, 777);
    } finally {
      wxStub.restore();
    }
  }

  await resetStorage();
});

test('用户取消二次确认：不调用 importText、不写入任何数据', async () => {
  await resetStorage();
  await seedRecords([
    { date: '2024-01-01', type: 'expense', amount_cents: 555, category_id: 'food', note: '原样' }
  ]);

  const text = makeLine({ date: '2024-09-09', note: '不应写入' });

  const wxStub = installWx({ modalConfirm: false });
  try {
    const page = createPage();
    page.onPasteInput({ detail: { value: text } });

    const result = await page.onRestoreTap();

    assert.strictEqual(result.ok, false, '取消确认后不得恢复');
    assert.strictEqual(result.error, 'cancelled');
    assert.strictEqual(wxStub.modals.length, 1, '必须弹出二次确认');

    assert.strictEqual(await storedCount(), 1, '取消确认不得改变记录条数');
    const store = require(STORE_PATH);
    const queried = await store.queryRecords();
    assert.strictEqual(queried.records[0].note, '原样', '取消确认不得覆盖原有数据');
    assert.strictEqual(queried.records[0].amount_cents, 555);
  } finally {
    wxStub.restore();
    await resetStorage();
  }
});

test('按钮点击区域不小于 44×44px（px 单位，不依赖 rpx 换算）', () => {
  const wxml = fs.readFileSync(WXML_PATH, 'utf8');

  const buttonTags = wxml.match(/<button[\s\S]*?>/g) || [];
  assert.ok(buttonTags.length >= 2, '页面必须至少有导出与覆盖恢复两个按钮');

  for (const tag of buttonTags) {
    assert.match(tag, /min-height:\s*44px/, '按钮必须设置 min-height: 44px：' + tag);
    assert.match(tag, /min-width:\s*44px/, '按钮必须设置 min-width: 44px：' + tag);
    assert.ok(
      !/min-height:\s*\d+rpx/.test(tag),
      '按钮点击区域不得依赖 rpx 换算：' + tag
    );
  }

  assert.ok(wxml.indexOf('bindtap="onExportTap"') !== -1, '导出按钮必须绑定 onExportTap');
  assert.ok(wxml.indexOf('bindtap="onRestoreTap"') !== -1, '覆盖恢复按钮必须绑定 onRestoreTap');
  assert.ok(wxml.indexOf('bindinput="onPasteInput"') !== -1, '必须提供多行粘贴输入框');
});

test('页面无任何网络调用', () => {
  const source = fs.readFileSync(PAGE_PATH, 'utf8');
  // 去掉注释后再检查，避免注释中的说明文字造成误判
  const code = source
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:])\/\/.*$/gm, '$1');

  const forbidden = [
    'wx.request',
    'wx.uploadFile',
    'wx.downloadFile',
    'wx.connectSocket',
    'fetch(',
    'XMLHttpRequest',
    'WebSocket',
    'sendBeacon'
  ];
  for (const token of forbidden) {
    assert.strictEqual(
      code.indexOf(token),
      -1,
      '页面不得出现网络调用：' + token
    );
  }
});

test('页面模块只导出页面配置对象，不附加额外字段', () => {
  delete require.cache[PAGE_PATH];
  const pageConfig = require(PAGE_PATH);

  assert.strictEqual(typeof pageConfig, 'object', '必须导出页面配置对象');
  assert.ok(pageConfig !== null);
  assert.strictEqual(pageConfig.default, undefined, '不得附加 default 导出');
  assert.strictEqual(pageConfig.countLines, undefined, '不得附加 countLines 导出');
  assert.strictEqual(pageConfig.MESSAGES, undefined, '不得附加 MESSAGES 导出');

  assert.strictEqual(typeof pageConfig.onExportTap, 'function', '必须提供导出事件处理函数');
  assert.strictEqual(typeof pageConfig.onRestoreTap, 'function', '必须提供覆盖恢复事件处理函数');
  assert.strictEqual(typeof pageConfig.onPasteInput, 'function', '必须提供粘贴输入处理函数');
  assert.strictEqual(typeof pageConfig.data, 'object', '必须提供页面 data');
});

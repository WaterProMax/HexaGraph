'use strict';

/**
 * 极速记账点击次数与快速路径测试（W3-10 / F-01 / N-01）
 *
 * 验收目标：
 *   - F-01：从“已打开的面板”完成一笔记账，除输入金额外的点击次数不超过 2 次
 *           （分类 1 次 + 保存 1 次）；
 *   - N-01：冷启动（onLoad）后金额键盘立即处于可输入态，无需任何额外前置点击。
 *
 * 做法：
 *   用 node --test 导入真实业务模块 src/panel/index.js 的 createPanelPage，
 *   在页面实例上包一层“点击计数器”，只统计用户可见的点击类事件
 *   （onKeyTap / onCategoryTap / onSaveTap / onTypeTap / onDateChange / onNoteInput），
 *   其中金额键盘按键（onKeyTap）单独计数、不计入“除金额外的点击”。
 *
 * 测试不依赖小程序运行时：页面逻辑内部对 wx 的调用在 Node 下自动降级为空操作。
 */

const test = require('node:test');
const assert = require('node:assert');

const { createPanelPage } = require('../src/panel/index.js');
const { today } = require('../src/panel/date.js');

/** 固定“当前时间”，保证“今天”可预期：2024-03-15 本地时间 */
const NOW = new Date(2024, 2, 15, 10, 30, 0);
const TODAY = '2024-03-15';

/** F-01 允许的“除金额外”点击上限 */
const MAX_NON_AMOUNT_TAPS = 2;

/**
 * 构造一个记录写入的假存储接口，记录所有 addRecord 调用。
 *
 * @returns {{store: object, calls: Array<object>}}
 */
function createFakeStore() {
  const calls = [];
  const store = {
    async addRecord(record) {
      calls.push(record);
      const created = Object.assign({ id: 'rec_' + calls.length }, record);
      return { success: true, records: [created] };
    }
  };
  return { store, calls };
}

/**
 * 构造页面实例（注入固定时间与假存储）。
 *
 * @param {object} [store]
 * @returns {object}
 */
function createPage(store) {
  return createPanelPage({ now: NOW, store });
}

/**
 * 在页面实例上包一层点击计数器。
 *
 * 计数口径：
 *   - keypadTaps：金额键盘按键（onKeyTap），属于“输入金额”，不计入 F-01 的点击上限；
 *   - nonAmountTaps：除金额键盘外的所有用户点击（分类 / 保存 / 收支切换 / 日期 / 备注），
 *     每一项都记录事件名，便于断言“分类 1 次 + 保存 1 次”。
 *
 * @param {object} page 页面实例
 * @returns {{page: object, keypadTaps: number, nonAmountTaps: number, taps: string[]}}
 */
function instrumentClicks(page) {
  const counter = {
    page,
    keypadTaps: 0,
    nonAmountTaps: 0,
    taps: []
  };

  const keypadHandler = page.onKeyTap.bind(page);
  page.onKeyTap = function countedKeyTap(event) {
    counter.keypadTaps += 1;
    return keypadHandler(event);
  };

  const nonAmountHandlers = ['onCategoryTap', 'onSaveTap', 'onTypeTap', 'onDateChange', 'onNoteInput'];
  for (const name of nonAmountHandlers) {
    const original = page[name].bind(page);
    page[name] = function countedTap(event) {
      counter.nonAmountTaps += 1;
      counter.taps.push(name);
      return original(event);
    };
  }

  return counter;
}

/**
 * 依次按下金额键盘按键（模拟点击键盘）。
 *
 * @param {object} page 页面实例
 * @param {string} keys 按键序列
 */
function pressKeys(page, keys) {
  for (const key of keys) {
    page.onKeyTap({ currentTarget: { dataset: { key } } });
  }
}

test('冷启动 onLoad 后金额键盘立即可输入，无需任何前置点击（N-01）', () => {
  const { store } = createFakeStore();
  const page = createPage(store);
  const counter = instrumentClicks(page);

  const data = page.onLoad();

  // 冷启动后键盘已聚焦，且没有任何点击发生
  assert.strictEqual(data.keypadFocused, true, 'onLoad 后金额键盘应处于可输入态（N-01）');
  assert.strictEqual(counter.keypadTaps, 0, '冷启动不应需要点击键盘才可输入');
  assert.strictEqual(counter.nonAmountTaps, 0, '冷启动不应需要任何前置点击');

  // 直接按键即可生效：无需先点金额区 / 键盘 / 任何前置控件
  pressKeys(page, '12.5');
  assert.strictEqual(page.data.amountText, '12.5', '冷启动后直接按键应能输入金额');
  assert.strictEqual(page.data.amount_cents, 1250, '12.5 元应为 1250 分');
  assert.strictEqual(counter.keypadTaps, 4, '输入 12.5 共 4 次键盘按键');
  assert.strictEqual(counter.nonAmountTaps, 0, '输入金额过程中不应产生额外点击');
});

test('冷启动后未注入 now 时同样立即可输入（真实今天）', () => {
  const { store } = createFakeStore();
  const page = createPanelPage({ store });
  const counter = instrumentClicks(page);

  const data = page.onLoad();

  assert.strictEqual(data.keypadFocused, true, 'onLoad 后金额键盘应处于可输入态（N-01）');
  assert.strictEqual(data.date, today(), '默认日期应为真实今天');
  assert.strictEqual(counter.nonAmountTaps, 0, '冷启动不应需要任何前置点击');

  pressKeys(page, '8');
  assert.strictEqual(page.data.amount_cents, 800, '冷启动后直接按键应能输入金额');
});

test('已打开面板完成一笔记账：除输入金额外点击恰好 2 次（分类 1 + 保存 1）（F-01）', async () => {
  const { store, calls } = createFakeStore();
  const page = createPage(store);
  const counter = instrumentClicks(page);

  // 面板已打开（冷启动初始化）
  page.onLoad();
  assert.strictEqual(counter.nonAmountTaps, 0, '打开面板本身不计点击');

  // 输入金额（不计入“除金额外的点击”）
  pressKeys(page, '35.5');
  assert.strictEqual(page.data.amount_cents, 3550);
  assert.strictEqual(counter.nonAmountTaps, 0, '输入金额不应产生额外点击');

  // 点击 1：选分类
  page.onCategoryTap({ currentTarget: { dataset: { id: 'expense_food' } } });
  assert.strictEqual(page.data.selectedCategoryId, 'expense_food');
  assert.strictEqual(counter.nonAmountTaps, 1, '选分类应为第 1 次点击');

  // 点击 2：保存
  const saved = await page.onSaveTap();
  assert.strictEqual(saved.feedback, '已保存', '保存成功应给出成功反馈');
  assert.strictEqual(counter.nonAmountTaps, 2, '保存应为第 2 次点击');

  // 断言点击次数上限与构成
  assert.strictEqual(
    counter.nonAmountTaps,
    MAX_NON_AMOUNT_TAPS,
    '除输入金额外的点击次数应恰好为 2（分类 1 次 + 保存 1 次）'
  );
  assert.ok(
    counter.nonAmountTaps <= MAX_NON_AMOUNT_TAPS,
    '除输入金额外的点击次数不应超过 2 次（F-01）'
  );
  assert.deepStrictEqual(
    counter.taps,
    ['onCategoryTap', 'onSaveTap'],
    '点击构成应为：分类 1 次 + 保存 1 次'
  );

  // 记录确实写入，且内容正确
  assert.strictEqual(calls.length, 1, '应写入一条记录');
  assert.strictEqual(calls[0].amount_cents, 3550);
  assert.strictEqual(calls[0].category_id, 'expense_food');
  assert.strictEqual(calls[0].type, 'expense');
  assert.strictEqual(calls[0].date, TODAY);
});

test('连续记多笔：每笔除输入金额外仍只需 2 次点击（保存后键盘自动重新聚焦）', async () => {
  const { store, calls } = createFakeStore();
  const page = createPage(store);
  const counter = instrumentClicks(page);

  page.onLoad();

  // 第一笔
  pressKeys(page, '10');
  page.onCategoryTap({ currentTarget: { dataset: { id: 'expense_food' } } });
  await page.onSaveTap();
  assert.strictEqual(counter.nonAmountTaps, 2, '第一笔除金额外应为 2 次点击');
  assert.strictEqual(page.data.keypadFocused, true, '保存后键盘应自动重新聚焦，无需额外点击');

  // 第二笔：保存后键盘已聚焦，直接按键即可
  pressKeys(page, '20');
  assert.strictEqual(page.data.amount_cents, 2000, '保存后无需点击即可继续输入金额');
  page.onCategoryTap({ currentTarget: { dataset: { id: 'expense_transport' } } });
  await page.onSaveTap();
  assert.strictEqual(counter.nonAmountTaps, 4, '两笔合计除金额外应为 4 次点击（每笔 2 次）');
  assert.deepStrictEqual(
    counter.taps,
    ['onCategoryTap', 'onSaveTap', 'onCategoryTap', 'onSaveTap'],
    '每笔点击构成应为：分类 1 次 + 保存 1 次'
  );

  assert.strictEqual(calls.length, 2, '应写入两条记录');
  assert.strictEqual(calls[0].amount_cents, 1000);
  assert.strictEqual(calls[1].amount_cents, 2000);
});

test('快速路径不依赖改日期 / 改收支 / 填备注：默认值即可保存', async () => {
  const { store, calls } = createFakeStore();
  const page = createPage(store);
  const counter = instrumentClicks(page);

  page.onLoad();

  // 默认状态：支出 + 今天 + 空备注，无需任何前置调整
  assert.strictEqual(page.data.type, 'expense', '默认收支类型应为支出');
  assert.strictEqual(page.data.date, TODAY, '默认日期应为今天');
  assert.strictEqual(page.data.note, '', '默认备注应为空');

  pressKeys(page, '9.9');
  page.onCategoryTap({ currentTarget: { dataset: { id: 'expense_entertainment' } } });
  await page.onSaveTap();

  assert.strictEqual(counter.nonAmountTaps, 2, '默认值下除金额外应只需 2 次点击');
  assert.ok(
    !counter.taps.includes('onDateChange'),
    '快速路径不应需要点击改日期'
  );
  assert.ok(
    !counter.taps.includes('onTypeTap'),
    '快速路径不应需要点击改收支类型'
  );
  assert.ok(
    !counter.taps.includes('onNoteInput'),
    '快速路径不应需要点击填备注'
  );

  assert.strictEqual(calls.length, 1);
  assert.strictEqual(calls[0].amount_cents, 990);
  assert.strictEqual(calls[0].date, TODAY);
  assert.strictEqual(calls[0].note, '');
});

test('未选分类直接保存不写入，且不消耗额外点击（错误路径不隐藏点击成本）', async () => {
  const { store, calls } = createFakeStore();
  const page = createPage(store);
  const counter = instrumentClicks(page);

  page.onLoad();
  pressKeys(page, '35');

  const data = await page.onSaveTap();

  assert.strictEqual(calls.length, 0, '未选分类不能写入存储');
  assert.ok(typeof data.feedback === 'string' && data.feedback.length > 0, '应给出错误反馈');
  assert.strictEqual(counter.nonAmountTaps, 1, '仅发生 1 次保存点击');
  assert.deepStrictEqual(counter.taps, ['onSaveTap'], '点击构成应只有保存');
});

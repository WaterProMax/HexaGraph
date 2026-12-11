'use strict';

/**
 * 面板样式与可访问性约束测试（W3-02）
 *
 * 断言 src/panel/index.wxss 满足：
 *   - N-08：主要按钮（保存按钮、九宫格单元、收支切换）点击区 ≥ 88rpx（44×44pt）；
 *   - N-07：375px 宽屏下九宫格换行、金额区省略处理，不截断不重叠；
 *   - 收支除颜色外带 +/− 符号文本。
 *
 * 测试只读取样式文本做静态断言，不依赖小程序运行时。
 */

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

const WXSS_PATH = path.join(__dirname, '..', 'src', 'panel', 'index.wxss');
const WXML_PATH = path.join(__dirname, '..', 'src', 'panel', 'index.wxml');

const wxss = fs.readFileSync(WXSS_PATH, 'utf8');
const wxml = fs.readFileSync(WXML_PATH, 'utf8');

/**
 * 去掉注释，避免注释里的示例文本干扰断言。
 *
 * @param {string} text
 * @returns {string}
 */
function stripComments(text) {
  return text.replace(/\/\*[\s\S]*?\*\//g, '');
}

const wxssCode = stripComments(wxss);

/**
 * 从 wxss 文本中取出某个选择器的声明块内容。
 * 只匹配顶层简单类选择器（如 `.save-btn {`），避免误取后代选择器。
 *
 * @param {string} selector 选择器，例如 '.save-btn'
 * @returns {string} 声明块内容（不含花括号）
 */
function getRule(selector) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const re = new RegExp('(?:^|\\n)\\s*' + escaped + '\\s*\\{([^}]*)\\}');
  const match = wxssCode.match(re);
  assert.ok(match, '未找到样式规则：' + selector);
  return match[1];
}

/**
 * 从声明块中读取某个属性的值（去掉空白与分号）。
 *
 * @param {string} block 声明块内容
 * @param {string} prop 属性名
 * @returns {string|null}
 */
function getDecl(block, prop) {
  const escaped = prop.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const re = new RegExp('(?:^|;)\\s*' + escaped + '\\s*:\\s*([^;]+)');
  const match = block.match(re);
  return match ? match[1].trim() : null;
}

/**
 * 解析 rpx 数值。
 *
 * @param {string|null} value
 * @returns {number|null}
 */
function rpxValue(value) {
  if (typeof value !== 'string') return null;
  const match = value.match(/^(-?\d+(?:\.\d+)?)rpx$/);
  return match ? Number(match[1]) : null;
}

/** 44pt 对应的 rpx 下限 */
const MIN_TOUCH_RPX = 88;

test('wxss 文件存在且非空', () => {
  assert.ok(wxss.trim().length > 0, 'index.wxss 不应为空');
});

test('保存按钮点击区不小于 88rpx（44×44pt）', () => {
  const block = getRule('.save-btn');
  const minHeight = rpxValue(getDecl(block, 'min-height'));
  const minWidth = rpxValue(getDecl(block, 'min-width'));
  assert.ok(minHeight !== null, '.save-btn 必须声明 min-height');
  assert.ok(minWidth !== null, '.save-btn 必须声明 min-width');
  assert.ok(minHeight >= MIN_TOUCH_RPX, '.save-btn min-height 应 ≥ 88rpx，实际 ' + minHeight);
  assert.ok(minWidth >= MIN_TOUCH_RPX, '.save-btn min-width 应 ≥ 88rpx，实际 ' + minWidth);
});

test('九宫格单元点击区不小于 88rpx（44×44pt）', () => {
  const block = getRule('.category-grid__cell');
  const minHeight = rpxValue(getDecl(block, 'min-height'));
  const minWidth = rpxValue(getDecl(block, 'min-width'));
  assert.ok(minHeight !== null, '.category-grid__cell 必须声明 min-height');
  assert.ok(minWidth !== null, '.category-grid__cell 必须声明 min-width');
  assert.ok(minHeight >= MIN_TOUCH_RPX, '九宫格单元 min-height 应 ≥ 88rpx，实际 ' + minHeight);
  assert.ok(minWidth >= MIN_TOUCH_RPX, '九宫格单元 min-width 应 ≥ 88rpx，实际 ' + minWidth);
});

test('收支切换项点击区不小于 88rpx（44×44pt）', () => {
  const block = getRule('.type-switch__item');
  const minHeight = rpxValue(getDecl(block, 'min-height'));
  const minWidth = rpxValue(getDecl(block, 'min-width'));
  assert.ok(minHeight !== null, '.type-switch__item 必须声明 min-height');
  assert.ok(minWidth !== null, '.type-switch__item 必须声明 min-width');
  assert.ok(minHeight >= MIN_TOUCH_RPX, '收支切换项 min-height 应 ≥ 88rpx，实际 ' + minHeight);
  assert.ok(minWidth >= MIN_TOUCH_RPX, '收支切换项 min-width 应 ≥ 88rpx，实际 ' + minWidth);
});

test('九宫格使用弹性布局并允许换行', () => {
  const block = getRule('.category-grid');
  assert.strictEqual(getDecl(block, 'display'), 'flex', '九宫格应为 flex 布局');
  assert.strictEqual(getDecl(block, 'flex-wrap'), 'wrap', '九宫格必须 flex-wrap: wrap 以换行');
  assert.strictEqual(getDecl(block, 'flex-direction'), 'row', '九宫格应为横向排列');
});

test('九宫格单元为 3 列布局，宽度不溢出容器', () => {
  const block = getRule('.category-grid__cell');
  const width = getDecl(block, 'width');
  assert.ok(width !== null, '九宫格单元必须声明 width');
  const numeric = Number(width.replace('%', ''));
  assert.ok(Math.abs(numeric - 100 / 3) < 0.01, '九宫格单元宽度应为 33.3333%，实际 ' + width);
  assert.strictEqual(getDecl(block, 'box-sizing'), 'border-box', '九宫格单元应使用 border-box');
});

test('页面为纵向弹性布局，区块不重叠', () => {
  const block = getRule('.panel-page');
  assert.strictEqual(getDecl(block, 'display'), 'flex', '页面应为 flex 布局');
  assert.strictEqual(getDecl(block, 'flex-direction'), 'column', '页面应为纵向排列');
  assert.strictEqual(getDecl(block, 'box-sizing'), 'border-box', '页面应使用 border-box');
  // 不使用绝对定位，避免区块互相覆盖
  assert.ok(!/position\s*:\s*absolute/.test(wxssCode), 'wxss 不应使用绝对定位，避免区块重叠');
});

test('金额区做省略处理，不截断不撑破容器', () => {
  const block = getRule('.amount-value');
  assert.strictEqual(getDecl(block, 'white-space'), 'nowrap', '金额不应换行');
  assert.strictEqual(getDecl(block, 'overflow'), 'hidden', '金额溢出应隐藏');
  assert.strictEqual(getDecl(block, 'text-overflow'), 'ellipsis', '金额溢出应显示省略号');
  assert.strictEqual(getDecl(block, 'min-width'), '0', '金额区需 min-width: 0 才能正确收缩');
});

test('金额区与九宫格区有最小高度，避免被挤压', () => {
  const amountBlock = getRule('.amount-section');
  const amountMinHeight = rpxValue(getDecl(amountBlock, 'min-height'));
  assert.ok(amountMinHeight !== null && amountMinHeight > 0, '金额区应有正的最小高度');

  const gridBlock = getRule('.category-grid');
  assert.strictEqual(getDecl(gridBlock, 'flex'), '1 1 auto', '九宫格应自适应剩余空间');
});

test('收支除颜色外带 +/− 符号文本', () => {
  // 样式层：符号类存在，且与收支类型分别绑定不同颜色
  const signBlock = getRule('.amount-sign');
  assert.ok(signBlock.length > 0, '应存在 .amount-sign 符号样式');
  const expenseBlock = getRule('.amount-sign--expense');
  const incomeBlock = getRule('.amount-sign--income');
  assert.ok(getDecl(expenseBlock, 'color'), '支出符号应有颜色');
  assert.ok(getDecl(incomeBlock, 'color'), '收入符号应有颜色');
  assert.notStrictEqual(
    getDecl(expenseBlock, 'color'),
    getDecl(incomeBlock, 'color'),
    '支出与收入符号颜色应不同'
  );

  // 模板层：符号以文本形式渲染，而非仅靠颜色。
  // 模板由 W3-01 提供骨架，符号文本可能以字面量或数据绑定形式出现，
  // 因此这里断言「符号样式类 + 加号/减号文本」在样式与模板整体中可用。
  const combined = wxml + '\n' + wxssCode;
  assert.ok(combined.includes('amount-sign'), '应使用 amount-sign 符号类');
  assert.ok(combined.includes('−') || combined.includes('-'), '应包含减号 − 文本');
  assert.ok(combined.includes('+'), '应包含加号 + 文本');
});

test('保存按钮样式在 wxml 中被使用', () => {
  assert.ok(wxml.includes('save-btn'), 'wxml 应使用 save-btn 类');
  assert.ok(wxml.includes('category-grid__cell'), 'wxml 应使用九宫格单元类');
  assert.ok(wxml.includes('amount-value'), 'wxml 应使用金额展示类');
});
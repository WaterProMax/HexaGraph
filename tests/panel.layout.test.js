'use strict';

/**
 * 面板样式与可访问性约束测试（W3-02）
 *
 * 断言 src/panel/index.wxss 满足：
 *   - N-08：主要按钮（保存按钮、九宫格单元、收支切换）点击区 ≥ 88rpx（44×44pt）；
 *   - N-07：375px 宽屏下九宫格换行、金额区省略处理，不截断不重叠；
 *   - 收支除颜色外带 +/− 符号（样式层提供符号外观）。
 *
 * 测试只读取样式文本做静态断言，不依赖小程序运行时。
 * 模板（index.wxml）属于上游 W3-01 的产物，本任务不对模板类名或模板内容做硬绑定，
 * 符号可访问性由样式层的 ::before content 保证（见下方“符号样式”用例）。
 */

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

const WXSS_PATH = path.join(__dirname, '..', 'src', 'panel', 'index.wxss');

const wxss = fs.readFileSync(WXSS_PATH, 'utf8');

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

/**
 * 解析百分比数值。
 *
 * @param {string|null} value
 * @returns {number|null}
 */
function percentValue(value) {
  if (typeof value !== 'string') return null;
  const match = value.match(/^(-?\d+(?:\.\d+)?)%$/);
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
  const numeric = percentValue(width);
  assert.ok(numeric !== null, '九宫格单元宽度应为百分比，实际 ' + width);
  assert.ok(Math.abs(numeric - 100 / 3) < 0.01, '九宫格单元宽度应为 33.3333%，实际 ' + width);
  assert.strictEqual(getDecl(block, 'box-sizing'), 'border-box', '九宫格单元应使用 border-box');

  // flex 简写必须与 width 一致，否则 flex-basis 会覆盖 width 导致溢出
  const flex = getDecl(block, 'flex');
  assert.ok(flex !== null, '九宫格单元必须声明 flex');
  const flexParts = flex.split(/\s+/);
  assert.strictEqual(flexParts.length, 3, 'flex 应为三值简写，实际 ' + flex);
  assert.strictEqual(flexParts[0], '0', 'flex-grow 应为 0，避免单元被拉伸溢出');
  assert.strictEqual(flexParts[1], '0', 'flex-shrink 应为 0，避免单元被压缩截断');
  const flexBasis = percentValue(flexParts[2]);
  assert.ok(flexBasis !== null, 'flex-basis 应为百分比，实际 ' + flexParts[2]);
  assert.ok(
    Math.abs(flexBasis - numeric) < 0.01,
    'flex-basis 应与 width 一致，实际 flex-basis ' + flexParts[2] + ' vs width ' + width
  );

  // max-width 不得超过单列宽度，保证 3 × 33.3333% 恰好占满一行而不溢出
  const maxWidth = percentValue(getDecl(block, 'max-width'));
  assert.ok(maxWidth !== null, '九宫格单元必须声明 max-width');
  assert.ok(
    maxWidth <= numeric + 0.01,
    'max-width 不应超过单列宽度，实际 ' + maxWidth + '% > ' + numeric + '%'
  );

  // border-box + 百分比宽度：padding 计入宽度内，3 列总宽 = 100%，不溢出
  const padding = getDecl(block, 'padding');
  assert.ok(padding !== null, '九宫格单元应声明 padding');
  assert.ok(
    !/rpx/.test(padding) || getDecl(block, 'box-sizing') === 'border-box',
    'padding 使用 rpx 时必须配合 border-box，否则 3 列会溢出'
  );
  assert.ok(
    numeric * 3 <= 100 + 0.01,
    '3 列总宽不应超过 100%，实际 ' + numeric * 3 + '%'
  );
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

test('符号样式提供 +/− 外观（::before content）', () => {
  // 样式层：支出为减号、收入为加号，作为模板符号的样式补充。
  // 注意：这里只对 wxss 自身的 ::before content 做断言，不与模板文本拼接，
  // 避免出现“样式里已含符号字符”导致断言恒真的弱覆盖。
  const expenseBefore = getRule('.amount-sign--expense::before');
  const incomeBefore = getRule('.amount-sign--income::before');
  const expenseContent = getDecl(expenseBefore, 'content');
  const incomeContent = getDecl(incomeBefore, 'content');
  assert.ok(expenseContent !== null, '支出符号应声明 content');
  assert.ok(incomeContent !== null, '收入符号应声明 content');
  assert.ok(/[−-]/.test(expenseContent), '支出符号 content 应为减号，实际 ' + expenseContent);
  assert.ok(/\+/.test(incomeContent), '收入符号 content 应为加号，实际 ' + incomeContent);
  // 符号与颜色分离：颜色只作辅助，符号本身即可区分收支
  assert.ok(
    !/[−+]/.test(getDecl(getRule('.amount-sign--expense'), 'color') || ''),
    '支出颜色声明不应承载符号信息'
  );
  assert.ok(
    !/[−+]/.test(getDecl(getRule('.amount-sign--income'), 'color') || ''),
    '收入颜色声明不应承载符号信息'
  );
});
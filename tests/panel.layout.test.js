'use strict';

/**
 * 面板样式与可访问性约束测试（W3-02）
 *
 * 断言 src/panel/index.wxss 满足：
 *   - N-08：主要按钮（保存按钮、九宫格单元、收支切换）点击区 ≥ 88rpx（44×44pt）；
 *   - N-07：375px 宽屏下九宫格换行、金额区省略处理，不截断不重叠；
 *   - 收支除颜色外带 +/− 符号（模板节点渲染符号文本，样式层只做排版与辅助颜色）。
 *
 * 测试只读取样式/模板文本做静态断言，不依赖小程序运行时。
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

/**
 * 取出模板中所有带指定 class 的元素标签文本。
 *
 * @param {string} className 类名（不含点）
 * @returns {string[]} 匹配到的完整标签文本
 */
function findTagsByClass(className) {
  const re = new RegExp('<[a-zA-Z-]+\\b[^>]*class="[^"]*\\b' + className + '\\b[^"]*"[^>]*>[\\s\\S]*?<\\/[a-zA-Z-]+>', 'g');
  return wxml.match(re) || [];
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
  assert.ok(minHeight !== null, '.category-grid__cell 必须声明 min-height');
  assert.ok(minHeight >= MIN_TOUCH_RPX, '九宫格单元 min-height 应 ≥ 88rpx，实际 ' + minHeight);

  // 宽度方向：单元格宽度为容器 1/3，375px 屏宽下约 125px（≈250rpx），
  // 远超 44pt；因此不声明 min-width，避免 min-width 覆盖 flex-basis 破坏 3 列布局。
  const minWidth = getDecl(block, 'min-width');
  assert.strictEqual(minWidth, null, '九宫格单元不应声明 min-width，否则会覆盖 flex-basis 导致换行成 2 列');
  const width = percentValue(getDecl(block, 'width'));
  assert.ok(width !== null, '九宫格单元必须声明百分比 width');
  // 375px 屏宽下 1/3 宽度换算为 rpx：375px = 750rpx，1/3 ≈ 250rpx ≥ 88rpx
  const widthRpx = (width / 100) * 750;
  assert.ok(
    widthRpx >= MIN_TOUCH_RPX,
    '九宫格单元宽度在 375px 屏宽下应 ≥ 88rpx，实际约 ' + widthRpx.toFixed(1) + 'rpx'
  );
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

test('符号样式只做排版与辅助颜色，不用伪元素重复显示符号', () => {
  // 符号文本由模板渲染；样式层若再用 ::before content 输出 +/−，
  // 会与模板文本叠加成 "−−" / "++"，因此必须禁止。
  assert.ok(
    !/\.amount-sign[^{]*::before/.test(wxssCode),
    'wxss 不应为 .amount-sign 声明 ::before，避免与模板符号文本重复显示'
  );
  assert.ok(
    !/\.amount-sign[^{]*::after/.test(wxssCode),
    'wxss 不应为 .amount-sign 声明 ::after，避免与模板符号文本重复显示'
  );

  // 符号节点本身有排版声明，保证与金额数字基线对齐、不被压缩
  const signBlock = getRule('.amount-sign');
  assert.strictEqual(getDecl(signBlock, 'flex'), '0 0 auto', '符号节点不应被压缩');
  assert.ok(rpxValue(getDecl(signBlock, 'font-size')) !== null, '符号节点应声明 rpx 字号');

  // 颜色只作辅助，不承载符号信息
  const expenseColor = getDecl(getRule('.amount-sign--expense'), 'color');
  const incomeColor = getDecl(getRule('.amount-sign--income'), 'color');
  assert.ok(expenseColor !== null, '支出符号应声明辅助颜色');
  assert.ok(incomeColor !== null, '收入符号应声明辅助颜色');
  assert.notStrictEqual(expenseColor, incomeColor, '收支辅助颜色应可区分');
  assert.ok(!/[−+]/.test(expenseColor), '支出颜色声明不应承载符号信息');
  assert.ok(!/[−+]/.test(incomeColor), '收入颜色声明不应承载符号信息');
});

test('模板渲染收支符号节点与 +/− 文本（用户可见符号）', () => {
  // 仅样式层不足以证明用户可见符号存在，必须校验模板实际渲染符号节点。
  assert.ok(/class="[^"]*\bamount-sign\b/.test(wxml), 'index.wxml 应渲染 .amount-sign 符号节点');
  assert.ok(
    /class="[^"]*\bamount-sign--expense\b/.test(wxml),
    'index.wxml 应渲染 .amount-sign--expense 支出符号节点'
  );
  assert.ok(
    /class="[^"]*\bamount-sign--income\b/.test(wxml),
    'index.wxml 应渲染 .amount-sign--income 收入符号节点'
  );
  // 模板文本中直接包含 +/− 字符，保证即使 ::before 不生效也有可见符号
  assert.ok(/[−-]/.test(wxml), 'index.wxml 应包含减号 "−" 文本');
  assert.ok(/\+/.test(wxml), 'index.wxml 应包含加号 "+" 文本');
});

test('模板按当前收支类型只渲染一个符号，且符号文本与变体匹配', () => {
  const expenseTags = findTagsByClass('amount-sign--expense');
  const incomeTags = findTagsByClass('amount-sign--income');
  assert.strictEqual(expenseTags.length, 1, '应恰好有一个支出符号节点，实际 ' + expenseTags.length);
  assert.strictEqual(incomeTags.length, 1, '应恰好有一个收入符号节点，实际 ' + incomeTags.length);

  // 支出节点文本为减号（U+2212 或 ASCII 连字符），收入节点文本为加号
  const expenseText = expenseTags[0].replace(/<[^>]*>/g, '').trim();
  const incomeText = incomeTags[0].replace(/<[^>]*>/g, '').trim();
  assert.ok(/^[−-]$/.test(expenseText), '支出符号节点文本应为减号，实际 "' + expenseText + '"');
  assert.strictEqual(incomeText, '+', '收入符号节点文本应为加号，实际 "' + incomeText + '"');

  // 两个变体互斥渲染：分别由 wx:if / wx:elif 控制，同一时刻只显示一个
  assert.ok(/wx:if="\{\{[^}]*type[^}]*\}\}"/.test(expenseTags[0]), '支出符号应由 wx:if 按收支类型控制');
  assert.ok(/wx:elif="\{\{[^}]*type[^}]*\}\}"/.test(incomeTags[0]), '收入符号应由 wx:elif 按收支类型控制');

  // 保留原有模板结构与绑定
  assert.ok(/id="amount-section"/.test(wxml), '应保留金额展示区 id 绑定');
  assert.ok(/id="category-grid"/.test(wxml), '应保留九宫格区 id 绑定');
  assert.ok(/id="save-btn"/.test(wxml), '应保留保存按钮 id 绑定');
  assert.ok(/wx:for="\{\{categories\}\}"/.test(wxml), '应保留分类列表绑定');
});
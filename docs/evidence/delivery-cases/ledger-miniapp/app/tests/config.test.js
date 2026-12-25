'use strict';

// W2-08 配置单测：文案键（N-09）、导出字段顺序（D3）、可访问性常量（N-08）、收支符号。
// 仅使用 node:test + node:assert，不引入第三方依赖，不发起网络请求。
const test = require('node:test');
const assert = require('node:assert');
const path = require('node:path');

const CONFIG_DIR = path.join(__dirname, '..', 'miniprogram', 'config');

const textsModule = require(path.join(CONFIG_DIR, 'texts.js'));
const schemaModule = require(path.join(CONFIG_DIR, 'schema.js'));
const a11yModule = require(path.join(CONFIG_DIR, 'a11y.js'));

const { texts, text, hasText } = textsModule;
const { RECORD_FIELDS, EXPORT_FIELD_ORDER, EXPORT_HEADERS } = schemaModule;
const a11y = a11yModule;

/** 收集文案对象中所有叶子键（点分形式） */
function collectLeafKeys(node, prefix, out) {
  const keys = Object.keys(node);
  for (let i = 0; i < keys.length; i += 1) {
    const key = keys[i];
    const full = prefix ? prefix + '.' + key : key;
    const value = node[key];
    if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
      collectLeafKeys(value, full, out);
    } else {
      out.push(full);
    }
  }
  return out;
}

// ---------------------------------------------------------------- 文案（N-09）

test('文案模块导出 texts / text / hasText', () => {
  assert.strictEqual(typeof texts, 'object');
  assert.ok(texts !== null);
  assert.strictEqual(typeof text, 'function');
  assert.strictEqual(typeof hasText, 'function');
});

test('文案键齐全：至少包含约定的分组', () => {
  const groups = ['common', 'save', 'delete', 'edit', 'panel', 'transfer', 'list', 'error'];
  for (const group of groups) {
    assert.ok(
      Object.prototype.hasOwnProperty.call(texts, group),
      '缺少文案分组: ' + group
    );
    assert.strictEqual(typeof texts[group], 'object');
    assert.ok(Object.keys(texts[group]).length > 0, '文案分组为空: ' + group);
  }
});

test('文案键齐全：关键键存在且非空', () => {
  const requiredKeys = [
    'common.appName',
    'common.confirm',
    'common.cancel',
    'common.save',
    'common.delete',
    'save.success',
    'save.failed',
    'delete.confirmTitle',
    'delete.confirmMessage',
    'edit.title',
    'panel.title',
    'panel.expense',
    'panel.income',
    'panel.amountPlaceholder',
    'panel.categoryPlaceholder',
    'transfer.importTitle',
    'transfer.exportTitle',
    'list.title',
    'list.empty',
    'error.network',
  ];
  for (const key of requiredKeys) {
    assert.strictEqual(hasText(key), true, '缺少文案键: ' + key);
    const value = text(key);
    assert.strictEqual(typeof value, 'string', '文案不是字符串: ' + key);
    assert.ok(value.length > 0, '文案为空: ' + key);
  }
});

test('所有叶子文案键读取函数均返回非空字符串', () => {
  const leafKeys = collectLeafKeys(texts, '', []);
  assert.ok(leafKeys.length > 0, '未收集到任何文案键');
  for (const key of leafKeys) {
    const value = text(key);
    assert.strictEqual(typeof value, 'string', '文案不是字符串: ' + key);
    assert.ok(value.length > 0, '文案为空: ' + key);
    assert.notStrictEqual(value, key, '文案未命中（返回了 key 本身）: ' + key);
  }
});

test('text() 支持占位符替换', () => {
  const rendered = text('delete.confirmMessage', { name: '午餐' });
  assert.strictEqual(typeof rendered, 'string');
  assert.ok(rendered.indexOf('午餐') !== -1, '占位符未被替换: ' + rendered);
  assert.ok(rendered.indexOf('{name}') === -1, '占位符残留: ' + rendered);

  const batch = text('delete.batchConfirm', { count: 3 });
  assert.ok(batch.indexOf('3') !== -1, 'count 占位符未被替换: ' + batch);
});

test('text() 未命中时返回 key 本身，非法入参返回空串', () => {
  assert.strictEqual(text('not.exist.key'), 'not.exist.key');
  assert.strictEqual(hasText('not.exist.key'), false);
  assert.strictEqual(text(''), '');
  assert.strictEqual(text(null), '');
  assert.strictEqual(text(undefined), '');
});

// ------------------------------------------------------- 导出字段顺序（D3）

test('导出字段顺序恰为 5 项', () => {
  assert.ok(Array.isArray(EXPORT_FIELD_ORDER));
  assert.strictEqual(EXPORT_FIELD_ORDER.length, 5);
});

test('导出字段顺序符合 D3：日期、收支、金额、分类、备注', () => {
  const expectedKeys = [
    RECORD_FIELDS.DATE,
    RECORD_FIELDS.TYPE,
    RECORD_FIELDS.AMOUNT_CENTS,
    RECORD_FIELDS.CATEGORY_ID,
    RECORD_FIELDS.NOTE,
  ];
  assert.deepStrictEqual(
    EXPORT_FIELD_ORDER.map((item) => item.key),
    expectedKeys
  );
  assert.deepStrictEqual(
    EXPORT_FIELD_ORDER.map((item) => item.label),
    ['日期', '收支', '金额', '分类', '备注']
  );
});

test('导出表头由字段顺序派生且长度一致', () => {
  assert.ok(Array.isArray(EXPORT_HEADERS));
  assert.strictEqual(EXPORT_HEADERS.length, EXPORT_FIELD_ORDER.length);
  assert.deepStrictEqual(
    EXPORT_HEADERS,
    EXPORT_FIELD_ORDER.map((item) => item.label)
  );
});

test('导出字段 key 均来自 D1 记录字段', () => {
  const recordFieldValues = Object.keys(RECORD_FIELDS).map((k) => RECORD_FIELDS[k]);
  for (const item of EXPORT_FIELD_ORDER) {
    assert.ok(
      recordFieldValues.indexOf(item.key) !== -1,
      '导出字段不在 D1 记录字段中: ' + item.key
    );
  }
});

// ------------------------------------------------------ 可访问性常量（N-08）

test('最小点击区为 44pt', () => {
  assert.strictEqual(a11y.MIN_TAP_SIZE, 44);
  assert.strictEqual(a11y.MIN_TAP_WIDTH, 44);
  assert.strictEqual(a11y.MIN_TAP_HEIGHT, 44);
});

test('最小点击区不小于 44pt（宽高均满足）', () => {
  assert.ok(a11y.MIN_TAP_WIDTH >= 44, '最小点击区宽度不足 44pt');
  assert.ok(a11y.MIN_TAP_HEIGHT >= 44, '最小点击区高度不足 44pt');
});

test('字号下限为正数且不超过点击区尺寸', () => {
  assert.strictEqual(typeof a11y.MIN_AMOUNT_FONT_SIZE, 'number');
  assert.strictEqual(typeof a11y.MIN_TOTAL_FONT_SIZE, 'number');
  assert.ok(a11y.MIN_AMOUNT_FONT_SIZE > 0);
  assert.ok(a11y.MIN_TOTAL_FONT_SIZE > 0);
  assert.ok(a11y.MIN_TOTAL_FONT_SIZE >= a11y.MIN_AMOUNT_FONT_SIZE);
});

// ------------------------------------------------------------ 收支符号

test('收支符号存在且非空', () => {
  assert.strictEqual(typeof a11y.EXPENSE_SIGN, 'string');
  assert.strictEqual(typeof a11y.INCOME_SIGN, 'string');
  assert.ok(a11y.EXPENSE_SIGN.length > 0, '支出符号为空');
  assert.ok(a11y.INCOME_SIGN.length > 0, '收入符号为空');
  assert.notStrictEqual(a11y.EXPENSE_SIGN, a11y.INCOME_SIGN, '收支符号不应相同');
});

test('支出符号为减号（U+2212），收入符号为加号', () => {
  assert.strictEqual(a11y.EXPENSE_SIGN, '\u2212');
  assert.strictEqual(a11y.INCOME_SIGN, '+');
});

test('TYPE_SIGN 映射与 signOf() 一致', () => {
  assert.strictEqual(a11y.TYPE_SIGN.expense, a11y.EXPENSE_SIGN);
  assert.strictEqual(a11y.TYPE_SIGN.income, a11y.INCOME_SIGN);
  assert.strictEqual(a11y.signOf('expense'), a11y.EXPENSE_SIGN);
  assert.strictEqual(a11y.signOf('income'), a11y.INCOME_SIGN);
  assert.strictEqual(a11y.signOf('unknown'), '');
});
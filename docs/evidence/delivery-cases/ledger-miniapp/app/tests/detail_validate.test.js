'use strict';

/**
 * 详情表单字段校验测试（W6-03 / F-07 / F-08 / C3）。
 *
 * 覆盖四类分支：
 *   1. 非法金额 → invalid_amount；
 *   2. 51 字备注 → note_too_long（50 字通过）；
 *   3. 支出分类用于收入 → invalid_category；
 *   4. 合法输入 → ok。
 *
 * 分类归属使用真实配置（miniprogram/config/categories.js）中的真实分类编号，
 * 不硬编码猜测的分类 id。
 */

const test = require('node:test');
const assert = require('node:assert');

const { validateDetailFields, STATUS, NOTE_MAX_LENGTH } = require('../src/detail/validate.js');
const categoriesConfig = require('../miniprogram/config/categories.js');

/** 真实支出分类编号 */
const EXPENSE_CATEGORY_ID = categoriesConfig.expense[0].id;
/** 真实收入分类编号 */
const INCOME_CATEGORY_ID = categoriesConfig.income[0].id;

/**
 * 构造合法字段。
 *
 * @param {object} [overrides]
 * @returns {object}
 */
function makeFields(overrides) {
  return Object.assign(
    {
      date: '2024-03-01',
      type: 'expense',
      amount_cents: 3500,
      category_id: EXPENSE_CATEGORY_ID,
      note: '午餐'
    },
    overrides
  );
}

// ------------------------------------------------------------ 合法输入

test('合法输入返回 ok', () => {
  const result = validateDetailFields(makeFields());

  assert.strictEqual(result.success, true, '合法输入必须成功');
  assert.strictEqual(result.status, 'ok', '合法输入状态必须是 ok');
  assert.strictEqual(result.error, undefined, '成功时不能带 error');
  assert.strictEqual(result.record.amount_cents, 3500);
  assert.strictEqual(result.record.type, 'expense');
  assert.strictEqual(result.record.category_id, EXPENSE_CATEGORY_ID);
  assert.strictEqual(result.record.note, '午餐');
});

test('收入类型搭配收入分类返回 ok', () => {
  const result = validateDetailFields(
    makeFields({ type: 'income', category_id: INCOME_CATEGORY_ID, amount_cents: 1 })
  );
  assert.strictEqual(result.success, true);
  assert.strictEqual(result.status, 'ok');
});

test('备注恰好 50 字通过，省略备注默认为空字符串', () => {
  const fifty = '备'.repeat(NOTE_MAX_LENGTH);
  const withFifty = validateDetailFields(makeFields({ note: fifty }));
  assert.strictEqual(withFifty.success, true, '50 字备注必须通过');
  assert.strictEqual(withFifty.record.note, fifty, '备注必须原样保留');

  const omitted = validateDetailFields(makeFields({ note: undefined }));
  assert.strictEqual(omitted.success, true);
  assert.strictEqual(omitted.record.note, '', '省略备注时默认为空字符串');
});

// ------------------------------------------------------------ 非法金额

test('非法金额返回 invalid_amount', () => {
  const badAmounts = [0, -1, -3500, 1.5, NaN, Infinity, '3500', null, undefined, {}, []];
  for (const amount of badAmounts) {
    const result = validateDetailFields(makeFields({ amount_cents: amount }));
    assert.strictEqual(result.success, false, '非法金额必须失败: ' + String(amount));
    assert.strictEqual(result.status, 'invalid_amount', '状态必须是 invalid_amount');
    assert.strictEqual(result.error, 'invalid_amount', '错误码必须是 invalid_amount');
    assert.strictEqual(result.field, 'amount_cents', '出错字段必须是 amount_cents');
  }
});

// ------------------------------------------------------------ 备注超长

test('51 字备注返回 note_too_long', () => {
  const tooLong = '备'.repeat(NOTE_MAX_LENGTH + 1);
  const result = validateDetailFields(makeFields({ note: tooLong }));

  assert.strictEqual(result.success, false, '51 字备注必须失败');
  assert.strictEqual(result.status, 'note_too_long', '状态必须是 note_too_long');
  assert.strictEqual(result.error, 'note_too_long', '错误码必须是 note_too_long');
  assert.strictEqual(result.field, 'note', '出错字段必须是 note');
});

test('备注按码点计数：51 个 emoji 返回 note_too_long', () => {
  const emoji = '😀'.repeat(NOTE_MAX_LENGTH + 1);
  const result = validateDetailFields(makeFields({ note: emoji }));
  assert.strictEqual(result.success, false);
  assert.strictEqual(result.status, 'note_too_long');
});

test('非字符串备注返回 invalid_note', () => {
  const result = validateDetailFields(makeFields({ note: 123 }));
  assert.strictEqual(result.success, false);
  assert.strictEqual(result.status, 'invalid_note');
  assert.strictEqual(result.field, 'note');
});

// ------------------------------------------------------------ 分类归属

test('支出分类用于收入返回 invalid_category', () => {
  const result = validateDetailFields(
    makeFields({ type: 'income', category_id: EXPENSE_CATEGORY_ID })
  );

  assert.strictEqual(result.success, false, '支出分类用于收入必须失败');
  assert.strictEqual(result.status, 'invalid_category', '状态必须是 invalid_category');
  assert.strictEqual(result.error, 'invalid_category', '错误码必须是 invalid_category');
  assert.strictEqual(result.field, 'category_id', '出错字段必须是 category_id');
});

test('收入分类用于支出返回 invalid_category', () => {
  const result = validateDetailFields(
    makeFields({ type: 'expense', category_id: INCOME_CATEGORY_ID })
  );
  assert.strictEqual(result.success, false);
  assert.strictEqual(result.status, 'invalid_category');
  assert.strictEqual(result.field, 'category_id');
});

test('未知 / 空 / 非字符串分类编号返回 invalid_category', () => {
  const badIds = ['__not_a_real_category__', '', '   ', null, undefined, 0, {}, []];
  for (const id of badIds) {
    const result = validateDetailFields(makeFields({ category_id: id }));
    assert.strictEqual(result.success, false, '非法分类必须失败: ' + String(id));
    assert.strictEqual(result.status, 'invalid_category', '状态必须是 invalid_category');
    assert.strictEqual(result.field, 'category_id');
  }
});

test('非法收支类型返回 invalid_type', () => {
  const result = validateDetailFields(makeFields({ type: 'other' }));
  assert.strictEqual(result.success, false);
  assert.strictEqual(result.status, 'invalid_type');
  assert.strictEqual(result.field, 'type');
});

// ------------------------------------------------------------ 纯函数语义

test('非对象入参返回 invalid_input', () => {
  for (const input of [null, undefined, 0, 'x', [], true]) {
    const result = validateDetailFields(input);
    assert.strictEqual(result.success, false, '非对象入参必须失败: ' + String(input));
    assert.strictEqual(result.status, 'invalid_input');
  }
});

test('不修改入参对象', () => {
  const fields = makeFields();
  const snapshot = JSON.stringify(fields);
  validateDetailFields(fields);
  assert.strictEqual(JSON.stringify(fields), snapshot, '入参对象被修改');
});

test('导出状态常量与备注上限', () => {
  assert.strictEqual(STATUS.OK, 'ok');
  assert.strictEqual(STATUS.INVALID_AMOUNT, 'invalid_amount');
  assert.strictEqual(STATUS.NOTE_TOO_LONG, 'note_too_long');
  assert.strictEqual(STATUS.INVALID_CATEGORY, 'invalid_category');
  assert.strictEqual(NOTE_MAX_LENGTH, 50);
});
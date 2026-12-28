'use strict';

// W3-06 备注输入与 50 字上限单测（F-08）
//
// 覆盖：
//   1. 备注可留空（''、null、undefined、非字符串均合法）；
//   2. 恰好 50 字保留，不截断、无标记；
//   3. 第 51 字被拒：结果长度为 50，返回 note_too_long 标记；
//   4. 长度按字符计数（emoji 等代理对字符算 1 个字）；
//   5. hasNote 判断备注是否非空。
//
// 仅使用 node:test + node:assert，不引入第三方依赖，不发起网络请求。

const test = require('node:test');
const assert = require('node:assert');
const path = require('node:path');

const MODULE_PATH = path.join(__dirname, '..', 'src', 'panel', 'note.js');
const noteModule = require(MODULE_PATH);

const { NOTE_MAX_LENGTH, NOTE_TOO_LONG, noteLength, setNote, hasNote } = noteModule;

/** 生成 n 个相同字符组成的字符串 */
function repeat(ch, n) {
  return new Array(n + 1).join(ch);
}

// ------------------------------------------------------------ 导出接口

test('导出所需函数与常量', () => {
  assert.strictEqual(typeof setNote, 'function');
  assert.strictEqual(typeof hasNote, 'function');
  assert.strictEqual(typeof noteLength, 'function');
  assert.strictEqual(NOTE_MAX_LENGTH, 50);
  assert.strictEqual(NOTE_TOO_LONG, 'note_too_long');
});

// ------------------------------------------------------- 空备注（可留空）

test('空字符串备注合法，无超长标记', () => {
  const result = setNote('');
  assert.strictEqual(result.note, '');
  assert.strictEqual(result.length, 0);
  assert.strictEqual(result.truncated, false);
  assert.strictEqual(result.note_too_long, false);
  assert.deepStrictEqual(result.flags, []);
});

test('null / undefined / 非字符串视为空备注', () => {
  for (const bad of [null, undefined, 0, 123, {}, [], true]) {
    const result = setNote(bad);
    assert.strictEqual(result.note, '', '非字符串输入未归一化为空备注: ' + String(bad));
    assert.strictEqual(result.length, 0);
    assert.strictEqual(result.truncated, false);
    assert.deepStrictEqual(result.flags, []);
  }
});

test('不传参数时返回空备注', () => {
  const result = setNote();
  assert.strictEqual(result.note, '');
  assert.strictEqual(result.length, 0);
  assert.strictEqual(result.note_too_long, false);
});

// ------------------------------------------------------- 50 字上限

test('恰好 50 字保留，不截断', () => {
  const input = repeat('字', 50);
  const result = setNote(input);
  assert.strictEqual(result.note, input);
  assert.strictEqual(result.length, 50);
  assert.strictEqual(result.truncated, false);
  assert.strictEqual(result.note_too_long, false);
  assert.deepStrictEqual(result.flags, []);
});

test('第 51 字被拒：结果长度为 50 并返回 note_too_long 标记', () => {
  const input = repeat('字', 51);
  const result = setNote(input);
  assert.strictEqual(result.length, 50, '截断后长度应为 50');
  assert.strictEqual(result.note, repeat('字', 50), '截断内容应为前 50 字');
  assert.strictEqual(result.truncated, true);
  assert.strictEqual(result.note_too_long, true);
  assert.ok(result.flags.includes(NOTE_TOO_LONG), '缺少 note_too_long 标记');
});

test('远超上限时仍截断到 50 字', () => {
  const result = setNote(repeat('a', 200));
  assert.strictEqual(result.note.length, 50);
  assert.strictEqual(result.length, 50);
  assert.strictEqual(result.note_too_long, true);
});

test('短备注原样保留', () => {
  const result = setNote('午饭 25 元');
  assert.strictEqual(result.note, '午饭 25 元');
  assert.strictEqual(result.length, 7);
  assert.strictEqual(result.truncated, false);
});

// ------------------------------------------------------- 按字符计数

test('长度按字符计数：emoji 算 1 个字', () => {
  assert.strictEqual(noteLength('😀'), 1);
  assert.strictEqual(noteLength('😀😀😀'), 3);

  const emoji50 = repeat('😀', 50);
  const ok = setNote(emoji50);
  assert.strictEqual(ok.note, emoji50, '50 个 emoji 不应被截断');
  assert.strictEqual(ok.length, 50);
  assert.strictEqual(ok.truncated, false);

  const emoji51 = repeat('😀', 51);
  const tooLong = setNote(emoji51);
  assert.strictEqual(tooLong.length, 50);
  assert.strictEqual(tooLong.note, emoji50, '截断不应拆开代理对字符');
  assert.strictEqual(tooLong.note_too_long, true);
});

test('中英文混排按字符计数', () => {
  const input = repeat('a', 25) + repeat('中', 25);
  const result = setNote(input);
  assert.strictEqual(result.length, 50);
  assert.strictEqual(result.truncated, false);

  const over = setNote(input + 'x');
  assert.strictEqual(over.length, 50);
  assert.strictEqual(over.note, input);
  assert.strictEqual(over.note_too_long, true);
});

test('noteLength 对空值返回 0', () => {
  assert.strictEqual(noteLength(''), 0);
  assert.strictEqual(noteLength(null), 0);
  assert.strictEqual(noteLength(undefined), 0);
  assert.strictEqual(noteLength(123), 0);
});

// ------------------------------------------------------- hasNote

test('hasNote 判断备注是否非空', () => {
  assert.strictEqual(hasNote('午饭'), true);
  assert.strictEqual(hasNote('  '), false, '纯空白视为无备注');
  assert.strictEqual(hasNote(''), false);
  assert.strictEqual(hasNote(null), false);
  assert.strictEqual(hasNote(undefined), false);
  assert.strictEqual(hasNote(0), false);
});

test('hasNote 可直接接收 setNote 的结果', () => {
  assert.strictEqual(hasNote(setNote('')), false);
  assert.strictEqual(hasNote(setNote('备注')), true);
  assert.strictEqual(hasNote(setNote(repeat('字', 80))), true);
});

// ------------------------------------------------------- 纯函数语义

test('setNote 不修改入参且多次调用结果一致', () => {
  const input = repeat('字', 60);
  const snapshot = input;
  const first = setNote(input);
  const second = setNote(input);
  assert.strictEqual(input, snapshot, '入参被修改');
  assert.deepStrictEqual(first, second);
  assert.notStrictEqual(first.flags, second.flags, 'flags 应为新数组');
});
'use strict';

/**
 * 记账面板备注输入（W3-06 / F-08）
 *
 * 职责：
 *   1. 备注可留空（空字符串合法，不报错）；
 *   2. 备注上限 50 字，长度按“字符”计数（而非 UTF-16 码元），
 *      因此 emoji 等代理对字符只算 1 个字；
 *   3. 超过 50 字时截断到 50 字，并返回 note_too_long 标记，
 *      表示“超出部分不可继续输入”；
 *   4. 提供 hasNote 判断备注是否非空。
 *
 * 本模块是纯逻辑，不依赖任何小程序运行时 API，可直接在 Node 中单测。
 */

/** 备注最大长度（按字符计数） */
const NOTE_MAX_LENGTH = 50;

/** 超长标记 */
const NOTE_TOO_LONG = 'note_too_long';

/**
 * 按字符（码点）切分字符串，保证 emoji 等代理对字符不被拆开。
 *
 * @param {string} text
 * @returns {string[]}
 */
function toChars(text) {
  return Array.from(text);
}

/**
 * 计算备注的字符长度（按码点计数）。
 *
 * @param {*} note
 * @returns {number}
 */
function noteLength(note) {
  if (typeof note !== 'string' || note === '') {
    return 0;
  }
  return toChars(note).length;
}

/**
 * 归一化备注输入：非字符串一律视为空备注。
 *
 * @param {*} note
 * @returns {string}
 */
function normalizeNote(note) {
  return typeof note === 'string' ? note : '';
}

/**
 * 设置备注。
 *
 * 返回值：
 *   - note:          归一化并截断后的备注（长度 ≤ 50 字符）
 *   - length:        截断后备注的字符长度
 *   - truncated:     是否发生了截断
 *   - flags:         标记数组，超长时包含 'note_too_long'
 *   - note_too_long: 布尔便捷字段，等价于 truncated
 *
 * 空备注（''、null、undefined、非字符串）合法，返回空备注且无标记。
 *
 * @param {*} note 用户输入的备注
 * @returns {{note: string, length: number, truncated: boolean, flags: string[], note_too_long: boolean}}
 */
function setNote(note) {
  const raw = normalizeNote(note);
  const chars = toChars(raw);
  const truncated = chars.length > NOTE_MAX_LENGTH;
  const value = truncated ? chars.slice(0, NOTE_MAX_LENGTH).join('') : raw;
  return {
    note: value,
    length: truncated ? NOTE_MAX_LENGTH : chars.length,
    truncated,
    flags: truncated ? [NOTE_TOO_LONG] : [],
    note_too_long: truncated,
  };
}

/**
 * 判断备注是否非空（去除首尾空白后仍有内容）。
 *
 * @param {*} note 备注字符串，或 setNote 的返回结果
 * @returns {boolean}
 */
function hasNote(note) {
  const value = note && typeof note === 'object' ? note.note : note;
  if (typeof value !== 'string') {
    return false;
  }
  return value.trim().length > 0;
}

module.exports = {
  NOTE_MAX_LENGTH,
  NOTE_TOO_LONG,
  noteLength,
  setNote,
  hasNote,
};
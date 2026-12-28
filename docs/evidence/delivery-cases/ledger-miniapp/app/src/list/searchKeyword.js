'use strict';

/**
 * 备注关键词搜索（M5 → C6，F-06 / F-08）。
 *
 * 契约：searchByKeyword(records, keyword) → records
 *   - keyword 先 trim；trim 后为空字符串时返回全部记录（保持原顺序）；
 *   - 关键词非空时，仅保留备注（note）包含该关键词的记录；
 *   - 备注为空（''、null、undefined、非字符串）的记录在关键词非空时不命中；
 *   - 匹配为纯字符串包含（区分大小写、不做分词、不做模糊匹配）。
 *
 * 纯函数：不修改入参 records 及其元素，返回新数组。
 */

/**
 * 归一化关键词：非字符串视为空关键词。
 *
 * @param {*} keyword
 * @returns {string} trim 后的关键词
 */
function normalizeKeyword(keyword) {
  if (typeof keyword !== 'string') return '';
  return keyword.trim();
}

/**
 * 按备注关键词过滤记录。
 *
 * @param {Array<object>} records 记录数组
 * @param {string} [keyword] 备注关键词
 * @returns {Array<object>} 命中的记录（新数组）
 */
function searchByKeyword(records, keyword) {
  const list = Array.isArray(records) ? records : [];
  const needle = normalizeKeyword(keyword);

  if (needle === '') {
    return list.slice();
  }

  return list.filter((record) => {
    if (record === null || typeof record !== 'object') return false;
    const note = record.note;
    if (typeof note !== 'string' || note === '') return false;
    return note.indexOf(needle) !== -1;
  });
}

module.exports = {
  searchByKeyword,
  normalizeKeyword
};
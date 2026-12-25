'use strict';

/**
 * 纯文本导出的行格式常量（F-10 / N-05）。
 *
 * 导出文本约定：
 *   - 每行一笔记录；
 *   - 每行固定 5 个字段，顺序为：日期、收支、金额、分类、备注；
 *   - 字段之间用制表符（\t）分隔；
 *   - 行与行之间用换行符（\n）分隔。
 *
 * 本模块只定义格式常量，供后续序列化 / 解析复用；
 * 不实现序列化、解析，也不读写任何存储。
 */

/**
 * 字段顺序（固定）：日期、收支、金额、分类、备注。
 * 对应记录模型中的 date / type / amount_cents / category_id / note。
 */
const FIELD_ORDER = Object.freeze(['date', 'type', 'amount', 'category', 'note']);

/** 每行字段数量（由 FIELD_ORDER 推导，固定为 5）。 */
const FIELD_COUNT = FIELD_ORDER.length;

/** 字段分隔符：制表符。 */
const DELIMITER = '\t';

/** 行分隔符：换行符。 */
const LINE_SEPARATOR = '\n';

module.exports = {
  FIELD_ORDER,
  FIELD_COUNT,
  DELIMITER,
  LINE_SEPARATOR
};
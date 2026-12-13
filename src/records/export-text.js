'use strict';

/**
 * 全量导出纯文本（F-10 / N-05 / N-06）。
 *
 * 通过参数注入的存储对象（M1 记录存储接口，提供 queryRecords）取得全部记录，
 * 逐条用 L3 的 serializeRecord 序列化为一行文本，再用 '\n' 连接成整段文本。
 *
 * 约定：
 *   - 行数恰等于记录条数 N，末尾无多余空行（不使用尾部换行）；
 *   - N = 0 时返回空字符串 ''；
 *   - 结果为纯字符串，直接交给页面复制；不写文件、不发起任何网络请求。
 *
 * 收支文本契约（与 L5 line-parser 的 ALLOWED_TYPES 一致）：
 *   M1 记录中的 type 为 'expense' / 'income'，而导出文本的收支字段必须是
 *   '支出' / '收入'。因此在序列化前统一做映射，保证 exportText 的输出
 *   能被 parseLine 解析、被 importText 无损恢复（exportText → importText 往返）。
 *
 * 返回契约（C8）：
 *   成功 → string（纯文本，可能为空字符串 ''）
 *   失败 → 抛出 Error，err.code 为错误标识：
 *          invalid_storage / query_failed / serialize_failed
 *   成功路径的返回类型恒为 string，调用方可直接当文本复制。
 */

const { serializeRecord } = require('./record-serializer');
const { LINE_SEPARATOR } = require('./export-format');

/** M1 记录 type → 导出文本收支字段的映射（与 line-parser 的 ALLOWED_TYPES 一致）。 */
const TYPE_TEXT = Object.freeze({
  expense: '支出',
  income: '收入'
});

/**
 * 构造带错误码的 Error。
 *
 * @param {string} code 错误标识
 * @param {string} message 错误说明
 * @returns {Error}
 */
function createError(code, message) {
  const err = new Error(message);
  err.code = code;
  return err;
}

/**
 * 把 M1 记录的 type 映射为导出文本的收支字段。
 *
 * 'expense' → '支出'，'income' → '收入'；
 * 已是中文文本（'支出' / '收入'）时原样保留，便于幂等处理；
 * 其余取值原样透传，交由序列化 / 解析环节判定格式。
 *
 * @param {*} type M1 记录的收支类型
 * @returns {*} 导出文本的收支字段
 */
function toTypeText(type) {
  if (typeof type === 'string' && Object.prototype.hasOwnProperty.call(TYPE_TEXT, type)) {
    return TYPE_TEXT[type];
  }
  return type;
}

/**
 * 把 M1 存储记录（下划线字段）映射为 L3 序列化器所需的记录（驼峰字段）。
 *
 * M1 记录结构：{ id, date, type, amount_cents, category_id, note }
 * L3 序列化入参：{ date, type, amountCents, categoryId, note }
 *
 * 其中 type 由 'expense' / 'income' 映射为 '支出' / '收入'，
 * 与 line-parser 的 ALLOWED_TYPES 保持一致。
 *
 * @param {object} record M1 存储记录
 * @returns {object} 序列化器入参
 */
function toSerializable(record) {
  if (record === null || typeof record !== 'object') {
    return record;
  }
  return {
    date: record.date,
    type: toTypeText(record.type),
    amountCents: record.amount_cents,
    categoryId: record.category_id,
    note: record.note
  };
}

/**
 * 从注入的存储对象读取全部记录。
 *
 * 使用 M1 的 queryRecords()（不传过滤条件即全量查询，异步返回）。
 *
 * @param {object} storage 注入的存储对象
 * @returns {Promise<Array<object>>} 记录数组
 */
async function readAllRecords(storage) {
  if (storage === null || typeof storage !== 'object') {
    throw createError('invalid_storage', '存储对象必须是对象');
  }
  if (typeof storage.queryRecords !== 'function') {
    throw createError('invalid_storage', '存储对象缺少 queryRecords 查询接口');
  }

  const result = await storage.queryRecords();
  if (!result || result.success !== true) {
    const code = result && typeof result.error === 'string' ? result.error : 'unknown';
    throw createError('query_failed', '查询记录失败：' + code);
  }

  return Array.isArray(result.records) ? result.records : [];
}

/**
 * 导出全部记录为纯文本。
 *
 * @param {object} storage 注入的存储对象（提供 queryRecords）
 * @returns {Promise<string>} 纯文本；N = 0 时为 ''
 * @throws {Error} err.code 为 invalid_storage / query_failed / serialize_failed
 */
async function exportText(storage) {
  const records = await readAllRecords(storage);

  const lines = [];
  for (let index = 0; index < records.length; index += 1) {
    const serialized = serializeRecord(toSerializable(records[index]));
    if (!serialized || serialized.ok !== true) {
      const reason =
        serialized && serialized.error && serialized.error.message
          ? serialized.error.message
          : '记录无法序列化';
      throw createError(
        'serialize_failed',
        '第 ' + (index + 1) + ' 条记录序列化失败：' + reason
      );
    }
    lines.push(serialized.line);
  }

  return lines.join(LINE_SEPARATOR);
}

module.exports = { exportText, TYPE_TEXT };

'use strict';

/**
 * 全量导出纯文本（F-10 / N-05 / N-06）。
 *
 * 通过参数注入的存储对象（M1 记录存储接口，需提供 queryRecords）取得全部记录，
 * 逐条用 L3 的 serializeRecord 序列化为一行文本，再用 '\n' 连接成整段文本。
 *
 * 约定：
 *   - 行数恰等于记录条数 N，末尾无多余空行（不使用尾部换行）；
 *   - N = 0 时返回空字符串 '';
 *   - 结果为纯字符串，直接交给页面复制；不写文件、不发起任何网络请求。
 *
 * 返回契约：
 *   成功 → { success: true, text: string, count: number }
 *   失败 → { success: false, error: string, message?: string }
 *          error 取值：invalid_storage / query_failed / serialize_failed
 */

const { serializeRecord } = require('./record-serializer');
const { LINE_SEPARATOR } = require('./export-format');

/**
 * 构造失败结果。
 *
 * @param {string} code 错误标识
 * @param {string} message 错误说明
 * @returns {{success: false, error: string, message: string}}
 */
function fail(code, message) {
  return { success: false, error: code, message };
}

/**
 * 从存储对象读取全部记录。
 *
 * 优先使用 queryRecords()（M1 查询接口，无过滤条件即全量）；
 * 若存储对象只提供 getAll()，则退化为调用 getAll()。
 *
 * @param {object} storage 注入的存储对象
 * @returns {Promise<Array<object>>} 记录数组
 */
async function readAllRecords(storage) {
  if (typeof storage.queryRecords === 'function') {
    const result = await storage.queryRecords();
    if (!result || result.success !== true) {
      const code = result && typeof result.error === 'string' ? result.error : 'query_failed';
      throw Object.assign(new Error('查询记录失败：' + code), { code: 'query_failed' });
    }
    return Array.isArray(result.records) ? result.records : [];
  }

  if (typeof storage.getAll === 'function') {
    const records = await storage.getAll();
    return Array.isArray(records) ? records : [];
  }

  throw Object.assign(new Error('存储对象缺少查询接口'), { code: 'invalid_storage' });
}

/**
 * 导出全部记录为纯文本。
 *
 * @param {object} storage 注入的存储对象（提供 queryRecords 或 getAll）
 * @returns {Promise<{success: true, text: string, count: number}
 *   | {success: false, error: string, message: string}>}
 */
async function exportText(storage) {
  if (storage === null || typeof storage !== 'object') {
    return fail('invalid_storage', '存储对象必须是对象');
  }

  let records;
  try {
    records = await readAllRecords(storage);
  } catch (err) {
    const code = err && err.code === 'invalid_storage' ? 'invalid_storage' : 'query_failed';
    return fail(code, err && err.message ? err.message : '读取记录失败');
  }

  const lines = [];
  for (let index = 0; index < records.length; index += 1) {
    const serialized = serializeRecord(records[index]);
    if (!serialized || serialized.ok !== true) {
      const reason =
        serialized && serialized.error && serialized.error.message
          ? serialized.error.message
          : '记录无法序列化';
      return fail('serialize_failed', '第 ' + (index + 1) + ' 条记录序列化失败：' + reason);
    }
    lines.push(serialized.line);
  }

  return {
    success: true,
    text: lines.join(LINE_SEPARATOR),
    count: lines.length
  };
}

module.exports = { exportText };
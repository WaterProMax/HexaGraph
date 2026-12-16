'use strict';

/**
 * 访问日志写入器（M6 / F-10）。
 *
 * 每次查看或导出记录时写入一条访问日志，包含：
 *   - operator_id：操作者
 *   - time：时间
 *   - activity_id：活动
 *   - action：动作（如 view / export）
 *   - scope：范围
 *
 * 日志中不得包含明文个人信息（phone / student_no 等）。写入时显式剔除
 * 这些明文字段；若调用方在 scope 等嵌套结构中夹带明文，同样会被剔除。
 */

/** 必填字段。 */
const REQUIRED_FIELDS = ['operator_id', 'time', 'activity_id', 'action', 'scope'];

/** 禁止出现在日志中的明文字段名（大小写不敏感）。 */
const FORBIDDEN_PLAINTEXT_KEYS = ['phone', 'student_no'];

/** 内存日志存储。 */
const accessLogs = [];

function isPlainObject(value) {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isForbiddenKey(key) {
  const normalized = String(key).toLowerCase();
  return FORBIDDEN_PLAINTEXT_KEYS.some(
    (forbidden) => normalized === forbidden || normalized.includes(forbidden),
  );
}

/**
 * 深拷贝并剔除含明文字段的值。
 * 数组逐项处理；对象按键过滤；原始值原样返回。
 */
function sanitize(value) {
  if (Array.isArray(value)) {
    return value.map((item) => sanitize(item));
  }
  if (isPlainObject(value)) {
    const result = {};
    for (const key of Object.keys(value)) {
      if (isForbiddenKey(key)) {
        continue;
      }
      result[key] = sanitize(value[key]);
    }
    return result;
  }
  return value;
}

function assertRequired(entry) {
  if (!isPlainObject(entry)) {
    throw new TypeError('writeAccessLog: entry 必须是对象');
  }
  for (const field of REQUIRED_FIELDS) {
    const value = entry[field];
    if (value === undefined || value === null) {
      throw new Error(`writeAccessLog: 缺少必填字段 ${field}`);
    }
    if (typeof value === 'string' && value.trim() === '') {
      throw new Error(`writeAccessLog: 必填字段 ${field} 不能为空`);
    }
  }
}

/**
 * 写入一条访问日志。
 *
 * @param {object} entry 访问日志条目
 * @returns {object} 已写入的日志记录（不含明文字段）
 */
function writeAccessLog(entry) {
  assertRequired(entry);

  const record = sanitize(entry);
  // 保证必填字段存在（sanitize 不会删除它们，因为字段名不在禁止列表中）。
  record.operator_id = entry.operator_id;
  record.time = entry.time;
  record.activity_id = entry.activity_id;
  record.action = entry.action;
  record.scope = sanitize(entry.scope);

  accessLogs.push(record);
  return record;
}

/**
 * 返回当前内存中的访问日志副本。
 *
 * @returns {object[]} 日志记录数组（深拷贝）
 */
function listAccessLogs() {
  return accessLogs.map((record) => sanitize(record));
}

module.exports = {
  writeAccessLog,
  listAccessLogs,
  REQUIRED_FIELDS,
  FORBIDDEN_PLAINTEXT_KEYS,
};

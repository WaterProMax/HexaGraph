'use strict';

/**
 * 打卡服务层（C5）。
 *
 * 职责：
 *   1. 查询当前排班负责人，校验打卡人是否为该条（duty_date + duty_item）的负责人；
 *   2. 非负责人返回 not_assignee 错误码；
 *   3. 负责人打卡时调用 repository 写入，返回 completed 与 checked_at；
 *      重复打卡返回首次打卡时间（幂等）。
 *
 * 不处理权限角色判断（forbidden 由上层路由/权限模块负责）。
 */

const repository = require('./repository');

/** 打卡记录表名，与 db/migrations/004_create_checkin.sql 保持一致。 */
const CHECKIN_TABLE = 'checkin_record';

/**
 * 排班表候选表名（按顺序探测）。
 * 排班数据由排班模块（M3）维护，本服务只读取，不写入。
 */
const ASSIGNMENT_TABLES = ['duty_assignment', 'duty_schedule', 'schedule'];

/** 错误码常量。 */
const ERROR_CODES = Object.freeze({
  NOT_ASSIGNEE: 'not_assignee',
  WRITE_FAILED: 'write_failed',
});

/**
 * 构造带错误码的业务错误。
 *
 * @param {string} code 错误码
 * @param {string} message 错误描述
 * @returns {Error & {code: string}}
 */
function createServiceError(code, message) {
  const err = new Error(message);
  /** @type {any} */ (err).code = code;
  return /** @type {Error & {code: string}} */ (err);
}

/**
 * 判断错误是否为“表不存在”类错误（用于排班表探测）。
 *
 * @param {unknown} err
 * @returns {boolean}
 */
function isMissingTableError(err) {
  if (!err || typeof err !== 'object') {
    return false;
  }
  const code = /** @type {{code?: unknown}} */ (err).code;
  if (code === 'SQLITE_ERROR' || code === '42P01' || code === 'ER_NO_SUCH_TABLE' || code === 1146) {
    const message = /** @type {{message?: unknown}} */ (err).message;
    if (typeof message === 'string') {
      return /no such table/i.test(message) || /does not exist/i.test(message) || /doesn't exist/i.test(message);
    }
  }
  const message = /** @type {{message?: unknown}} */ (err).message;
  return typeof message === 'string' && /no such table/i.test(message);
}

/**
 * 从排班记录中提取负责人 ID。
 * 兼容常见字段命名：user_id / assignee_id / assigneeId / user_id 等。
 *
 * @param {object|null} row
 * @returns {number|string|null}
 */
function extractAssigneeId(row) {
  if (!row || typeof row !== 'object') {
    return null;
  }
  const candidates = ['user_id', 'assignee_id', 'assigneeId', 'userId', 'assignee'];
  for (const key of candidates) {
    const value = /** @type {any} */ (row)[key];
    if (value !== undefined && value !== null) {
      return value;
    }
  }
  return null;
}

/**
 * 查询某条值班（duty_date + duty_item）的负责人 ID。
 *
 * 优先使用注入的 assignmentRepository（便于测试与后续排班模块对接）；
 * 否则按候选表名在数据库中探测排班表。
 *
 * @param {object} deps 依赖集合
 * @param {string} dutyDate 值班日期
 * @param {string} dutyItem 值班项
 * @returns {Promise<number|string|null>} 负责人 ID，未排班时返回 null
 */
async function findAssigneeId(deps, dutyDate, dutyItem) {
  const { assignmentRepository, db } = deps || {};

  if (assignmentRepository && typeof assignmentRepository.findAssignee === 'function') {
    const row = await assignmentRepository.findAssignee({ dutyDate, dutyItem });
    return extractAssigneeId(row);
  }

  if (!db || typeof db.get !== 'function') {
    return null;
  }

  for (const table of ASSIGNMENT_TABLES) {
    const sql =
      `SELECT * FROM ${table} WHERE duty_date = ? AND duty_item = ? LIMIT 1`;
    let row;
    try {
      row = await db.get(sql, [dutyDate, dutyItem]);
    } catch (err) {
      if (isMissingTableError(err)) {
        continue;
      }
      throw err;
    }
    return extractAssigneeId(row || null);
  }

  return null;
}

/**
 * 判断两个用户标识是否指向同一用户（兼容数字与字符串形式）。
 *
 * @param {unknown} a
 * @param {unknown} b
 * @returns {boolean}
 */
function isSameUser(a, b) {
  if (a === null || a === undefined || b === null || b === undefined) {
    return false;
  }
  return String(a) === String(b);
}

/**
 * 打卡（C5）。
 *
 * @param {string|number} user_id 打卡人标识
 * @param {string} duty_date 值日日期（YYYY-MM-DD）
 * @param {string} duty_item 值日项
 * @param {object} [deps] 依赖注入：{ db, repository, assignmentRepository, now }
 * @returns {Promise<{completed: boolean, checked_at: string}>}
 * @throws {Error & {code: 'not_assignee'|'write_failed'}}
 */
async function checkIn(user_id, duty_date, duty_item, deps) {
  const resolvedDeps = deps || {};
  const repo = resolvedDeps.repository || repository;
  const db = resolvedDeps.db;

  if (!db || typeof db.get !== 'function' || typeof db.run !== 'function') {
    throw createServiceError(ERROR_CODES.WRITE_FAILED, '数据库连接不可用，打卡写入失败');
  }

  // 1. 查询当前排班负责人
  const assigneeId = await findAssigneeId(resolvedDeps, duty_date, duty_item);

  // 2. 非负责人（含未排班）一律返回 not_assignee
  if (!isSameUser(assigneeId, user_id)) {
    throw createServiceError(ERROR_CODES.NOT_ASSIGNEE, '当前用户不是该值班项的负责人');
  }

  // 3. 负责人打卡：写入并返回首次打卡时间
  const checkedAt =
    typeof resolvedDeps.now === 'function' ? resolvedDeps.now() : new Date().toISOString();

  let result;
  try {
    result = await repo.insertCheckin(db, {
      dutyDate: duty_date,
      dutyItem: duty_item,
      userId: user_id,
      checkedAt,
    });
  } catch (err) {
    throw createServiceError(ERROR_CODES.WRITE_FAILED, '打卡写入失败');
  }

  const record = result && result.record ? result.record : null;
  const firstCheckedAt = record && record.checked_at ? record.checked_at : checkedAt;

  return {
    completed: true,
    checked_at: firstCheckedAt,
  };
}

module.exports = {
  checkIn,
  CHECKIN_TABLE,
  ERROR_CODES,
};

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
 *
 * 依赖注入约定（可选第四参数 deps，缺省时使用模块级默认依赖）：
 *   - db: 数据库连接（sqlite3 风格，需提供 get/run）
 *   - repository: 打卡记录数据访问层，默认 ./repository
 *   - assignmentRepository: 排班数据访问层，需提供 findAssignee({dutyDate, dutyItem})
 *   - now: () => string，返回当前时间戳（便于测试）
 *
 * 排班负责人查询只通过 assignmentRepository.findAssignee 完成，不猜测表结构；
 * 未注入排班数据访问层时视为无法确认负责人，按 not_assignee 处理。
 */

const repository = require('./repository');

/** 错误码常量（C5 声明的错误码集合）。 */
const ERROR_CODES = Object.freeze({
  FORBIDDEN: 'forbidden',
  NOT_ASSIGNEE: 'not_assignee',
  WRITE_FAILED: 'write_failed',
});

/**
 * 构造带错误码的业务错误。
 *
 * @param {string} code 错误码
 * @param {string} message 错误描述
 * @param {unknown} [cause] 原始错误，便于定位
 * @returns {Error & {code: string, cause?: unknown}}
 */
function createServiceError(code, message, cause) {
  const err = new Error(message);
  /** @type {any} */ (err).code = code;
  if (cause !== undefined) {
    /** @type {any} */ (err).cause = cause;
  }
  return /** @type {Error & {code: string}} */ (err);
}

/**
 * 从排班记录中提取负责人 ID。
 *
 * 排班记录字段为 assignee_id（见排班表迁移），同时兼容驼峰写法 assigneeId。
 *
 * @param {object|null} row
 * @returns {number|string|null}
 */
function extractAssigneeId(row) {
  if (!row || typeof row !== 'object') {
    return null;
  }
  const record = /** @type {any} */ (row);
  if (record.assignee_id !== undefined && record.assignee_id !== null) {
    return record.assignee_id;
  }
  if (record.assigneeId !== undefined && record.assigneeId !== null) {
    return record.assigneeId;
  }
  return null;
}

/**
 * 查询某条值班（duty_date + duty_item）的负责人 ID。
 *
 * @param {object} deps 依赖集合
 * @param {string} dutyDate 值班日期
 * @param {string} dutyItem 值班项
 * @returns {Promise<number|string|null>} 负责人 ID，未排班或无法查询时返回 null
 */
async function findAssigneeId(deps, dutyDate, dutyItem) {
  const assignmentRepository = deps && deps.assignmentRepository;
  if (!assignmentRepository || typeof assignmentRepository.findAssignee !== 'function') {
    return null;
  }
  const row = await assignmentRepository.findAssignee({ dutyDate, dutyItem });
  return extractAssigneeId(row);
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

  // 1. 查询当前排班负责人
  let assigneeId;
  try {
    assigneeId = await findAssigneeId(resolvedDeps, duty_date, duty_item);
  } catch (err) {
    // 排班查询异常无法确认负责人，按非负责人处理，避免误放行。
    throw createServiceError(ERROR_CODES.NOT_ASSIGNEE, '无法确认该值班项的负责人', err);
  }

  // 2. 非负责人（含未排班）一律返回 not_assignee
  if (!isSameUser(assigneeId, user_id)) {
    throw createServiceError(ERROR_CODES.NOT_ASSIGNEE, '当前用户不是该值班项的负责人');
  }

  // 3. 负责人打卡：写入并返回首次打卡时间
  if (!db || typeof db.get !== 'function' || typeof db.run !== 'function') {
    throw createServiceError(ERROR_CODES.WRITE_FAILED, '数据库连接不可用，打卡写入失败');
  }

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
    throw createServiceError(ERROR_CODES.WRITE_FAILED, '打卡写入失败', err);
  }

  // repository 在唯一键冲突时返回已存在记录，因此 checked_at 即首次打卡时间。
  const record = result && result.record ? result.record : null;
  if (!record || !record.checked_at) {
    throw createServiceError(ERROR_CODES.WRITE_FAILED, '打卡写入失败：未返回打卡记录');
  }

  return {
    completed: true,
    checked_at: record.checked_at,
  };
}

module.exports = {
  checkIn,
  ERROR_CODES,
};

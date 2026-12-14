'use strict';

/**
 * 角色与写操作常量定义（F-06 / C7 / M6）。
 *
 * 仅包含常量与纯函数，不涉及任何请求处理逻辑。
 */

/** 三类角色常量。 */
const ROLES = Object.freeze({
  MONITOR: '班长',
  STUDENT: '同学',
  TEACHER: '老师',
});

/** 写操作类型常量。 */
const ACTIONS = Object.freeze({
  SAVE_SCHEDULE: 'save_schedule',
  CHECK_IN: 'check_in',
});

/**
 * 角色-操作允许矩阵。
 * 排班保存仅限班长；打卡仅限同学。
 */
const PERMISSIONS = Object.freeze({
  [ROLES.MONITOR]: Object.freeze([ACTIONS.SAVE_SCHEDULE]),
  [ROLES.STUDENT]: Object.freeze([ACTIONS.CHECK_IN]),
  [ROLES.TEACHER]: Object.freeze([]),
});

/**
 * 判断某角色是否被允许执行某操作。
 * @param {string} role 角色（班长/同学/老师）
 * @param {string} action 操作类型（save_schedule/check_in）
 * @returns {boolean} 是否允许
 */
function isAllowed(role, action) {
  if (typeof role !== 'string' || typeof action !== 'string') {
    return false;
  }
  const allowedActions = PERMISSIONS[role];
  if (!allowedActions) {
    return false;
  }
  return allowedActions.includes(action);
}

module.exports = {
  ROLES,
  ACTIONS,
  PERMISSIONS,
  isAllowed,
};

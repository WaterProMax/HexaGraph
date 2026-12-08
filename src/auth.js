'use strict';

/**
 * 小程序侧身份入口与防刷校验封装（M2 / C2）
 *
 * 职责：
 *  - resolveOpenid(loginContext)：从微信登录态中取出 openid，缺失或为空时返回身份缺失错误；
 *  - assertCanReport(openid, floor_id, now, cooldown_minutes)：复用 src/identity.js 的冷却判定，
 *    允许时返回 { allowed: true, last_report_at }，拒绝时返回
 *    { allowed: false, error: 'cooldown_active', message: '稍后再报' }；
 *  - getLastReportAt(openid, floor_id)：只读查询最近一次上报时间。
 *
 * 隐私约束：本模块只处理 openid 与时间戳，不读取、不保存姓名、学号、手机号、位置等信息。
 */

const identity = require('./identity.js');

const ERROR_IDENTITY_MISSING = 'identity_missing';
const ERROR_COOLDOWN_ACTIVE = 'cooldown_active';
const ERROR_INVALID_INPUT = 'invalid_input';

const MESSAGE_IDENTITY_MISSING = '未获取到登录身份，请重新登录';
const MESSAGE_COOLDOWN_ACTIVE = '稍后再报';

function isNonEmptyString(value) {
  return typeof value === 'string' && value.trim().length > 0;
}

/**
 * 从微信登录态上下文中解析 openid。
 *
 * 兼容常见形态：
 *  - { openid }
 *  - { openId }
 *  - { userInfo: { openid } }
 *  - { data: { openid } }（云函数返回体）
 *
 * @param {object} loginContext 微信登录态上下文
 * @returns {{ok: true, openid: string} | {ok: false, error: string, message: string}}
 */
function resolveOpenid(loginContext) {
  const missing = {
    ok: false,
    error: ERROR_IDENTITY_MISSING,
    message: MESSAGE_IDENTITY_MISSING,
  };

  if (loginContext === null || typeof loginContext !== 'object') {
    return missing;
  }

  const candidates = [
    loginContext.openid,
    loginContext.openId,
    loginContext.userInfo && loginContext.userInfo.openid,
    loginContext.userInfo && loginContext.userInfo.openId,
    loginContext.data && loginContext.data.openid,
    loginContext.data && loginContext.data.openId,
  ];

  for (const candidate of candidates) {
    if (isNonEmptyString(candidate)) {
      return { ok: true, openid: candidate.trim() };
    }
  }
  return missing;
}

/**
 * 防刷校验：判断该 openid 是否可以在该楼层上报。
 *
 * @param {string} openid 微信登录标识
 * @param {string} floorId 目标楼层编号
 * @param {string|number|Date} now 当前时间
 * @param {number} cooldownMinutes 冷却分钟数
 * @returns {{allowed: boolean, last_report_at: (string|null), error?: string, message?: string}}
 */
function assertCanReport(openid, floorId, now, cooldownMinutes) {
  if (!isNonEmptyString(openid)) {
    return {
      allowed: false,
      last_report_at: null,
      error: ERROR_IDENTITY_MISSING,
      message: MESSAGE_IDENTITY_MISSING,
    };
  }

  const result = identity.checkCooldown(openid, floorId, now, cooldownMinutes);

  if (result.error === identity.ERROR_INVALID_INPUT) {
    return {
      allowed: false,
      last_report_at: null,
      error: ERROR_INVALID_INPUT,
      message: '上报参数不合法',
    };
  }

  if (result.allowed) {
    return { allowed: true, last_report_at: result.last_report_at };
  }

  return {
    allowed: false,
    last_report_at: result.last_report_at,
    error: ERROR_COOLDOWN_ACTIVE,
    message: MESSAGE_COOLDOWN_ACTIVE,
  };
}

/**
 * 只读查询：该 openid 在该楼层最近一次上报时间（ISO 字符串），无记录返回 null。
 */
function getLastReportAt(openid, floorId) {
  return identity.getLastReportAt(openid, floorId);
}

module.exports = {
  ERROR_IDENTITY_MISSING,
  ERROR_COOLDOWN_ACTIVE,
  ERROR_INVALID_INPUT,
  MESSAGE_IDENTITY_MISSING,
  MESSAGE_COOLDOWN_ACTIVE,
  resolveOpenid,
  assertCanReport,
  getLastReportAt,
};
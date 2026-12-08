'use strict';

/**
 * 上报者标识存储与冷却判定（M2 / C2）
 *
 * 隐私约束：只保存 openid 与最近一次上报时间戳，不保存姓名、学号、手机号、
 * 位置等任何个人信息。
 *
 * 存储结构（内部）：
 *   Map<openid, Map<floor_id, last_report_at(ISO 字符串)>>
 *
 * 冷却规则：now - last_report_at < cooldown_minutes 时拒绝上报（cooldown_active）；
 * 冷却按最近一次上报时间加冷却分钟数计算，跨日后自然失效。
 */

const ERROR_COOLDOWN_ACTIVE = 'cooldown_active';
const ERROR_INVALID_INPUT = 'invalid_input';

/** 内部存储：openid -> (floor_id -> 最近上报时间戳) */
const store = new Map();

function isNonEmptyString(value) {
  return typeof value === 'string' && value.trim().length > 0;
}

/** 把时间入参解析为毫秒数；非法返回 null。 */
function toMillis(value) {
  if (value instanceof Date) {
    const ms = value.getTime();
    return Number.isFinite(ms) ? ms : null;
  }
  if (typeof value === 'number') {
    return Number.isFinite(value) ? value : null;
  }
  if (typeof value === 'string' && value.trim().length > 0) {
    const ms = Date.parse(value);
    return Number.isFinite(ms) ? ms : null;
  }
  return null;
}

/** 归一化为 ISO 字符串时间戳。 */
function toTimestamp(value) {
  const ms = toMillis(value);
  return ms === null ? null : new Date(ms).toISOString();
}

/** 读取某 openid 在某楼层的最近上报时间（ISO 字符串），无记录返回 null。 */
function getLastReportAt(openid, floorId) {
  if (!isNonEmptyString(openid) || !isNonEmptyString(floorId)) {
    return null;
  }
  const floors = store.get(openid);
  if (!floors) {
    return null;
  }
  const last = floors.get(floorId);
  return last === undefined ? null : last;
}

/**
 * 冷却判定。
 *
 * @param {string} openid 微信登录标识
 * @param {string} floorId 目标楼层编号
 * @param {string|number|Date} now 当前时间
 * @param {number} cooldownMinutes 冷却分钟数（正整数）
 * @returns {{allowed: boolean, last_report_at: (string|null), error?: string}}
 *   - 允许：{ allowed: true, last_report_at }
 *   - 冷却中：{ allowed: false, last_report_at, error: 'cooldown_active' }
 *   - 入参非法：{ allowed: false, last_report_at: null, error: 'invalid_input' }
 */
function checkCooldown(openid, floorId, now, cooldownMinutes) {
  if (!isNonEmptyString(openid) || !isNonEmptyString(floorId)) {
    return { allowed: false, last_report_at: null, error: ERROR_INVALID_INPUT };
  }
  const nowMs = toMillis(now);
  if (nowMs === null) {
    return { allowed: false, last_report_at: null, error: ERROR_INVALID_INPUT };
  }
  if (!Number.isFinite(cooldownMinutes) || cooldownMinutes < 0) {
    return { allowed: false, last_report_at: null, error: ERROR_INVALID_INPUT };
  }

  const lastReportAt = getLastReportAt(openid, floorId);
  if (lastReportAt === null) {
    return { allowed: true, last_report_at: null };
  }

  const lastMs = toMillis(lastReportAt);
  const elapsedMs = nowMs - lastMs;
  const cooldownMs = cooldownMinutes * 60 * 1000;

  if (elapsedMs < cooldownMs) {
    return { allowed: false, last_report_at: lastReportAt, error: ERROR_COOLDOWN_ACTIVE };
  }
  return { allowed: true, last_report_at: lastReportAt };
}

/**
 * 记录一次上报，更新该 openid 在该楼层的最近上报时间。
 *
 * @returns {{ok: boolean, last_report_at?: string, error?: string}}
 */
function recordReport(openid, floorId, now) {
  if (!isNonEmptyString(openid) || !isNonEmptyString(floorId)) {
    return { ok: false, error: ERROR_INVALID_INPUT };
  }
  const timestamp = toTimestamp(now);
  if (timestamp === null) {
    return { ok: false, error: ERROR_INVALID_INPUT };
  }

  let floors = store.get(openid);
  if (!floors) {
    floors = new Map();
    store.set(openid, floors);
  }
  floors.set(floorId, timestamp);
  return { ok: true, last_report_at: timestamp };
}

/**
 * 导出存储快照（仅含 openid 与时间戳），用于审计与测试。
 * 返回 [{ openid, floor_id, last_report_at }]。
 */
function getStoreSnapshot() {
  const snapshot = [];
  for (const [openid, floors] of store) {
    for (const [floorId, lastReportAt] of floors) {
      snapshot.push({ openid, floor_id: floorId, last_report_at: lastReportAt });
    }
  }
  return snapshot;
}

/** 清空存储（测试或运维重置用）。 */
function resetStore() {
  store.clear();
}

module.exports = {
  ERROR_COOLDOWN_ACTIVE,
  ERROR_INVALID_INPUT,
  checkCooldown,
  recordReport,
  getLastReportAt,
  getStoreSnapshot,
  resetStore,
};
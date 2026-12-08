'use strict';

/**
 * 上报记录存储与写入（M3 / C3）
 *
 * 职责：
 *  - submitReport({ openid, building_id, floor_id, level, note, now })：
 *      1) 调用 M1 的楼栋楼层校验（src/validate.js），清单外楼栋楼层一律拒绝；
 *      2) 调用 M2 的冷却判定（src/identity.js），冷却期内重复上报被拒绝；
 *      3) 写入含 report_id、openid、building_id、floor_id、level、note、
 *         created_at、updated_at、report_date 的记录。
 *  - correctReport({ openid, report_id, level, note, now })：
 *      本人当天上报的一次修正，更新 level、note 与 updated_at，
 *      保留 created_at 与 report_date；非本人返回 not_owner，
 *      非当天或已修正返回 already_corrected。
 *  - getMyReports(openid, now)：按 openid 查询本人当天（自然日）上报记录列表。
 *
 * 不实现看板聚合（属 W4）。
 *
 * 隐私约束：只保存 openid 与上报内容，不保存姓名、学号、手机号、位置等信息。
 */

const config = require('./config.js');
const validate = require('./validate.js');
const identity = require('./identity.js');

const ERROR_INVALID_FLOOR = 'invalid_floor';
const ERROR_BUILDING_NOT_FOUND = 'building_not_found';
const ERROR_COOLDOWN_ACTIVE = 'cooldown_active';
const ERROR_INVALID_INPUT = 'invalid_input';
const ERROR_NOT_OWNER = 'not_owner';
const ERROR_ALREADY_CORRECTED = 'already_corrected';
const ERROR_REPORT_NOT_FOUND = 'report_not_found';

/** 空位档位取值（如有空位 / 紧张 / 无空位）。 */
const LEVELS = ['available', 'tight', 'full'];

/** 内部存储：report_id -> 记录 */
const store = new Map();
/** 自增序号，用于生成 report_id */
let sequence = 0;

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

/** 自然日（UTC 日期）字符串 YYYY-MM-DD。 */
function toReportDate(ms) {
  return new Date(ms).toISOString().slice(0, 10);
}

function nextReportId(ms) {
  sequence += 1;
  return `rpt-${ms}-${sequence}`;
}

function clone(value) {
  return JSON.parse(JSON.stringify(value));
}

/**
 * 提交一次上报。
 *
 * @param {object} input
 * @param {string} input.openid 上报者登录标识
 * @param {string} input.building_id 楼栋编号
 * @param {string} input.floor_id 楼层编号
 * @param {string} input.level 空位档位
 * @param {string} [input.note] 可选备注
 * @param {string|number|Date} [input.now] 当前时间，缺省为系统时间
 * @returns {{ok: true, report_id: string, created_at: string, report: object}
 *          | {ok: false, error: string, message?: string}}
 */
function submitReport(input) {
  const payload = input && typeof input === 'object' ? input : {};

  const openid = isNonEmptyString(payload.openid) ? payload.openid.trim() : null;
  const buildingId = isNonEmptyString(payload.building_id) ? payload.building_id.trim() : null;
  const floorId = isNonEmptyString(payload.floor_id) ? payload.floor_id.trim() : null;
  const level = isNonEmptyString(payload.level) ? payload.level.trim() : null;
  const note = isNonEmptyString(payload.note) ? payload.note.trim() : '';

  if (!openid || !buildingId || !floorId || !level) {
    return { ok: false, error: ERROR_INVALID_INPUT, message: '上报参数不合法' };
  }
  if (!LEVELS.includes(level)) {
    return { ok: false, error: ERROR_INVALID_INPUT, message: '空位档位不合法' };
  }

  const nowMs = payload.now === undefined ? Date.now() : toMillis(payload.now);
  if (nowMs === null) {
    return { ok: false, error: ERROR_INVALID_INPUT, message: '上报时间不合法' };
  }

  // 1) 楼栋楼层校验（M1）
  const floorCheck = validate.validateBuildingFloor(buildingId, floorId);
  if (!floorCheck.valid) {
    if (floorCheck.error === validate.ERROR_BUILDING_NOT_FOUND) {
      return { ok: false, error: ERROR_BUILDING_NOT_FOUND, message: '楼栋不在清单内' };
    }
    if (floorCheck.error === validate.ERROR_INVALID_FLOOR) {
      return { ok: false, error: ERROR_INVALID_FLOOR, message: '楼层不在清单内' };
    }
    return { ok: false, error: ERROR_INVALID_INPUT, message: '上报参数不合法' };
  }

  // 2) 冷却判定（M2）
  const cooldown = identity.checkCooldown(
    openid,
    floorId,
    nowMs,
    config.getCooldownMinutes()
  );
  if (!cooldown.allowed) {
    if (cooldown.error === identity.ERROR_COOLDOWN_ACTIVE) {
      return { ok: false, error: ERROR_COOLDOWN_ACTIVE, message: '稍后再报' };
    }
    return { ok: false, error: ERROR_INVALID_INPUT, message: '上报参数不合法' };
  }

  // 3) 写入记录
  const createdAt = new Date(nowMs).toISOString();
  const reportId = nextReportId(nowMs);
  const record = {
    report_id: reportId,
    openid,
    building_id: buildingId,
    floor_id: floorId,
    level,
    note,
    created_at: createdAt,
    updated_at: null,
    report_date: toReportDate(nowMs),
  };
  store.set(reportId, record);

  // 同步 M2 的最近上报时间，保证冷却判定与记录一致
  identity.recordReport(openid, floorId, nowMs);

  return { ok: true, report_id: reportId, created_at: createdAt, report: clone(record) };
}

/**
 * 修正本人当天的一次上报。
 *
 * 校验顺序：
 *  1) 入参合法（openid、report_id、level）；
 *  2) 记录存在（否则 report_not_found）；
 *  3) 记录属于当前 openid（否则 not_owner）；
 *  4) 记录属于当天且尚未修正（否则 already_corrected）。
 *
 * 成功后更新 level、note 与 updated_at，保留 created_at、report_date、
 * building_id、floor_id 与 report_id。
 *
 * @param {object} input
 * @param {string} input.openid 修正者登录标识
 * @param {string} input.report_id 待修正记录编号
 * @param {string} input.level 新的空位档位
 * @param {string} [input.note] 新的备注
 * @param {string|number|Date} [input.now] 修正时间，缺省为系统时间
 * @returns {{ok: true, report_id: string, created_at: string, updated_at: string, report: object}
 *          | {ok: false, error: string, message?: string}}
 */
function correctReport(input) {
  const payload = input && typeof input === 'object' ? input : {};

  const openid = isNonEmptyString(payload.openid) ? payload.openid.trim() : null;
  const reportId = isNonEmptyString(payload.report_id) ? payload.report_id.trim() : null;
  const level = isNonEmptyString(payload.level) ? payload.level.trim() : null;
  const note = isNonEmptyString(payload.note) ? payload.note.trim() : '';

  if (!openid || !reportId || !level) {
    return { ok: false, error: ERROR_INVALID_INPUT, message: '修正参数不合法' };
  }
  if (!LEVELS.includes(level)) {
    return { ok: false, error: ERROR_INVALID_INPUT, message: '空位档位不合法' };
  }

  const nowMs = payload.now === undefined ? Date.now() : toMillis(payload.now);
  if (nowMs === null) {
    return { ok: false, error: ERROR_INVALID_INPUT, message: '修正时间不合法' };
  }

  const record = store.get(reportId);
  if (!record) {
    return { ok: false, error: ERROR_REPORT_NOT_FOUND, message: '上报记录不存在' };
  }
  if (record.openid !== openid) {
    return { ok: false, error: ERROR_NOT_OWNER, message: '只能修正本人的上报' };
  }
  if (record.report_date !== toReportDate(nowMs) || record.updated_at !== null) {
    return { ok: false, error: ERROR_ALREADY_CORRECTED, message: '该上报已不可修正' };
  }

  record.level = level;
  record.note = note;
  record.updated_at = new Date(nowMs).toISOString();

  return {
    ok: true,
    report_id: record.report_id,
    created_at: record.created_at,
    updated_at: record.updated_at,
    report: clone(record),
  };
}

/**
 * 查询本人当天（自然日）上报记录列表，按上报时间升序。
 *
 * @param {string} openid 上报者登录标识
 * @param {string|number|Date} [now] 当前时间，缺省为系统时间
 * @returns {Array<object>} 记录列表；入参非法时返回空数组
 */
function getMyReports(openid, now) {
  if (!isNonEmptyString(openid)) {
    return [];
  }
  const nowMs = now === undefined ? Date.now() : toMillis(now);
  if (nowMs === null) {
    return [];
  }
  const targetDate = toReportDate(nowMs);
  const targetOpenid = openid.trim();

  const result = [];
  for (const record of store.values()) {
    if (record.openid === targetOpenid && record.report_date === targetDate) {
      result.push(clone(record));
    }
  }
  result.sort((a, b) => {
    const diff = Date.parse(a.created_at) - Date.parse(b.created_at);
    return diff !== 0 ? diff : a.report_id.localeCompare(b.report_id);
  });
  return result;
}

/** 按 report_id 读取记录（只读副本），不存在返回 null。 */
function getReportById(reportId) {
  if (!isNonEmptyString(reportId)) {
    return null;
  }
  const record = store.get(reportId);
  return record ? clone(record) : null;
}

/** 导出全部记录快照（测试与审计用）。 */
function getStoreSnapshot() {
  return Array.from(store.values()).map(clone);
}

/** 清空存储（测试或运维重置用）。 */
function resetStore() {
  store.clear();
  sequence = 0;
}

module.exports = {
  LEVELS,
  ERROR_INVALID_FLOOR,
  ERROR_BUILDING_NOT_FOUND,
  ERROR_COOLDOWN_ACTIVE,
  ERROR_INVALID_INPUT,
  ERROR_NOT_OWNER,
  ERROR_ALREADY_CORRECTED,
  ERROR_REPORT_NOT_FOUND,
  submitReport,
  correctReport,
  getMyReports,
  getReportById,
  getStoreSnapshot,
  resetStore,
};
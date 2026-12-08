'use strict';

/**
 * “我的上报”页界面逻辑（M5 / F-07 / N-01 / C3）
 *
 * 本模块只做界面层组装与展示，不重复实现底层能力：
 *  - 本人当天上报记录查询来自 C3（src/reports.js 的 getMyReports）；
 *  - 修正提交来自 C3（src/reports.js 的 correctReport）；
 *  - 修正成功后同时刷新“我的上报”列表与看板数据（C4，经 src/pages/board.js）。
 *
 * 界面约定：
 *  - 列表展示每条记录的档位文字标签、备注、上报时间、修正时间；
 *  - 未修正记录提供一次修正入口（can_correct = true）；
 *  - 已修正记录不再提供修正入口（can_correct = false），并展示修正时间；
 *  - 修正提交成功后列表与看板同步刷新。
 */

const config = require('../config.js');
const reports = require('../reports.js');
const boardPage = require('./board.js');

/** 页面使用的档位文字标签。 */
const LABEL_AVAILABLE = '有空位';
const LABEL_TIGHT = '紧张';
const LABEL_FULL = '无空位';

/** 档位 -> 页面文字标签。 */
const LEVEL_LABELS = {
  available: LABEL_AVAILABLE,
  tight: LABEL_TIGHT,
  full: LABEL_FULL,
};

/** 上报页可选的档位选项（文字标签 + 档位值）。 */
const LEVEL_OPTIONS = [
  { level: 'available', label: LABEL_AVAILABLE },
  { level: 'tight', label: LABEL_TIGHT },
  { level: 'full', label: LABEL_FULL },
];

/** 修正入口文案。 */
const ACTION_CORRECT = '修正';
const ACTION_CORRECTED = '已修正';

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

/** 档位 -> 页面文字标签；未知档位原样返回。 */
function levelLabel(level) {
  return LEVEL_LABELS[level] || String(level === undefined || level === null ? '' : level);
}

/** 时间字符串 -> 展示文案；空值返回 null。 */
function formatTime(value) {
  if (!isNonEmptyString(value)) {
    return null;
  }
  const ms = toMillis(value);
  if (ms === null) {
    return null;
  }
  return new Date(ms).toISOString().replace('T', ' ').replace('.000Z', '');
}

/** 楼栋名称（来自 C1）；未知楼栋回退为编号。 */
function buildingName(buildingId) {
  const found = config.getBuildings().find((item) => item.building_id === buildingId);
  return found ? found.name : buildingId;
}

/** 楼层名称（来自 C1）；未知楼层回退为编号。 */
function floorName(buildingId, floorId) {
  const floors = config.getFloors(buildingId);
  if (!Array.isArray(floors)) {
    return floorId;
  }
  const found = floors.find((item) => item.floor_id === floorId);
  return found ? found.name : floorId;
}

/**
 * 把 C3 的一条上报记录转换为“我的上报”列表展示模型。
 *
 * @param {object} record C3 记录
 * @returns {{report_id: string, building_id: string, building_name: string,
 *            floor_id: string, floor_name: string, level: string,
 *            level_label: string, note: string, created_at: string,
 *            updated_at: (string|null), created_text: (string|null),
 *            updated_text: (string|null), corrected: boolean,
 *            can_correct: boolean, action_label: string, text: string}}
 */
function toReportView(record) {
  const corrected = isNonEmptyString(record.updated_at);
  const createdText = formatTime(record.created_at);
  const updatedText = corrected ? formatTime(record.updated_at) : null;
  const label = levelLabel(record.level);
  const note = isNonEmptyString(record.note) ? record.note.trim() : '';
  const bName = buildingName(record.building_id);
  const fName = floorName(record.building_id, record.floor_id);

  const parts = [`${bName} ${fName}：${label}`];
  if (note) {
    parts.push(`备注：${note}`);
  }
  if (createdText) {
    parts.push(`上报时间：${createdText}`);
  }
  if (updatedText) {
    parts.push(`修正时间：${updatedText}`);
  }

  return {
    report_id: record.report_id,
    building_id: record.building_id,
    building_name: bName,
    floor_id: record.floor_id,
    floor_name: fName,
    level: record.level,
    level_label: label,
    note,
    created_at: record.created_at,
    updated_at: corrected ? record.updated_at : null,
    created_text: createdText,
    updated_text: updatedText,
    corrected,
    // 未修正记录提供一次修正入口；已修正记录不再提供
    can_correct: !corrected,
    action_label: corrected ? ACTION_CORRECTED : ACTION_CORRECT,
    text: parts.join('，'),
  };
}

/**
 * 创建“我的上报”页界面状态。
 *
 * @param {object} [options]
 * @param {string} [options.openid] 当前登录用户标识
 * @param {string|number|Date} [options.now] 当前时间，缺省为系统时间
 * @param {object} [options.board] 可复用的看板页控制器（缺省内部创建）
 * @returns {object} 页面控制器
 */
function createMyReportsPage(options) {
  const opts = options && typeof options === 'object' ? options : {};

  const state = {
    openid: isNonEmptyString(opts.openid) ? opts.openid.trim() : null,
    reports: [],
    error: null,
    last_correction: null,
  };

  let fixedNow = opts.now === undefined ? null : opts.now;

  /** 当前时间：显式传入优先，否则系统时间。 */
  function currentNow() {
    return fixedNow === null ? Date.now() : fixedNow;
  }

  // 看板页控制器：修正成功后需要同步刷新看板数据
  const board = opts.board && typeof opts.board.refresh === 'function'
    ? opts.board
    : boardPage.createBoardPage({ now: opts.now });

  /** 设置当前登录用户。 */
  function setOpenid(openid) {
    state.openid = isNonEmptyString(openid) ? openid.trim() : null;
    return state.openid;
  }

  /** 从 C3 拉取本人当天上报记录并生成列表展示模型。 */
  function refresh() {
    if (!state.openid) {
      state.reports = [];
      state.error = 'not_logged_in';
      return { ok: false, error: 'not_logged_in', reports: [] };
    }
    const list = reports.getMyReports(state.openid, currentNow());
    state.reports = list.map(toReportView);
    state.error = null;
    return { ok: true, reports: state.reports };
  }

  /** 列表展示模型（只读副本）。 */
  function getReportViews() {
    return state.reports.map((item) => Object.assign({}, item));
  }

  /** 按 report_id 取单条展示模型。 */
  function getReportView(reportId) {
    const found = state.reports.find((item) => item.report_id === reportId);
    return found ? Object.assign({}, found) : null;
  }

  /** 未修正记录（可提供修正入口）。 */
  function getCorrectableReports() {
    return getReportViews().filter((item) => item.can_correct);
  }

  /** 修正页可选项。 */
  function getLevelOptions() {
    return LEVEL_OPTIONS.map((item) => ({ level: item.level, label: item.label }));
  }

  /**
   * 提交一次修正（C3），成功后刷新列表与看板数据。
   *
   * @param {object} input
   * @param {string} input.report_id 待修正记录编号
   * @param {string} input.level 新的空位档位
   * @param {string} [input.note] 新的备注
   * @param {string} [input.openid] 覆盖当前登录用户
   * @returns {{ok: true, report_id: string, updated_at: string,
   *            reports: Array<object>, board: object}
   *          | {ok: false, error: string, message?: string}}
   */
  function correctReport(input) {
    const payload = input && typeof input === 'object' ? input : {};
    const openid = isNonEmptyString(payload.openid)
      ? payload.openid.trim()
      : state.openid;

    if (!openid) {
      state.last_correction = { ok: false, error: 'not_logged_in' };
      return { ok: false, error: 'not_logged_in', message: '请先登录' };
    }

    // 已修正记录不再提供修正入口：界面层直接拦截
    const current = state.reports.find((item) => item.report_id === payload.report_id);
    if (current && !current.can_correct) {
      state.last_correction = { ok: false, error: reports.ERROR_ALREADY_CORRECTED };
      return {
        ok: false,
        error: reports.ERROR_ALREADY_CORRECTED,
        message: '该上报已不可修正',
      };
    }

    const result = reports.correctReport({
      openid,
      report_id: payload.report_id,
      level: payload.level,
      note: payload.note,
      now: currentNow(),
    });

    if (!result.ok) {
      state.last_correction = { ok: false, error: result.error, message: result.message };
      return { ok: false, error: result.error, message: result.message };
    }

    state.last_correction = {
      ok: true,
      report_id: result.report_id,
      updated_at: result.updated_at,
    };

    // 修正成功后刷新列表与看板数据
    const refreshed = refresh();
    const boardResult = board.refresh();

    return {
      ok: true,
      report_id: result.report_id,
      updated_at: result.updated_at,
      reports: refreshed.reports,
      board: boardResult,
    };
  }

  /** 只读状态快照。 */
  function getState() {
    return {
      openid: state.openid,
      reports: getReportViews(),
      error: state.error,
      last_correction: state.last_correction,
    };
  }

  /** 设置当前时间（测试或定时刷新用）。 */
  function setNow(value) {
    fixedNow = value === undefined ? null : value;
    if (typeof board.setNow === 'function') {
      board.setNow(value);
    }
  }

  refresh();

  return {
    setOpenid,
    refresh,
    getReportViews,
    getReportView,
    getCorrectableReports,
    getLevelOptions,
    correctReport,
    getState,
    setNow,
  };
}

module.exports = {
  LABEL_AVAILABLE,
  LABEL_TIGHT,
  LABEL_FULL,
  LEVEL_LABELS,
  LEVEL_OPTIONS,
  ACTION_CORRECT,
  ACTION_CORRECTED,
  levelLabel,
  formatTime,
  toReportView,
  createMyReportsPage,
};
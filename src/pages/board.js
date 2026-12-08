'use strict';

/**
 * 看板页与上报页的界面逻辑（M5 / F-01 / F-02 / F-03 / F-06 / N-01 / N-06）
 *
 * 本模块只做界面层组装，不重复实现底层能力：
 *  - 楼栋清单与所选楼栋楼层清单来自 C1（src/config.js）；
 *  - 看板数据来自 C4（src/board.js 的 getBoard）；
 *  - 上报写入来自 C3（src/reports.js 的 submitReport）。
 *
 * 界面约定：
 *  - 状态一律以文字标签呈现（有空位 / 紧张 / 无空位 / 暂无数据），颜色仅作辅助；
 *  - 每个楼层展示“x 分钟前上报”，无上报时展示“暂无数据”；
 *  - stale 为真时追加“信息可能过期”文字标记；
 *  - 切换楼栋后只展示该楼栋楼层；
 *  - 提交上报后重新拉取看板数据刷新。
 */

const config = require('../config.js');
const board = require('../board.js');
const reports = require('../reports.js');

/** 页面使用的状态文字标签（与 C4 输出保持一致）。 */
const LABEL_AVAILABLE = '有空位';
const LABEL_TIGHT = '紧张';
const LABEL_FULL = '无空位';
const LABEL_NO_DATA = '暂无数据';
const MESSAGE_STALE = '信息可能过期';

/**
 * 档位 -> 页面文字标签。
 * C4 输出的 status_label 直接沿用；这里额外提供档位到页面标签的映射，
 * 供上报页按钮文案使用。
 */
const LEVEL_LABELS = {
  available: LABEL_AVAILABLE,
  tight: LABEL_TIGHT,
  full: LABEL_FULL,
};

/** 状态标签 -> 辅助颜色（颜色仅作辅助，文字标签才是主信息）。 */
const STATUS_COLORS = {
  [LABEL_AVAILABLE]: 'green',
  [LABEL_TIGHT]: 'orange',
  [LABEL_FULL]: 'red',
  [LABEL_NO_DATA]: 'gray',
};

/** 上报页可选的档位选项（文字标签 + 档位值）。 */
const LEVEL_OPTIONS = [
  { level: 'available', label: LABEL_AVAILABLE },
  { level: 'tight', label: LABEL_TIGHT },
  { level: 'full', label: LABEL_FULL },
];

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

/** 把 C4 的 status_label 归一化为页面文字标签。 */
function normalizeStatusLabel(label) {
  if (label === LABEL_AVAILABLE || label === LABEL_TIGHT || label === LABEL_FULL) {
    return label;
  }
  if (label === LABEL_NO_DATA) {
    return LABEL_NO_DATA;
  }
  // C4 内部档位文案（如“基本满”“已满”）映射到页面标签
  if (label === '基本满') {
    return LABEL_TIGHT;
  }
  if (label === '已满') {
    return LABEL_FULL;
  }
  return LABEL_NO_DATA;
}

/** 生成“x 分钟前上报”文案；无上报返回 null。 */
function formatMinutesAgo(minutesAgo) {
  if (typeof minutesAgo !== 'number' || !Number.isFinite(minutesAgo) || minutesAgo < 0) {
    return null;
  }
  return `${Math.floor(minutesAgo)} 分钟前上报`;
}

/**
 * 把 C4 的一行楼层数据转换为页面展示模型。
 *
 * @param {object} row C4 楼层行
 * @returns {{building_id: string, building_name: string, floor_id: string,
 *            floor_name: string, status_label: string, status_color: string,
 *            minutes_ago: (number|null), time_text: (string|null),
 *            stale: boolean, stale_text: (string|null), text: string}}
 */
function toFloorView(row) {
  const statusLabel = normalizeStatusLabel(row.status_label);
  const hasReport = typeof row.minutes_ago === 'number' && Number.isFinite(row.minutes_ago);
  const timeText = hasReport ? formatMinutesAgo(row.minutes_ago) : null;
  const stale = row.stale === true;
  const staleText = stale ? MESSAGE_STALE : null;

  const parts = [`${row.floor_name}：${statusLabel}`];
  if (timeText) {
    parts.push(timeText);
  }
  if (staleText) {
    parts.push(staleText);
  }

  return {
    building_id: row.building_id,
    building_name: row.building_name,
    floor_id: row.floor_id,
    floor_name: row.floor_name,
    status_label: statusLabel,
    status_color: STATUS_COLORS[statusLabel] || 'gray',
    minutes_ago: hasReport ? Math.floor(row.minutes_ago) : null,
    time_text: timeText,
    stale,
    stale_text: staleText,
    text: parts.join('，'),
  };
}

/**
 * 创建看板页 / 上报页的界面状态。
 *
 * @param {object} [options]
 * @param {string} [options.building_id] 初始选中楼栋，缺省取楼栋清单第一项
 * @param {string|number|Date} [options.now] 当前时间，缺省为系统时间
 * @returns {object} 页面控制器
 */
function createBoardPage(options) {
  const opts = options && typeof options === 'object' ? options : {};

  const state = {
    buildings: [],
    building_id: null,
    floors: [],
    groups: [],
    stale_threshold_minutes: config.getStaleThresholdMinutes(),
    cooldown_minutes: config.getCooldownMinutes(),
    error: null,
    last_submit: null,
  };

  let fixedNow = opts.now === undefined ? null : opts.now;

  /** 当前时间：显式传入优先，否则系统时间。 */
  function currentNow() {
    return fixedNow === null ? Date.now() : fixedNow;
  }

  /** 从 C1 拉取楼栋清单与所选楼栋楼层清单。 */
  function loadBuildings() {
    state.buildings = config.getBuildings();
    state.stale_threshold_minutes = config.getStaleThresholdMinutes();
    state.cooldown_minutes = config.getCooldownMinutes();

    const requested = isNonEmptyString(opts.building_id) ? opts.building_id.trim() : null;
    const initial = requested && config.hasBuilding(requested)
      ? requested
      : (state.buildings[0] ? state.buildings[0].building_id : null);
    state.building_id = initial;
    loadFloors();
    return state.buildings;
  }

  /** 从 C1 拉取当前楼栋的楼层清单。 */
  function loadFloors() {
    if (state.building_id === null) {
      state.floors = [];
      return state.floors;
    }
    const floors = config.getFloors(state.building_id);
    state.floors = Array.isArray(floors) ? floors : [];
    return state.floors;
  }

  /**
   * 从 C4 拉取看板数据并按楼栋分组渲染。
   * 只展示当前选中楼栋的楼层。
   */
  function refresh() {
    const result = board.getBoard({ building_id: state.building_id, now: currentNow() });
    if (!result.ok) {
      state.error = result.error || 'board_unavailable';
      state.groups = [];
      return { ok: false, error: state.error, groups: [] };
    }
    state.error = null;
    state.stale_threshold_minutes = result.stale_threshold_minutes;

    const groups = (result.groups || []).map((group) => ({
      building_id: group.building_id,
      building_name: group.building_name,
      title: group.building_name,
      floors: (group.floors || []).map(toFloorView),
    }));

    // 切换楼栋后只展示该楼栋楼层
    state.groups = state.building_id === null
      ? groups
      : groups.filter((group) => group.building_id === state.building_id);

    return { ok: true, groups: state.groups };
  }

  /** 切换楼栋：更新楼层清单并重新拉取看板。 */
  function switchBuilding(buildingId) {
    if (!isNonEmptyString(buildingId) || !config.hasBuilding(buildingId.trim())) {
      state.error = 'building_not_found';
      return { ok: false, error: 'building_not_found' };
    }
    state.building_id = buildingId.trim();
    loadFloors();
    return refresh();
  }

  /** 当前选中楼栋的楼层展示列表（扁平）。 */
  function getFloorViews() {
    return state.groups.reduce((acc, group) => acc.concat(group.floors), []);
  }

  /** 按 floor_id 取楼层展示模型。 */
  function getFloorView(floorId) {
    return getFloorViews().find((floor) => floor.floor_id === floorId) || null;
  }

  /** 上报页可选项。 */
  function getLevelOptions() {
    return LEVEL_OPTIONS.map((item) => ({ level: item.level, label: item.label }));
  }

  /**
   * 提交上报（C3），成功后重新拉取看板数据刷新。
   *
   * @param {object} input
   * @param {string} input.openid 上报者登录标识
   * @param {string} [input.building_id] 楼栋，缺省用当前选中楼栋
   * @param {string} input.floor_id 楼层编号
   * @param {string} input.level 空位档位
   * @param {string} [input.note] 可选备注
   * @returns {{ok: true, report_id: string, groups: Array<object>}
   *          | {ok: false, error: string, message?: string}}
   */
  function submitReport(input) {
    const payload = input && typeof input === 'object' ? input : {};
    const buildingId = isNonEmptyString(payload.building_id)
      ? payload.building_id.trim()
      : state.building_id;

    const result = reports.submitReport({
      openid: payload.openid,
      building_id: buildingId,
      floor_id: payload.floor_id,
      level: payload.level,
      note: payload.note,
      now: currentNow(),
    });

    if (!result.ok) {
      state.last_submit = { ok: false, error: result.error, message: result.message };
      return { ok: false, error: result.error, message: result.message };
    }

    state.last_submit = { ok: true, report_id: result.report_id };
    // 提交后重新拉取看板数据刷新
    const refreshed = refresh();
    return { ok: true, report_id: result.report_id, groups: refreshed.groups };
  }

  /** 只读状态快照。 */
  function getState() {
    return {
      buildings: state.buildings.map((item) => ({ building_id: item.building_id, name: item.name })),
      building_id: state.building_id,
      floors: state.floors.map((item) => ({ floor_id: item.floor_id, name: item.name })),
      groups: state.groups,
      stale_threshold_minutes: state.stale_threshold_minutes,
      cooldown_minutes: state.cooldown_minutes,
      error: state.error,
      last_submit: state.last_submit,
    };
  }

  /** 设置当前时间（测试或定时刷新用）。 */
  function setNow(value) {
    fixedNow = value === undefined ? null : value;
  }

  loadBuildings();
  refresh();

  return {
    loadBuildings,
    loadFloors,
    refresh,
    switchBuilding,
    getFloorViews,
    getFloorView,
    getLevelOptions,
    submitReport,
    getState,
    setNow,
  };
}

module.exports = {
  LABEL_AVAILABLE,
  LABEL_TIGHT,
  LABEL_FULL,
  LABEL_NO_DATA,
  MESSAGE_STALE,
  LEVEL_LABELS,
  LEVEL_OPTIONS,
  STATUS_COLORS,
  formatMinutesAgo,
  normalizeStatusLabel,
  toFloorView,
  createBoardPage,
};
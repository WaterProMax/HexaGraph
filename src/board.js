'use strict';

/**
 * 看板聚合（M4 / C4）
 *
 * 职责：
 *  - 按楼栋楼层聚合当日有效上报，取最近一条有效上报的档位作为 status_label；
 *  - 计算 last_report_at 与 minutes_ago；
 *  - 最近上报时间超过配置时效阈值时置 stale=true 并给出“信息可能过期”提示；
 *  - 无当日有效上报的楼层返回“暂无数据”；
 *  - 仅使用当日（report_date 与 now 同自然日）记录，跨日后旧记录不参与聚合；
 *  - 按 building_id 过滤：缺省返回全部楼栋并按楼栋分组，指定楼栋时只返回该楼栋楼层；
 *    楼层顺序与配置清单一致。
 *
 * 楼栋楼层清单与时效阈值全部来自 src/config.js，不硬编码。
 */

const config = require('./config.js');
const reports = require('./reports.js');

/** 档位 -> 状态文字标签 */
const LEVEL_LABELS = {
  available: '有空位',
  tight: '基本满',
  full: '已满',
};

const LABEL_NO_DATA = '暂无数据';
const MESSAGE_STALE = '信息可能过期';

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

/** 自然日（UTC 日期）字符串 YYYY-MM-DD，与 reports.js 保持一致。 */
function toReportDate(ms) {
  return new Date(ms).toISOString().slice(0, 10);
}

/** 一条记录的有效时间：修正过取 updated_at，否则取 created_at。 */
function effectiveTimeMs(record) {
  const updated = record.updated_at ? toMillis(record.updated_at) : null;
  if (updated !== null) {
    return updated;
  }
  return toMillis(record.created_at);
}

/**
 * 从全部记录中筛出当日有效记录，并按 building_id::floor_id 归组。
 * 有效记录：report_date 与 now 同自然日，且档位可识别。
 */
function groupTodayRecords(nowMs) {
  const today = toReportDate(nowMs);
  const groups = new Map();

  for (const record of reports.getStoreSnapshot()) {
    if (!record || record.report_date !== today) {
      continue;
    }
    if (!Object.prototype.hasOwnProperty.call(LEVEL_LABELS, record.level)) {
      continue;
    }
    const timeMs = effectiveTimeMs(record);
    if (timeMs === null) {
      continue;
    }
    const key = `${record.building_id}::${record.floor_id}`;
    const list = groups.get(key);
    if (list) {
      list.push({ record, timeMs });
    } else {
      groups.set(key, [{ record, timeMs }]);
    }
  }
  return groups;
}

/** 取最近一条（时间最大；时间相同取 report_id 较大者，保证确定性）。 */
function pickLatest(entries) {
  let latest = null;
  for (const entry of entries) {
    if (!latest) {
      latest = entry;
      continue;
    }
    if (entry.timeMs > latest.timeMs) {
      latest = entry;
    } else if (
      entry.timeMs === latest.timeMs &&
      String(entry.record.report_id) > String(latest.record.report_id)
    ) {
      latest = entry;
    }
  }
  return latest;
}

/** 生成单个楼栋的楼层行，顺序与配置清单一致。 */
function buildBuildingRows(building, groups, nowMs, threshold) {
  const floors = config.getFloors(building.building_id);
  if (!Array.isArray(floors)) {
    return [];
  }

  const rows = [];
  for (const floor of floors) {
    const key = `${building.building_id}::${floor.floor_id}`;
    const entries = groups.get(key);
    const latest = entries && entries.length > 0 ? pickLatest(entries) : null;

    if (!latest) {
      rows.push({
        building_id: building.building_id,
        building_name: building.name,
        floor_id: floor.floor_id,
        floor_name: floor.name,
        status_label: LABEL_NO_DATA,
        last_report_at: null,
        minutes_ago: null,
        stale: false,
        stale_message: null,
      });
      continue;
    }

    const minutesAgo = Math.max(0, Math.floor((nowMs - latest.timeMs) / 60000));
    const stale = minutesAgo > threshold;
    rows.push({
      building_id: building.building_id,
      building_name: building.name,
      floor_id: floor.floor_id,
      floor_name: floor.name,
      status_label: LEVEL_LABELS[latest.record.level],
      last_report_at: new Date(latest.timeMs).toISOString(),
      minutes_ago: minutesAgo,
      stale,
      stale_message: stale ? MESSAGE_STALE : null,
    });
  }
  return rows;
}

/**
 * 生成看板数据。
 *
 * @param {object} [input]
 * @param {string} [input.building_id] 按楼栋过滤，缺省返回全部楼栋
 * @param {string|number|Date} input.now 当前时间，用于过期判断与跨日重置
 * @returns {{ok: true, board: Array<object>, groups: Array<object>, stale_threshold_minutes: number}
 *          | {ok: false, error: string, message?: string}}
 *   board 为扁平楼层行，每项含 building_id、building_name、floor_id、floor_name、
 *   status_label、last_report_at、minutes_ago、stale、stale_message；
 *   groups 为按楼栋分组结果，每项含 building_id、building_name、floors（楼层行数组），
 *   楼栋顺序与楼层顺序均与配置清单一致。
 */
function getBoard(input) {
  const payload = input && typeof input === 'object' ? input : {};

  const nowMs = payload.now === undefined ? Date.now() : toMillis(payload.now);
  if (nowMs === null) {
    return { ok: false, error: 'invalid_input', message: '当前时间不合法' };
  }

  const buildingId = isNonEmptyString(payload.building_id) ? payload.building_id.trim() : null;
  if (buildingId !== null && !config.hasBuilding(buildingId)) {
    return { ok: false, error: 'building_not_found', message: '楼栋不在清单内' };
  }

  const threshold = config.getStaleThresholdMinutes();
  const groups = groupTodayRecords(nowMs);

  const buildings = buildingId === null
    ? config.getBuildings()
    : config.getBuildings().filter((item) => item.building_id === buildingId);

  const board = [];
  const grouped = [];
  for (const building of buildings) {
    const rows = buildBuildingRows(building, groups, nowMs, threshold);
    grouped.push({
      building_id: building.building_id,
      building_name: building.name,
      floors: rows,
    });
    for (const row of rows) {
      board.push(row);
    }
  }

  return { ok: true, board, groups: grouped, stale_threshold_minutes: threshold };
}

module.exports = {
  LEVEL_LABELS,
  LABEL_NO_DATA,
  MESSAGE_STALE,
  getBoard,
};
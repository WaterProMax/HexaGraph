'use strict';

/**
 * 基础数据与配置模块（M4 / D5）
 *
 * 楼栋楼层清单、时效阈值、冷却时间均为可配置项，页面与服务端只通过本模块的
 * 只读查询函数取值，不在页面里硬编码。
 */

const DEFAULT_CONFIG = {
  stale_threshold_minutes: 60,
  cooldown_minutes: 30,
  buildings: [
    {
      building_id: 'lib',
      name: '图书馆',
      floors: [
        { floor_id: 'lib-1', name: '1 层' },
        { floor_id: 'lib-2', name: '2 层' },
        { floor_id: 'lib-3', name: '3 层' },
      ],
    },
    {
      building_id: 'teach-a',
      name: '教学楼 A',
      floors: [
        { floor_id: 'teach-a-1', name: '1 层' },
        { floor_id: 'teach-a-2', name: '2 层' },
        { floor_id: 'teach-a-3', name: '3 层' },
        { floor_id: 'teach-a-4', name: '4 层' },
      ],
    },
    {
      building_id: 'teach-b',
      name: '教学楼 B',
      floors: [
        { floor_id: 'teach-b-1', name: '1 层' },
        { floor_id: 'teach-b-2', name: '2 层' },
      ],
    },
  ],
};

/** 深拷贝，避免调用方修改内部配置。 */
function clone(value) {
  return JSON.parse(JSON.stringify(value));
}

function isPositiveInteger(value) {
  return Number.isInteger(value) && value > 0;
}

/**
 * 校验并归一化配置对象；非法时抛出 config_unavailable。
 */
function normalizeConfig(raw) {
  if (!raw || typeof raw !== 'object') {
    throw new Error('config_unavailable');
  }
  if (!Array.isArray(raw.buildings) || raw.buildings.length === 0) {
    throw new Error('config_unavailable');
  }
  if (!isPositiveInteger(raw.stale_threshold_minutes)) {
    throw new Error('config_unavailable');
  }
  if (!isPositiveInteger(raw.cooldown_minutes)) {
    throw new Error('config_unavailable');
  }
  const buildings = raw.buildings.map((building) => {
    if (!building || typeof building.building_id !== 'string' || !building.building_id) {
      throw new Error('config_unavailable');
    }
    if (!Array.isArray(building.floors)) {
      throw new Error('config_unavailable');
    }
    const floors = building.floors.map((floor) => {
      if (!floor || typeof floor.floor_id !== 'string' || !floor.floor_id) {
        throw new Error('config_unavailable');
      }
      return {
        floor_id: floor.floor_id,
        name: typeof floor.name === 'string' ? floor.name : floor.floor_id,
        building_id: building.building_id,
      };
    });
    return {
      building_id: building.building_id,
      name: typeof building.name === 'string' ? building.name : building.building_id,
      floors,
    };
  });
  return {
    stale_threshold_minutes: raw.stale_threshold_minutes,
    cooldown_minutes: raw.cooldown_minutes,
    buildings,
  };
}

let currentConfig = normalizeConfig(DEFAULT_CONFIG);

/**
 * 覆盖配置（供部署/测试注入），返回归一化后的配置副本。
 */
function configure(overrides) {
  const merged = Object.assign({}, DEFAULT_CONFIG, overrides || {});
  currentConfig = normalizeConfig(merged);
  return clone(currentConfig);
}

/** 恢复默认配置。 */
function resetConfig() {
  currentConfig = normalizeConfig(DEFAULT_CONFIG);
  return clone(currentConfig);
}

/** 楼栋清单：每项含 building_id 与 name。 */
function getBuildings() {
  return currentConfig.buildings.map((building) => ({
    building_id: building.building_id,
    name: building.name,
  }));
}

/**
 * 楼层清单：每项含 floor_id、name 与所属 building_id。
 * 传入 buildingId 时只返回该楼栋楼层；楼栋不存在时返回 building_not_found 错误。
 */
function getFloors(buildingId) {
  if (buildingId === undefined || buildingId === null) {
    return currentConfig.buildings.reduce(
      (acc, building) => acc.concat(clone(building.floors)),
      []
    );
  }
  const building = currentConfig.buildings.find((item) => item.building_id === buildingId);
  if (!building) {
    return { error: 'building_not_found' };
  }
  return clone(building.floors);
}

/** 时效阈值（分钟），超过即标记“信息可能过期”。 */
function getStaleThresholdMinutes() {
  return currentConfig.stale_threshold_minutes;
}

/** 同楼层重复上报冷却时间（分钟）。 */
function getCooldownMinutes() {
  return currentConfig.cooldown_minutes;
}

/** 判断楼栋是否在清单内。 */
function hasBuilding(buildingId) {
  return currentConfig.buildings.some((item) => item.building_id === buildingId);
}

/** 判断楼层是否属于指定楼栋（楼栋缺省时在全部楼栋中查找）。 */
function hasFloor(buildingId, floorId) {
  if (buildingId === undefined || buildingId === null) {
    return currentConfig.buildings.some((building) =>
      building.floors.some((floor) => floor.floor_id === floorId)
    );
  }
  const building = currentConfig.buildings.find((item) => item.building_id === buildingId);
  if (!building) {
    return false;
  }
  return building.floors.some((floor) => floor.floor_id === floorId);
}

module.exports = {
  DEFAULT_CONFIG,
  configure,
  resetConfig,
  getBuildings,
  getFloors,
  getStaleThresholdMinutes,
  getCooldownMinutes,
  hasBuilding,
  hasFloor,
};
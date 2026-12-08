'use strict';

/**
 * 楼栋楼层合法性校验（F-05 / C1）
 *
 * 上报与看板只能从清单中选取楼栋楼层；不在清单内的请求一律拒绝。
 * 清单来源为 src/config.js，本模块不硬编码任何楼栋或楼层。
 */

const config = require('./config.js');

const ERROR_BUILDING_NOT_FOUND = 'building_not_found';
const ERROR_INVALID_FLOOR = 'invalid_floor';
const ERROR_INVALID_INPUT = 'invalid_input';

function isNonEmptyString(value) {
  return typeof value === 'string' && value.trim().length > 0;
}

/**
 * 校验楼栋楼层组合是否合法。
 *
 * @param {string} buildingId 楼栋编号
 * @param {string} floorId 楼层编号
 * @returns {{valid: boolean, error: string|null}}
 *   - 合法：{ valid: true, error: null }
 *   - 楼栋不存在：{ valid: false, error: 'building_not_found' }
 *   - 楼层不属于该楼栋：{ valid: false, error: 'invalid_floor' }
 *   - 空值/非字符串入参：{ valid: false, error: 'invalid_input' }
 */
function validateBuildingFloor(buildingId, floorId) {
  if (!isNonEmptyString(buildingId) || !isNonEmptyString(floorId)) {
    return { valid: false, error: ERROR_INVALID_INPUT };
  }

  if (!config.hasBuilding(buildingId)) {
    return { valid: false, error: ERROR_BUILDING_NOT_FOUND };
  }

  if (!config.hasFloor(buildingId, floorId)) {
    return { valid: false, error: ERROR_INVALID_FLOOR };
  }

  return { valid: true, error: null };
}

module.exports = {
  validateBuildingFloor,
  ERROR_BUILDING_NOT_FOUND,
  ERROR_INVALID_FLOOR,
  ERROR_INVALID_INPUT,
};
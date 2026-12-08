'use strict';

/**
 * 配置模块集成测试（W1-03 / C1 / N-05）
 *
 * 从模块对外视角验证：
 * 1. 按每个楼栋逐一取楼层清单，与校验函数结果一致；
 * 2. 时效阈值与冷却时间均为正整数，且可被其他模块读取；
 * 3. 配置读取接口可被外部模块直接调用（不依赖页面硬编码）。
 */

const test = require('node:test');
const assert = require('node:assert');

const config = require('../src/config.js');
const validate = require('../src/validate.js');

test.beforeEach(() => {
  config.resetConfig();
});

test.after(() => {
  config.resetConfig();
});

test('每个楼栋的楼层清单与校验函数结果一致', () => {
  const buildings = config.getBuildings();
  assert.ok(Array.isArray(buildings) && buildings.length > 0, '楼栋清单不应为空');

  for (const building of buildings) {
    const floors = config.getFloors(building.building_id);
    assert.ok(Array.isArray(floors), `楼栋 ${building.building_id} 应返回楼层数组`);
    assert.ok(floors.length > 0, `楼栋 ${building.building_id} 楼层清单不应为空`);

    for (const floor of floors) {
      const result = validate.validateBuildingFloor(building.building_id, floor.floor_id);
      assert.deepStrictEqual(
        result,
        { valid: true, error: null },
        `清单内组合 ${building.building_id}/${floor.floor_id} 应校验通过`
      );
    }
  }
});

test('清单外的楼层组合被校验函数拒绝', () => {
  const buildings = config.getBuildings();
  for (const building of buildings) {
    const floors = config.getFloors(building.building_id);
    const known = new Set(floors.map((floor) => floor.floor_id));
    const unknownFloor = `${building.building_id}-not-exist`;
    assert.ok(!known.has(unknownFloor), '构造的未知楼层不应出现在清单中');
    const result = validate.validateBuildingFloor(building.building_id, unknownFloor);
    assert.strictEqual(result.valid, false);
    assert.strictEqual(result.error, validate.ERROR_INVALID_FLOOR);
  }
});

test('楼层不属于所给楼栋时校验失败', () => {
  const buildings = config.getBuildings();
  assert.ok(buildings.length >= 2, '需要至少两个楼栋才能交叉验证');

  const first = buildings[0];
  const second = buildings[1];
  const secondFloors = config.getFloors(second.building_id);
  assert.ok(secondFloors.length > 0);

  const result = validate.validateBuildingFloor(first.building_id, secondFloors[0].floor_id);
  assert.strictEqual(result.valid, false);
  assert.strictEqual(result.error, validate.ERROR_INVALID_FLOOR);
});

test('未知楼栋在取楼层与校验时都返回 building_not_found', () => {
  const unknownBuilding = 'no-such-building';
  assert.strictEqual(config.hasBuilding(unknownBuilding), false);

  const floors = config.getFloors(unknownBuilding);
  assert.deepStrictEqual(floors, { error: 'building_not_found' });

  const result = validate.validateBuildingFloor(unknownBuilding, 'any-floor');
  assert.strictEqual(result.valid, false);
  assert.strictEqual(result.error, validate.ERROR_BUILDING_NOT_FOUND);
});

test('时效阈值与冷却时间均为正整数且可被外部模块读取', () => {
  const stale = config.getStaleThresholdMinutes();
  const cooldown = config.getCooldownMinutes();

  assert.strictEqual(typeof stale, 'number');
  assert.ok(Number.isInteger(stale), '时效阈值应为整数');
  assert.ok(stale > 0, '时效阈值应为正整数');

  assert.strictEqual(typeof cooldown, 'number');
  assert.ok(Number.isInteger(cooldown), '冷却时间应为整数');
  assert.ok(cooldown > 0, '冷却时间应为正整数');
});

test('配置读取接口可被外部模块直接调用且返回副本', () => {
  const buildings = config.getBuildings();
  const floors = config.getFloors(buildings[0].building_id);

  // 修改返回值不应影响后续读取（只读接口语义）
  buildings[0].name = '__mutated__';
  floors[0].name = '__mutated__';

  const buildingsAgain = config.getBuildings();
  const floorsAgain = config.getFloors(buildingsAgain[0].building_id);
  assert.notStrictEqual(buildingsAgain[0].name, '__mutated__');
  assert.notStrictEqual(floorsAgain[0].name, '__mutated__');
});

test('配置变更后清单与校验结果同步变化（不硬编码）', () => {
  const custom = config.configure({
    stale_threshold_minutes: 15,
    cooldown_minutes: 5,
    buildings: [
      {
        building_id: 'lab',
        name: '实验楼',
        floors: [
          { floor_id: 'lab-1', name: '1 层' },
          { floor_id: 'lab-2', name: '2 层' },
        ],
      },
    ],
  });

  assert.strictEqual(custom.stale_threshold_minutes, 15);
  assert.strictEqual(custom.cooldown_minutes, 5);

  assert.strictEqual(config.getStaleThresholdMinutes(), 15);
  assert.strictEqual(config.getCooldownMinutes(), 5);

  const buildings = config.getBuildings();
  assert.deepStrictEqual(
    buildings.map((item) => item.building_id),
    ['lab']
  );

  const floors = config.getFloors('lab');
  assert.deepStrictEqual(
    floors.map((floor) => floor.floor_id),
    ['lab-1', 'lab-2']
  );

  for (const floor of floors) {
    assert.deepStrictEqual(validate.validateBuildingFloor('lab', floor.floor_id), {
      valid: true,
      error: null,
    });
  }

  // 旧楼栋已不在配置中
  assert.strictEqual(validate.validateBuildingFloor('lib', 'lib-1').error, 'building_not_found');
});
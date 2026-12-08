'use strict';

const test = require('node:test');
const assert = require('node:assert');

const config = require('../src/config.js');
const { validateBuildingFloor } = require('../src/validate.js');

test('清单内的楼栋楼层组合校验为合法', () => {
  config.resetConfig();
  for (const building of config.getBuildings()) {
    const floors = config.getFloors(building.building_id);
    assert.ok(floors.length > 0);
    for (const floor of floors) {
      const result = validateBuildingFloor(building.building_id, floor.floor_id);
      assert.deepStrictEqual(result, { valid: true, error: null });
    }
  }
});

test('未知楼栋返回 building_not_found', () => {
  config.resetConfig();
  const result = validateBuildingFloor('no-such-building', 'lib-1');
  assert.strictEqual(result.valid, false);
  assert.strictEqual(result.error, 'building_not_found');
});

test('楼栋存在但楼层不属于该楼栋返回 invalid_floor', () => {
  config.resetConfig();
  const buildings = config.getBuildings();
  const first = buildings[0];
  const second = buildings[1];
  const otherFloorId = config.getFloors(second.building_id)[0].floor_id;

  const result = validateBuildingFloor(first.building_id, otherFloorId);
  assert.strictEqual(result.valid, false);
  assert.strictEqual(result.error, 'invalid_floor');
});

test('楼栋存在但楼层编号不存在返回 invalid_floor', () => {
  config.resetConfig();
  const buildingId = config.getBuildings()[0].building_id;
  const result = validateBuildingFloor(buildingId, 'no-such-floor');
  assert.strictEqual(result.valid, false);
  assert.strictEqual(result.error, 'invalid_floor');
});

test('空值入参被拒绝', () => {
  config.resetConfig();
  const buildingId = config.getBuildings()[0].building_id;
  const floorId = config.getFloors(buildingId)[0].floor_id;

  const cases = [
    [undefined, floorId],
    [null, floorId],
    ['', floorId],
    ['   ', floorId],
    [buildingId, undefined],
    [buildingId, null],
    [buildingId, ''],
    [buildingId, '   '],
    [undefined, undefined],
    [null, null],
  ];

  for (const [b, f] of cases) {
    const result = validateBuildingFloor(b, f);
    assert.strictEqual(result.valid, false, `入参 ${String(b)} / ${String(f)} 应被拒绝`);
    assert.strictEqual(typeof result.error, 'string');
    assert.ok(result.error.length > 0);
  }
});

test('非字符串入参被拒绝', () => {
  config.resetConfig();
  const buildingId = config.getBuildings()[0].building_id;
  const floorId = config.getFloors(buildingId)[0].floor_id;

  assert.strictEqual(validateBuildingFloor(123, floorId).valid, false);
  assert.strictEqual(validateBuildingFloor(buildingId, 456).valid, false);
  assert.strictEqual(validateBuildingFloor({}, []).valid, false);
});

test('校验结果随配置变化，不硬编码清单', () => {
  config.configure({
    buildings: [
      {
        building_id: 'lab',
        name: '实验楼',
        floors: [{ floor_id: 'lab-1', name: '1 层' }],
      },
    ],
  });

  assert.deepStrictEqual(validateBuildingFloor('lab', 'lab-1'), { valid: true, error: null });
  assert.strictEqual(validateBuildingFloor('lib', 'lib-1').error, 'building_not_found');
  assert.strictEqual(validateBuildingFloor('lab', 'lib-1').error, 'invalid_floor');

  config.resetConfig();
  assert.deepStrictEqual(validateBuildingFloor('lib', 'lib-1'), { valid: true, error: null });
  assert.strictEqual(validateBuildingFloor('lab', 'lab-1').error, 'building_not_found');
});
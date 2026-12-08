'use strict';

const test = require('node:test');
const assert = require('node:assert');

const config = require('../src/config.js');

test('楼栋清单结构完整：每项含 building_id 与 name', () => {
  const buildings = config.getBuildings();
  assert.ok(Array.isArray(buildings));
  assert.ok(buildings.length > 0);
  for (const building of buildings) {
    assert.strictEqual(typeof building.building_id, 'string');
    assert.ok(building.building_id.length > 0);
    assert.strictEqual(typeof building.name, 'string');
    assert.ok(building.name.length > 0);
  }
  const ids = buildings.map((b) => b.building_id);
  assert.strictEqual(new Set(ids).size, ids.length, '楼栋标识不应重复');
});

test('楼层清单结构完整：每项含 floor_id、name 与所属 building_id', () => {
  const floors = config.getFloors();
  assert.ok(Array.isArray(floors));
  assert.ok(floors.length > 0);
  for (const floor of floors) {
    assert.strictEqual(typeof floor.floor_id, 'string');
    assert.ok(floor.floor_id.length > 0);
    assert.strictEqual(typeof floor.name, 'string');
    assert.ok(floor.name.length > 0);
    assert.strictEqual(typeof floor.building_id, 'string');
    assert.ok(config.hasBuilding(floor.building_id));
  }
  const ids = floors.map((f) => f.floor_id);
  assert.strictEqual(new Set(ids).size, ids.length, '楼层标识不应重复');
});

test('按 building_id 过滤楼层，只返回该楼栋楼层', () => {
  const buildings = config.getBuildings();
  for (const building of buildings) {
    const floors = config.getFloors(building.building_id);
    assert.ok(Array.isArray(floors));
    assert.ok(floors.length > 0);
    for (const floor of floors) {
      assert.strictEqual(floor.building_id, building.building_id);
    }
  }
  const first = buildings[0];
  const second = buildings[1];
  const firstFloors = config.getFloors(first.building_id).map((f) => f.floor_id);
  const secondFloors = config.getFloors(second.building_id).map((f) => f.floor_id);
  for (const id of firstFloors) {
    assert.ok(!secondFloors.includes(id), '不同楼栋的楼层不应混入');
  }
});

test('默认时效阈值为 60 分钟、冷却时间为 30 分钟', () => {
  config.resetConfig();
  assert.strictEqual(config.getStaleThresholdMinutes(), 60);
  assert.strictEqual(config.getCooldownMinutes(), 30);
});

test('阈值与冷却时间来自配置而非硬编码', () => {
  config.configure({ stale_threshold_minutes: 45, cooldown_minutes: 10 });
  assert.strictEqual(config.getStaleThresholdMinutes(), 45);
  assert.strictEqual(config.getCooldownMinutes(), 10);
  config.resetConfig();
  assert.strictEqual(config.getStaleThresholdMinutes(), 60);
  assert.strictEqual(config.getCooldownMinutes(), 30);
});

test('未知楼栋返回 building_not_found 错误', () => {
  const result = config.getFloors('no-such-building');
  assert.deepStrictEqual(result, { error: 'building_not_found' });
});

test('返回值为副本，调用方修改不影响内部配置', () => {
  const buildings = config.getBuildings();
  buildings[0].name = '被篡改';
  assert.notStrictEqual(config.getBuildings()[0].name, '被篡改');

  const buildingId = config.getBuildings()[0].building_id;
  const floors = config.getFloors(buildingId);
  floors.push({ floor_id: 'fake', name: '假楼层', building_id: buildingId });
  assert.ok(!config.getFloors(buildingId).some((f) => f.floor_id === 'fake'));
});

test('hasFloor 校验楼层归属', () => {
  const buildings = config.getBuildings();
  const first = buildings[0];
  const second = buildings[1];
  const floorId = config.getFloors(first.building_id)[0].floor_id;
  assert.strictEqual(config.hasFloor(first.building_id, floorId), true);
  assert.strictEqual(config.hasFloor(second.building_id, floorId), false);
  assert.strictEqual(config.hasFloor(first.building_id, 'no-such-floor'), false);
});
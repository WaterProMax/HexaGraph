'use strict';

/**
 * 看板聚合测试（C4 / F-01 / F-03 / F-06 / F-08 / F-09）
 *
 * 覆盖：多条有效上报取最近一条档位与时间、超阈值标记 stale、
 * 无数据楼层为“暂无数据”、跨日后为“暂无数据”、按楼栋过滤与分组、
 * 楼层顺序与配置清单一致、未知楼栋 building_not_found、
 * 清单与阈值来自 config（不硬编码）。
 *
 * 说明：M3 的冷却按 openid + floor_id 生效，同一账号同一楼层在冷却期内
 * 无法重复上报，因此“多条上报”场景使用不同账号或不同楼层构造。
 */

const test = require('node:test');
const assert = require('node:assert');

const config = require('../src/config.js');
const identity = require('../src/identity.js');
const reports = require('../src/reports.js');
const board = require('../src/board.js');

const NOW = '2026-03-10T10:00:00.000Z';

function firstBuilding() {
  return config.getBuildings()[0];
}

function floorsOf(buildingId) {
  return config.getFloors(buildingId);
}

function findRow(result, buildingId, floorId) {
  return result.board.find(
    (row) => row.building_id === buildingId && row.floor_id === floorId
  );
}

function reset() {
  reports.resetStore();
  identity.resetStore();
  config.resetConfig();
}

test('多条有效上报取最近一条的档位与时间', () => {
  reset();
  const building = firstBuilding();
  const floor = floorsOf(building.building_id)[0];

  const first = reports.submitReport({
    openid: 'user-a',
    building_id: building.building_id,
    floor_id: floor.floor_id,
    level: 'available',
    now: '2026-03-10T09:00:00.000Z',
  });
  assert.strictEqual(first.ok, true);

  const second = reports.submitReport({
    openid: 'user-b',
    building_id: building.building_id,
    floor_id: floor.floor_id,
    level: 'full',
    now: '2026-03-10T09:40:00.000Z',
  });
  assert.strictEqual(second.ok, true);

  const result = board.getBoard({ now: NOW });
  assert.strictEqual(result.ok, true);

  const row = findRow(result, building.building_id, floor.floor_id);
  assert.ok(row, '楼层应出现在看板中');
  assert.strictEqual(row.status_label, '已满');
  assert.strictEqual(row.last_report_at, '2026-03-10T09:40:00.000Z');
  assert.strictEqual(row.minutes_ago, 20);
  assert.strictEqual(row.stale, false);
  assert.strictEqual(row.stale_message, null);
});

test('档位映射：available -> 有空位，tight -> 基本满', () => {
  reset();
  const building = firstBuilding();
  const floors = floorsOf(building.building_id);

  reports.submitReport({
    openid: 'user-a',
    building_id: building.building_id,
    floor_id: floors[0].floor_id,
    level: 'available',
    now: '2026-03-10T09:50:00.000Z',
  });
  reports.submitReport({
    openid: 'user-a',
    building_id: building.building_id,
    floor_id: floors[1].floor_id,
    level: 'tight',
    now: '2026-03-10T09:55:00.000Z',
  });

  const result = board.getBoard({ now: NOW });
  assert.strictEqual(findRow(result, building.building_id, floors[0].floor_id).status_label, '有空位');
  assert.strictEqual(findRow(result, building.building_id, floors[1].floor_id).status_label, '基本满');
});

test('超过时效阈值标记 stale 并提示信息可能过期', () => {
  reset();
  const building = firstBuilding();
  const floor = floorsOf(building.building_id)[0];
  const threshold = config.getStaleThresholdMinutes();

  reports.submitReport({
    openid: 'user-a',
    building_id: building.building_id,
    floor_id: floor.floor_id,
    level: 'available',
    now: '2026-03-10T08:00:00.000Z',
  });

  const result = board.getBoard({ now: NOW });
  const row = findRow(result, building.building_id, floor.floor_id);
  assert.strictEqual(row.minutes_ago, 120);
  assert.ok(row.minutes_ago > threshold);
  assert.strictEqual(row.stale, true);
  assert.strictEqual(row.stale_message, '信息可能过期');
  assert.strictEqual(row.status_label, '有空位');
});

test('阈值边界：恰好等于阈值不算过期，超过一分钟算过期', () => {
  reset();
  const building = firstBuilding();
  const floor = floorsOf(building.building_id)[0];
  const threshold = config.getStaleThresholdMinutes();

  reports.submitReport({
    openid: 'user-a',
    building_id: building.building_id,
    floor_id: floor.floor_id,
    level: 'tight',
    now: '2026-03-10T09:00:00.000Z',
  });

  const atThreshold = board.getBoard({ now: '2026-03-10T10:00:00.000Z' });
  const rowAt = findRow(atThreshold, building.building_id, floor.floor_id);
  assert.strictEqual(rowAt.minutes_ago, threshold);
  assert.strictEqual(rowAt.stale, false);

  const overThreshold = board.getBoard({ now: '2026-03-10T10:01:00.000Z' });
  const rowOver = findRow(overThreshold, building.building_id, floor.floor_id);
  assert.strictEqual(rowOver.minutes_ago, threshold + 1);
  assert.strictEqual(rowOver.stale, true);
});

test('无当日有效上报的楼层返回暂无数据', () => {
  reset();
  const building = firstBuilding();
  const floors = floorsOf(building.building_id);

  reports.submitReport({
    openid: 'user-a',
    building_id: building.building_id,
    floor_id: floors[0].floor_id,
    level: 'available',
    now: '2026-03-10T09:30:00.000Z',
  });

  const result = board.getBoard({ now: NOW });
  const emptyRow = findRow(result, building.building_id, floors[1].floor_id);
  assert.strictEqual(emptyRow.status_label, '暂无数据');
  assert.strictEqual(emptyRow.last_report_at, null);
  assert.strictEqual(emptyRow.minutes_ago, null);
  assert.strictEqual(emptyRow.stale, false);
});

test('跨日后旧记录不参与聚合，楼层回到暂无数据', () => {
  reset();
  const building = firstBuilding();
  const floor = floorsOf(building.building_id)[0];

  reports.submitReport({
    openid: 'user-a',
    building_id: building.building_id,
    floor_id: floor.floor_id,
    level: 'full',
    now: '2026-03-10T23:30:00.000Z',
  });

  const sameDay = board.getBoard({ now: '2026-03-10T23:50:00.000Z' });
  assert.strictEqual(findRow(sameDay, building.building_id, floor.floor_id).status_label, '已满');

  const nextDay = board.getBoard({ now: '2026-03-11T00:10:00.000Z' });
  const row = findRow(nextDay, building.building_id, floor.floor_id);
  assert.strictEqual(row.status_label, '暂无数据');
  assert.strictEqual(row.last_report_at, null);
  assert.strictEqual(row.stale, false);
});

test('修正后的上报以修正时间为准参与聚合', () => {
  reset();
  const building = firstBuilding();
  const floor = floorsOf(building.building_id)[0];

  const submitted = reports.submitReport({
    openid: 'user-a',
    building_id: building.building_id,
    floor_id: floor.floor_id,
    level: 'available',
    now: '2026-03-10T09:00:00.000Z',
  });
  assert.strictEqual(submitted.ok, true);

  const corrected = reports.correctReport({
    openid: 'user-a',
    report_id: submitted.report_id,
    level: 'full',
    now: '2026-03-10T09:45:00.000Z',
  });
  assert.strictEqual(corrected.ok, true);

  const result = board.getBoard({ now: NOW });
  const row = findRow(result, building.building_id, floor.floor_id);
  assert.strictEqual(row.status_label, '已满');
  assert.strictEqual(row.last_report_at, '2026-03-10T09:45:00.000Z');
  assert.strictEqual(row.minutes_ago, 15);
});

test('按楼栋过滤，缺省返回全部楼栋楼层', () => {
  reset();
  const buildings = config.getBuildings();
  assert.ok(buildings.length >= 2, '配置中应至少有两个楼栋');

  const all = board.getBoard({ now: NOW });
  const expectedTotal = buildings.reduce(
    (sum, building) => sum + floorsOf(building.building_id).length,
    0
  );
  assert.strictEqual(all.board.length, expectedTotal);

  const filtered = board.getBoard({ now: NOW, building_id: buildings[1].building_id });
  assert.strictEqual(filtered.board.length, floorsOf(buildings[1].building_id).length);
  assert.ok(filtered.board.every((row) => row.building_id === buildings[1].building_id));
});

test('缺省返回按楼栋分组的全部楼层，楼栋与楼层顺序与配置一致', () => {
  reset();
  const buildings = config.getBuildings();

  const result = board.getBoard({ now: NOW });
  assert.strictEqual(result.ok, true);
  assert.ok(Array.isArray(result.groups), '应返回按楼栋分组的 groups');
  assert.strictEqual(result.groups.length, buildings.length);

  result.groups.forEach((group, index) => {
    const expected = buildings[index];
    assert.strictEqual(group.building_id, expected.building_id);
    assert.strictEqual(group.building_name, expected.name);

    const expectedFloors = floorsOf(expected.building_id);
    assert.strictEqual(group.floors.length, expectedFloors.length);
    assert.deepStrictEqual(
      group.floors.map((row) => row.floor_id),
      expectedFloors.map((floor) => floor.floor_id),
      `楼栋 ${expected.building_id} 的楼层顺序应与配置一致`
    );
    assert.ok(group.floors.every((row) => row.building_id === expected.building_id));
  });

  // 扁平 board 与分组结果一致：按楼栋顺序拼接
  const flattened = result.groups.reduce((acc, group) => acc.concat(group.floors), []);
  assert.deepStrictEqual(
    result.board.map((row) => `${row.building_id}::${row.floor_id}`),
    flattened.map((row) => `${row.building_id}::${row.floor_id}`)
  );
});

test('指定楼栋只返回该楼栋楼层且顺序与配置一致', () => {
  reset();
  const buildings = config.getBuildings();
  const target = buildings[buildings.length - 1];
  const expectedFloors = floorsOf(target.building_id);

  // 在多个楼栋都写入上报，确认过滤后不串楼栋
  for (const building of buildings) {
    const floors = floorsOf(building.building_id);
    reports.submitReport({
      openid: `user-${building.building_id}`,
      building_id: building.building_id,
      floor_id: floors[0].floor_id,
      level: 'available',
      now: '2026-03-10T09:50:00.000Z',
    });
  }

  const result = board.getBoard({ now: NOW, building_id: target.building_id });
  assert.strictEqual(result.ok, true);
  assert.strictEqual(result.groups.length, 1);
  assert.strictEqual(result.groups[0].building_id, target.building_id);
  assert.deepStrictEqual(
    result.board.map((row) => row.floor_id),
    expectedFloors.map((floor) => floor.floor_id)
  );
  assert.ok(result.board.every((row) => row.building_id === target.building_id));
  assert.strictEqual(result.board[0].status_label, '有空位');
  assert.strictEqual(result.board[1].status_label, '暂无数据');
});

test('清单与阈值来自 config，配置变更后看板同步变化', () => {
  reset();
  try {
    config.configure({
      stale_threshold_minutes: 5,
      cooldown_minutes: 30,
      buildings: [
        {
          building_id: 'lab',
          name: '实验楼',
          floors: [{ floor_id: 'lab-1', name: '1 层' }],
        },
      ],
    });

    reports.submitReport({
      openid: 'user-a',
      building_id: 'lab',
      floor_id: 'lab-1',
      level: 'available',
      now: '2026-03-10T09:50:00.000Z',
    });

    const result = board.getBoard({ now: NOW });
    assert.strictEqual(result.stale_threshold_minutes, 5);
    assert.strictEqual(result.board.length, 1);
    const row = result.board[0];
    assert.strictEqual(row.building_id, 'lab');
    assert.strictEqual(row.floor_id, 'lab-1');
    assert.strictEqual(row.status_label, '有空位');
    assert.strictEqual(row.minutes_ago, 10);
    assert.strictEqual(row.stale, true);
  } finally {
    config.resetConfig();
  }
});

test('未知楼栋返回 building_not_found，非法时间返回 invalid_input', () => {
  reset();
  const unknown = board.getBoard({ now: NOW, building_id: 'no-such-building' });
  assert.strictEqual(unknown.ok, false);
  assert.strictEqual(unknown.error, 'building_not_found');
  assert.strictEqual(unknown.board, undefined);

  const badTime = board.getBoard({ now: 'not-a-time' });
  assert.strictEqual(badTime.ok, false);
  assert.strictEqual(badTime.error, 'invalid_input');
});
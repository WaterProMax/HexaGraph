'use strict';

const { describe, it, beforeEach } = require('node:test');
const assert = require('node:assert/strict');

const config = require('../src/config.js');
const identity = require('../src/identity.js');
const reports = require('../src/reports.js');
const board = require('../src/board.js');

/**
 * W4-03 集成测试：串联 M1 配置（src/config.js）、M2 冷却（src/identity.js）、
 * M3 上报/修正（src/reports.js）与 M4 看板聚合（src/board.js）。
 *
 * 覆盖场景（F-01/F-03/F-08/F-09/C4）：
 *  1. 同一楼层多条上报时，看板取最近一条有效上报的档位与时间；
 *  2. 超过时效阈值的记录标记 stale=true 并提示"信息可能过期"；
 *  3. 修正后的上报以修正时间为准参与聚合，看板状态同步更新；
 *  4. 跨日后旧记录不参与聚合，楼层恢复"暂无数据"。
 */

const OPENID_A = 'openid_user_a';
const OPENID_B = 'openid_user_b';
const BASE = '2026-12-08T10:00:00.000Z';

/** 基于基准时间偏移指定分钟数，返回 ISO 字符串。 */
function isoAt(baseIso, offsetMinutes) {
  return new Date(Date.parse(baseIso) + offsetMinutes * 60 * 1000).toISOString();
}

/** 取配置中第一个合法楼栋及其前两个楼层，避免硬编码清单内容。 */
function firstBuildingWithFloors(minFloors = 2) {
  const buildings = config.getBuildings();
  assert.ok(Array.isArray(buildings) && buildings.length > 0, '配置应至少包含一个楼栋');
  const building = buildings[0];
  const floors = config.getFloors(building.building_id);
  assert.ok(Array.isArray(floors) && floors.length >= minFloors, `楼栋应至少包含 ${minFloors} 个楼层`);
  return { building, floors };
}

describe('看板聚合模块集成测试', () => {
  beforeEach(() => {
    reports.resetStore();
    identity.resetStore();
    config.resetConfig();
  });

  it('同一楼层多条上报时，看板取最近一条有效上报的档位与时间（F-01）', () => {
    const { building, floors } = firstBuildingWithFloors(1);
    const floorId = floors[0].floor_id;
    const threshold = config.getStaleThresholdMinutes();
    assert.ok(Number.isInteger(threshold) && threshold > 0, '时效阈值应为正整数');

    // 账号 A 在 T+0 上报 available
    const r1 = reports.submitReport({
      openid: OPENID_A,
      building_id: building.building_id,
      floor_id: floorId,
      level: 'available',
      now: BASE,
    });
    assert.equal(r1.ok, true, '首次上报应成功');

    // 账号 B 在 T+5 上报 tight（同楼层不同账号不受冷却限制）
    const t5 = isoAt(BASE, 5);
    const r2 = reports.submitReport({
      openid: OPENID_B,
      building_id: building.building_id,
      floor_id: floorId,
      level: 'tight',
      now: t5,
    });
    assert.equal(r2.ok, true, '换账号同楼层上报应成功');

    // 看板查询时间为 T+10，应取最近一条（r2，tight）
    const queryTime = isoAt(BASE, 10);
    const result = board.getBoard({ now: queryTime });
    assert.equal(result.ok, true);

    const row = result.board.find(
      (item) => item.building_id === building.building_id && item.floor_id === floorId
    );
    assert.ok(row, '应找到该楼层的行');
    assert.equal(row.status_label, '基本满', '应取最近一条上报的档位标签');
    assert.equal(row.last_report_at, new Date(t5).toISOString(), 'last_report_at 应为最近上报时间');
    assert.equal(row.minutes_ago, 5, 'minutes_ago 应为 10-5=5');
    assert.equal(row.stale, false, '5 分钟未超过阈值不应标记过期');
    assert.equal(row.stale_message, null);
  });

  it('超过时效阈值的记录标记 stale 并提示信息可能过期（F-03）', () => {
    const { building, floors } = firstBuildingWithFloors(1);
    const floorId = floors[0].floor_id;
    const threshold = config.getStaleThresholdMinutes();

    // 在 T+0 上报
    const r = reports.submitReport({
      openid: OPENID_A,
      building_id: building.building_id,
      floor_id: floorId,
      level: 'available',
      now: BASE,
    });
    assert.equal(r.ok, true);

    // 恰好在阈值时刻查询，不算过期
    const atThreshold = isoAt(BASE, threshold);
    const resAtThreshold = board.getBoard({ now: atThreshold });
    assert.equal(resAtThreshold.ok, true);
    const rowAtThreshold = resAtThreshold.board.find(
      (item) => item.building_id === building.building_id && item.floor_id === floorId
    );
    assert.equal(rowAtThreshold.minutes_ago, threshold);
    assert.equal(rowAtThreshold.stale, false, '恰好等于阈值不算过期');
    assert.equal(rowAtThreshold.stale_message, null);

    // 超过阈值 1 分钟查询，应标记过期
    const overThreshold = isoAt(BASE, threshold + 1);
    const resOver = board.getBoard({ now: overThreshold });
    assert.equal(resOver.ok, true);
    const rowOver = resOver.board.find(
      (item) => item.building_id === building.building_id && item.floor_id === floorId
    );
    assert.equal(rowOver.minutes_ago, threshold + 1);
    assert.equal(rowOver.stale, true, '超过阈值应标记过期');
    assert.equal(rowOver.stale_message, '信息可能过期');
  });

  it('修正后的上报以修正时间为准参与聚合，看板状态同步更新（F-08）', () => {
    const { building, floors } = firstBuildingWithFloors(1);
    const floorId = floors[0].floor_id;

    // T+0 上报 available
    const created = reports.submitReport({
      openid: OPENID_A,
      building_id: building.building_id,
      floor_id: floorId,
      level: 'available',
      note: '有空位',
      now: BASE,
    });
    assert.equal(created.ok, true);

    // T+5 查询看板，应显示 available
    const t5 = isoAt(BASE, 5);
    const beforeCorrect = board.getBoard({ now: t5 });
    assert.equal(beforeCorrect.ok, true);
    const rowBefore = beforeCorrect.board.find(
      (item) => item.building_id === building.building_id && item.floor_id === floorId
    );
    assert.equal(rowBefore.status_label, '有空位');
    assert.equal(rowBefore.last_report_at, new Date(BASE).toISOString());
    assert.equal(rowBefore.minutes_ago, 5);

    // T+10 修正为 full
    const t10 = isoAt(BASE, 10);
    const corrected = reports.correctReport({
      openid: OPENID_A,
      report_id: created.report_id,
      level: 'full',
      note: '已坐满',
      now: t10,
    });
    assert.equal(corrected.ok, true, '本人当天修正应成功');
    assert.equal(corrected.updated_at, new Date(t10).toISOString());

    // T+15 查询看板，应以修正时间为准
    const t15 = isoAt(BASE, 15);
    const afterCorrect = board.getBoard({ now: t15 });
    assert.equal(afterCorrect.ok, true);
    const rowAfter = afterCorrect.board.find(
      (item) => item.building_id === building.building_id && item.floor_id === floorId
    );
    assert.equal(rowAfter.status_label, '已满', '修正后看板应显示新档位');
    assert.equal(rowAfter.last_report_at, new Date(t10).toISOString(), 'last_report_at 应为修正时间');
    assert.equal(rowAfter.minutes_ago, 5, 'minutes_ago 应从修正时间计算：15-10=5');
    assert.equal(rowAfter.stale, false);
  });

  it('跨日后旧记录不参与聚合，楼层恢复暂无数据（F-09）', () => {
    const { building, floors } = firstBuildingWithFloors(1);
    const floorId = floors[0].floor_id;

    // 当天 T+0 上报
    const r = reports.submitReport({
      openid: OPENID_A,
      building_id: building.building_id,
      floor_id: floorId,
      level: 'available',
      now: BASE,
    });
    assert.equal(r.ok, true);

    // 当天查询有数据
    const sameDay = board.getBoard({ now: isoAt(BASE, 30) });
    assert.equal(sameDay.ok, true);
    const rowSameDay = sameDay.board.find(
      (item) => item.building_id === building.building_id && item.floor_id === floorId
    );
    assert.equal(rowSameDay.status_label, '有空位', '当天应有数据');

    // 跨日到第二天（UTC 日期变化），旧记录不再参与聚合
    // BASE 是 2026-12-08T10:00:00Z，次日为 2026-12-09T00:00:00Z
    const nextDay = '2026-12-09T00:00:00.000Z';
    const crossDay = board.getBoard({ now: nextDay });
    assert.equal(crossDay.ok, true);
    const rowCrossDay = crossDay.board.find(
      (item) => item.building_id === building.building_id && item.floor_id === floorId
    );
    assert.equal(rowCrossDay.status_label, '暂无数据', '跨日后应恢复暂无数据');
    assert.equal(rowCrossDay.last_report_at, null);
    assert.equal(rowCrossDay.minutes_ago, null);
    assert.equal(rowCrossDay.stale, false);
    assert.equal(rowCrossDay.stale_message, null);
  });

  it('无当日有效上报的楼层返回暂无数据', () => {
    const { building, floors } = firstBuildingWithFloors(2);

    // 只在第一个楼层上报
    const r = reports.submitReport({
      openid: OPENID_A,
      building_id: building.building_id,
      floor_id: floors[0].floor_id,
      level: 'tight',
      now: BASE,
    });
    assert.equal(r.ok, true);

    // 查询看板
    const result = board.getBoard({ now: isoAt(BASE, 5) });
    assert.equal(result.ok, true);

    // 第一个楼层有数据
    const row0 = result.board.find(
      (item) => item.building_id === building.building_id && item.floor_id === floors[0].floor_id
    );
    assert.equal(row0.status_label, '基本满');

    // 第二个楼层无上报，应为暂无数据
    const row1 = result.board.find(
      (item) => item.building_id === building.building_id && item.floor_id === floors[1].floor_id
    );
    assert.equal(row1.status_label, '暂无数据');
    assert.equal(row1.last_report_at, null);
    assert.equal(row1.minutes_ago, null);
    assert.equal(row1.stale, false);
  });

  it('按楼栋过滤时只返回该楼栋楼层且顺序与配置一致', () => {
    const buildings = config.getBuildings();
    assert.ok(buildings.length >= 2, '配置应至少包含两个楼栋以覆盖过滤场景');

    const b0 = buildings[0];
    const b1 = buildings[1];
    const floorsB0 = config.getFloors(b0.building_id);
    const floorsB1 = config.getFloors(b1.building_id);

    // 在两个楼栋各上报一条
    const r0 = reports.submitReport({
      openid: OPENID_A,
      building_id: b0.building_id,
      floor_id: floorsB0[0].floor_id,
      level: 'available',
      now: BASE,
    });
    const r1 = reports.submitReport({
      openid: OPENID_B,
      building_id: b1.building_id,
      floor_id: floorsB1[0].floor_id,
      level: 'tight',
      now: BASE,
    });
    assert.equal(r0.ok, true);
    assert.equal(r1.ok, true);

    // 指定楼栋过滤
    const filtered = board.getBoard({ building_id: b0.building_id, now: isoAt(BASE, 5) });
    assert.equal(filtered.ok, true);

    // 只包含 b0 的楼层
    const allBuildingIds = new Set(filtered.board.map((row) => row.building_id));
    assert.equal(allBuildingIds.size, 1, '过滤后应只含一个楼栋');
    assert.ok(allBuildingIds.has(b0.building_id), '应包含指定楼栋');
    assert.ok(!allBuildingIds.has(b1.building_id), '不应包含其他楼栋');

    // 楼层顺序与配置一致
    const expectedFloorIds = floorsB0.map((f) => f.floor_id);
    const actualFloorIds = filtered.board.map((row) => row.floor_id);
    assert.deepEqual(actualFloorIds, expectedFloorIds, '楼层顺序应与配置一致');

    // groups 也应只含指定楼栋
    assert.equal(filtered.groups.length, 1);
    assert.equal(filtered.groups[0].building_id, b0.building_id);
  });

  it('groups 结构与 board 扁平数组一致，楼栋楼层顺序与配置一致', () => {
    const { building, floors } = firstBuildingWithFloors(2);

    // 在两个楼层分别上报
    const r0 = reports.submitReport({
      openid: OPENID_A,
      building_id: building.building_id,
      floor_id: floors[0].floor_id,
      level: 'available',
      now: BASE,
    });
    const r1 = reports.submitReport({
      openid: OPENID_B,
      building_id: building.building_id,
      floor_id: floors[1].floor_id,
      level: 'full',
      now: isoAt(BASE, 2),
    });
    assert.equal(r0.ok, true);
    assert.equal(r1.ok, true);

    const result = board.getBoard({ now: isoAt(BASE, 10) });
    assert.equal(result.ok, true);

    // groups 存在且为数组
    assert.ok(Array.isArray(result.groups), '应返回 groups 数组');
    assert.ok(result.groups.length > 0, 'groups 不应为空');

    // 找到目标楼栋的 group
    const group = result.groups.find((g) => g.building_id === building.building_id);
    assert.ok(group, '应找到目标楼栋的分组');
    assert.equal(group.building_name, building.name);

    // group.floors 顺序与配置一致
    const expectedFloorIds = floors.map((f) => f.floor_id);
    const actualFloorIds = group.floors.map((f) => f.floor_id);
    assert.deepEqual(actualFloorIds, expectedFloorIds, 'group.floors 顺序应与配置一致');

    // group.floors 内容与 board 中对应楼栋的行一致
    for (const floorRow of group.floors) {
      const boardRow = result.board.find(
        (r) => r.building_id === floorRow.building_id && r.floor_id === floorRow.floor_id
      );
      assert.ok(boardRow, `board 中应包含 ${floorRow.floor_id}`);
      assert.equal(floorRow.status_label, boardRow.status_label);
      assert.equal(floorRow.last_report_at, boardRow.last_report_at);
      assert.equal(floorRow.minutes_ago, boardRow.minutes_ago);
      assert.equal(floorRow.stale, boardRow.stale);
    }
  });

  it('配置变更后看板同步反映新的楼栋楼层清单与阈值', () => {
    // 使用默认配置先上报
    const { building, floors } = firstBuildingWithFloors(1);
    const r = reports.submitReport({
      openid: OPENID_A,
      building_id: building.building_id,
      floor_id: floors[0].floor_id,
      level: 'available',
      now: BASE,
    });
    assert.equal(r.ok, true);

    // 默认阈值下查询
    const defaultThreshold = config.getStaleThresholdMinutes();
    const beforeChange = board.getBoard({ now: isoAt(BASE, defaultThreshold - 1) });
    assert.equal(beforeChange.ok, true);
    assert.equal(beforeChange.stale_threshold_minutes, defaultThreshold);

    // 修改配置：缩短阈值
    const newThreshold = 10;
    config.configure({ stale_threshold_minutes: newThreshold });
    assert.equal(config.getStaleThresholdMinutes(), newThreshold);

    // 同样时间点查询，因阈值变短可能变为 stale
    const afterChange = board.getBoard({ now: isoAt(BASE, defaultThreshold - 1) });
    assert.equal(afterChange.ok, true);
    assert.equal(afterChange.stale_threshold_minutes, newThreshold, '看板应反映新阈值');

    const row = afterChange.board.find(
      (item) => item.building_id === building.building_id && item.floor_id === floors[0].floor_id
    );
    // defaultThreshold - 1 > newThreshold (10)，所以应该 stale
    if (defaultThreshold - 1 > newThreshold) {
      assert.equal(row.stale, true, '阈值缩短后原未过期的记录应变为过期');
      assert.equal(row.stale_message, '信息可能过期');
    }
  });

  it('未知楼栋返回 building_not_found，非法时间返回 invalid_input', () => {
    // 未知楼栋
    const unknown = board.getBoard({ building_id: 'no-such-building', now: BASE });
    assert.equal(unknown.ok, false);
    assert.equal(unknown.error, 'building_not_found');

    // 非法时间
    const badTime = board.getBoard({ now: 'not-a-date' });
    assert.equal(badTime.ok, false);
    assert.equal(badTime.error, 'invalid_input');
  });
});

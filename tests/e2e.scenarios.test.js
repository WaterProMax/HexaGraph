'use strict';

/**
 * 端到端场景验收测试（W5-03）
 *
 * 串联 W1–W4 已交付模块，逐条覆盖验收标准：
 *  - src/config.js（C1）、src/validate.js、src/identity.js、src/auth.js、
 *    src/reports.js（C3）、src/board.js（C4）
 *  - src/pages/board.js（L1 看板/上报页）、src/pages/my-reports.js（L2 我的上报页）
 *
 * 只做场景级断言，不新增业务实现。
 */

const test = require('node:test');
const assert = require('node:assert/strict');

const config = require('../src/config.js');
const validate = require('../src/validate.js');
const identity = require('../src/identity.js');
const auth = require('../src/auth.js');
const reports = require('../src/reports.js');
const board = require('../src/board.js');
const boardPage = require('../src/pages/board.js');
const myReportsPage = require('../src/pages/my-reports.js');

/** 每个场景前重置存储与配置，保证场景之间互不影响。 */
function resetAll() {
  reports.resetStore();
  identity.resetStore();
  config.resetConfig();
}

/** 从配置动态取合法楼栋与楼层，不硬编码清单。 */
function firstBuilding() {
  return config.getBuildings()[0];
}

function floorsOf(buildingId) {
  const floors = config.getFloors(buildingId);
  assert.ok(Array.isArray(floors) && floors.length > 0, '配置应提供楼层清单');
  return floors;
}

/** 找一个与给定楼栋不同的楼栋（用于切换场景）。 */
function otherBuilding(buildingId) {
  const found = config.getBuildings().find((item) => item.building_id !== buildingId);
  assert.ok(found, '配置应至少提供两个楼栋');
  return found;
}

const T0 = '2026-05-20T08:00:00.000Z';

test('场景1：进入首页按楼栋分组展示状态与时间（F-01）', () => {
  resetAll();
  const building = firstBuilding();
  const floors = floorsOf(building.building_id);

  // 先上报一条，验证“状态 + 时间”展示
  const submit = reports.submitReport({
    openid: 'user-a',
    building_id: building.building_id,
    floor_id: floors[0].floor_id,
    level: 'available',
    now: T0,
  });
  assert.equal(submit.ok, true);

  const page = boardPage.createBoardPage({ now: T0 });
  const state = page.getState();

  // 楼栋清单来自配置
  assert.deepEqual(
    state.buildings.map((item) => item.building_id),
    config.getBuildings().map((item) => item.building_id)
  );

  // 按楼栋分组展示
  assert.ok(state.groups.length >= 1);
  for (const group of state.groups) {
    assert.equal(typeof group.building_name, 'string');
    assert.ok(group.floors.length > 0);
  }

  // 当前选中楼栋的楼层与配置一致
  assert.equal(state.building_id, building.building_id);
  assert.deepEqual(
    page.getFloorViews().map((view) => view.floor_id),
    floors.map((floor) => floor.floor_id)
  );

  // 有上报楼层：状态文字 + “x 分钟前上报”
  const view = page.getFloorView(floors[0].floor_id);
  assert.equal(view.status_label, '有空位');
  assert.equal(view.minutes_ago, 0);
  assert.equal(view.time_text, '0 分钟前上报');
  assert.match(view.text, /有空位/);
  assert.match(view.text, /分钟前上报/);
});

test('场景2：提交“有空位”后看板刷新变为“有空位”且时间为刚刚（F-02）', () => {
  resetAll();
  const building = firstBuilding();
  const floors = floorsOf(building.building_id);
  const target = floors[1];

  const page = boardPage.createBoardPage({ now: T0 });
  // 上报前该楼层为暂无数据
  assert.equal(page.getFloorView(target.floor_id).status_label, '暂无数据');

  const result = page.submitReport({
    openid: 'user-a',
    floor_id: target.floor_id,
    level: 'available',
  });
  assert.equal(result.ok, true);

  // 提交后看板自动刷新
  const view = page.getFloorView(target.floor_id);
  assert.equal(view.status_label, '有空位');
  assert.equal(view.minutes_ago, 0);
  assert.equal(view.time_text, '0 分钟前上报');
  assert.equal(view.stale, false);
});

test('场景3：超过时效阈值显示“信息可能过期”（F-03）', () => {
  resetAll();
  const building = firstBuilding();
  const floors = floorsOf(building.building_id);
  const threshold = config.getStaleThresholdMinutes();

  reports.submitReport({
    openid: 'user-a',
    building_id: building.building_id,
    floor_id: floors[0].floor_id,
    level: 'available',
    now: T0,
  });

  // 恰好等于阈值：不算过期
  const atThreshold = new Date(Date.parse(T0) + threshold * 60 * 1000).toISOString();
  const pageAt = boardPage.createBoardPage({ now: atThreshold });
  const viewAt = pageAt.getFloorView(floors[0].floor_id);
  assert.equal(viewAt.stale, false);
  assert.equal(viewAt.stale_text, null);

  // 超过阈值：显示“信息可能过期”
  const overThreshold = new Date(Date.parse(T0) + (threshold + 1) * 60 * 1000).toISOString();
  const pageOver = boardPage.createBoardPage({ now: overThreshold });
  const viewOver = pageOver.getFloorView(floors[0].floor_id);
  assert.equal(viewOver.stale, true);
  assert.equal(viewOver.stale_text, '信息可能过期');
  assert.match(viewOver.text, /信息可能过期/);
});

test('场景4：同账号冷却内重复上报被拒、换账号成功（F-04）', () => {
  resetAll();
  const building = firstBuilding();
  const floors = floorsOf(building.building_id);
  const floorId = floors[0].floor_id;
  const cooldown = config.getCooldownMinutes();

  const page = boardPage.createBoardPage({ now: T0 });

  const first = page.submitReport({ openid: 'user-a', floor_id: floorId, level: 'available' });
  assert.equal(first.ok, true);

  // 冷却期内同账号重复上报被拒
  const withinCooldown = new Date(Date.parse(T0) + (cooldown - 1) * 60 * 1000).toISOString();
  page.setNow(withinCooldown);
  const second = page.submitReport({ openid: 'user-a', floor_id: floorId, level: 'full' });
  assert.equal(second.ok, false);
  assert.equal(second.error, 'cooldown_active');

  // 底层 auth 防刷校验同样拒绝
  const guard = auth.assertCanReport('user-a', floorId, withinCooldown, cooldown);
  assert.equal(guard.allowed, false);
  assert.equal(guard.error, 'cooldown_active');

  // 换账号成功
  const other = page.submitReport({ openid: 'user-b', floor_id: floorId, level: 'full' });
  assert.equal(other.ok, true);

  // 看板取最近一条：user-b 的“无空位”
  const view = page.getFloorView(floorId);
  assert.equal(view.status_label, '无空位');
  assert.equal(view.minutes_ago, 0);
});

test('场景5：非清单楼栋楼层被拒（F-05）', () => {
  resetAll();
  const building = firstBuilding();
  const floors = floorsOf(building.building_id);

  // 校验层直接拒绝
  assert.equal(validate.validateBuildingFloor('no-such-building', floors[0].floor_id).error, 'building_not_found');
  assert.equal(validate.validateBuildingFloor(building.building_id, 'no-such-floor').error, 'invalid_floor');

  // 上报层拒绝未知楼栋
  const unknownBuilding = reports.submitReport({
    openid: 'user-a',
    building_id: 'no-such-building',
    floor_id: floors[0].floor_id,
    level: 'available',
    now: T0,
  });
  assert.equal(unknownBuilding.ok, false);
  assert.equal(unknownBuilding.error, 'building_not_found');

  // 上报层拒绝清单外楼层
  const unknownFloor = reports.submitReport({
    openid: 'user-a',
    building_id: building.building_id,
    floor_id: 'no-such-floor',
    level: 'available',
    now: T0,
  });
  assert.equal(unknownFloor.ok, false);
  assert.equal(unknownFloor.error, 'invalid_floor');

  // 楼层属于其他楼栋时同样被拒
  const other = otherBuilding(building.building_id);
  const otherFloors = floorsOf(other.building_id);
  const crossFloor = reports.submitReport({
    openid: 'user-a',
    building_id: building.building_id,
    floor_id: otherFloors[0].floor_id,
    level: 'available',
    now: T0,
  });
  assert.equal(crossFloor.ok, false);
  assert.equal(crossFloor.error, 'invalid_floor');

  // 页面层提交同样被拒，且看板不被刷新为错误状态
  const page = boardPage.createBoardPage({ now: T0 });
  const pageResult = page.submitReport({
    openid: 'user-a',
    floor_id: 'no-such-floor',
    level: 'available',
  });
  assert.equal(pageResult.ok, false);
  assert.equal(pageResult.error, 'invalid_floor');
  assert.equal(page.getState().error, null);
});

test('场景6：切换楼栋仅显示该楼栋楼层（F-06）', () => {
  resetAll();
  const buildingA = firstBuilding();
  const buildingB = otherBuilding(buildingA.building_id);
  const floorsA = floorsOf(buildingA.building_id);
  const floorsB = floorsOf(buildingB.building_id);

  // 两个楼栋各上报一条
  reports.submitReport({
    openid: 'user-a',
    building_id: buildingA.building_id,
    floor_id: floorsA[0].floor_id,
    level: 'available',
    now: T0,
  });
  reports.submitReport({
    openid: 'user-b',
    building_id: buildingB.building_id,
    floor_id: floorsB[0].floor_id,
    level: 'full',
    now: T0,
  });

  const page = boardPage.createBoardPage({ building_id: buildingA.building_id, now: T0 });
  assert.deepEqual(
    page.getFloorViews().map((view) => view.floor_id),
    floorsA.map((floor) => floor.floor_id)
  );

  const switched = page.switchBuilding(buildingB.building_id);
  assert.equal(switched.ok, true);
  assert.equal(page.getState().building_id, buildingB.building_id);

  const views = page.getFloorViews();
  assert.deepEqual(views.map((view) => view.floor_id), floorsB.map((floor) => floor.floor_id));
  // 不串楼栋
  for (const view of views) {
    assert.equal(view.building_id, buildingB.building_id);
  }
  // 楼栋 A 的上报不会出现在楼栋 B
  assert.equal(page.getFloorView(floorsA[0].floor_id), null);
  // 楼栋 B 自己的上报可见
  assert.equal(page.getFloorView(floorsB[0].floor_id).status_label, '无空位');

  // 未知楼栋切换被拒且保持原楼栋
  const bad = page.switchBuilding('no-such-building');
  assert.equal(bad.ok, false);
  assert.equal(bad.error, 'building_not_found');
  assert.equal(page.getState().building_id, buildingB.building_id);
});

test('场景7：修正后看板更新且记录含修正时间（F-07 / F-08）', () => {
  resetAll();
  const building = firstBuilding();
  const floors = floorsOf(building.building_id);
  const floorId = floors[0].floor_id;

  const page = boardPage.createBoardPage({ now: T0 });
  const submitted = page.submitReport({ openid: 'user-a', floor_id: floorId, level: 'available' });
  assert.equal(submitted.ok, true);
  assert.equal(page.getFloorView(floorId).status_label, '有空位');

  const correctAt = new Date(Date.parse(T0) + 5 * 60 * 1000).toISOString();
  page.setNow(correctAt);

  const myPage = myReportsPage.createMyReportsPage({ openid: 'user-a', now: correctAt, board: page });
  const before = myPage.getReportView(submitted.report_id);
  assert.equal(before.corrected, false);
  assert.equal(before.can_correct, true);
  assert.equal(before.updated_text, null);

  const corrected = myPage.correctReport({
    report_id: submitted.report_id,
    level: 'full',
    note: '已满',
  });
  assert.equal(corrected.ok, true);
  assert.equal(corrected.updated_at, correctAt);

  // 记录含修正时间
  const after = myPage.getReportView(submitted.report_id);
  assert.equal(after.corrected, true);
  assert.equal(after.updated_at, correctAt);
  assert.ok(after.updated_text, '修正后应展示修正时间');
  assert.match(after.text, /修正时间：/);
  assert.equal(after.level_label, '无空位');
  assert.equal(after.can_correct, false);

  // 看板同步更新为修正后的档位与时间
  const view = page.getFloorView(floorId);
  assert.equal(view.status_label, '无空位');
  assert.equal(view.minutes_ago, 0);
  assert.equal(view.time_text, '0 分钟前上报');

  // 已修正记录二次修正被拒
  const again = myPage.correctReport({ report_id: submitted.report_id, level: 'available' });
  assert.equal(again.ok, false);
  assert.equal(again.error, 'already_corrected');
});

test('场景8：多条有效上报取最近一条（F-01）', () => {
  resetAll();
  const building = firstBuilding();
  const floors = floorsOf(building.building_id);
  const floorId = floors[0].floor_id;

  // 不同账号同楼层上报（同账号受冷却限制）
  const first = reports.submitReport({
    openid: 'user-a',
    building_id: building.building_id,
    floor_id: floorId,
    level: 'available',
    now: T0,
  });
  assert.equal(first.ok, true);

  const later = new Date(Date.parse(T0) + 10 * 60 * 1000).toISOString();
  const second = reports.submitReport({
    openid: 'user-b',
    building_id: building.building_id,
    floor_id: floorId,
    level: 'tight',
    now: later,
  });
  assert.equal(second.ok, true);

  const result = board.getBoard({ building_id: building.building_id, now: later });
  assert.equal(result.ok, true);
  const row = result.board.find((item) => item.floor_id === floorId);
  assert.ok(row);
  // 取最近一条（user-b 的 tight）
  assert.equal(row.status_label, '基本满');
  assert.equal(row.last_report_at, later);
  assert.equal(row.minutes_ago, 0);

  // 页面层归一化后展示“紧张”
  const page = boardPage.createBoardPage({ building_id: building.building_id, now: later });
  assert.equal(page.getFloorView(floorId).status_label, '紧张');
});

test('场景9：跨日后显示“暂无数据”（F-09）', () => {
  resetAll();
  const building = firstBuilding();
  const floors = floorsOf(building.building_id);
  const floorId = floors[0].floor_id;

  reports.submitReport({
    openid: 'user-a',
    building_id: building.building_id,
    floor_id: floorId,
    level: 'available',
    now: T0,
  });

  const sameDay = boardPage.createBoardPage({ building_id: building.building_id, now: T0 });
  assert.equal(sameDay.getFloorView(floorId).status_label, '有空位');

  // 次日同一时刻：旧记录不参与聚合
  const nextDay = new Date(Date.parse(T0) + 24 * 60 * 60 * 1000).toISOString();
  const pageNextDay = boardPage.createBoardPage({ building_id: building.building_id, now: nextDay });
  const view = pageNextDay.getFloorView(floorId);
  assert.equal(view.status_label, '暂无数据');
  assert.equal(view.minutes_ago, null);
  assert.equal(view.time_text, null);
  assert.equal(view.stale, false);

  // 底层看板同样回到暂无数据
  const result = board.getBoard({ building_id: building.building_id, now: nextDay });
  const row = result.board.find((item) => item.floor_id === floorId);
  assert.equal(row.status_label, '暂无数据');
  assert.equal(row.last_report_at, null);
});

test('场景10：无上报楼层显示“暂无数据”', () => {
  resetAll();
  const building = firstBuilding();
  const floors = floorsOf(building.building_id);
  assert.ok(floors.length >= 2, '需要至少两个楼层以区分有/无上报');

  reports.submitReport({
    openid: 'user-a',
    building_id: building.building_id,
    floor_id: floors[0].floor_id,
    level: 'available',
    now: T0,
  });

  const page = boardPage.createBoardPage({ building_id: building.building_id, now: T0 });
  const untouched = page.getFloorView(floors[1].floor_id);
  assert.equal(untouched.status_label, '暂无数据');
  assert.equal(untouched.minutes_ago, null);
  assert.equal(untouched.time_text, null);
  assert.match(untouched.text, /暂无数据/);

  // 有上报楼层不受影响
  assert.equal(page.getFloorView(floors[0].floor_id).status_label, '有空位');
});
'use strict';

/**
 * 看板页与上报页界面逻辑测试（M5 / F-01 / F-02 / F-03 / F-06 / N-01 / N-06）
 *
 * 覆盖：
 *  - 按楼栋分组渲染各楼层文字状态标签与“x 分钟前上报”；
 *  - 切换楼栋后楼层列表只含该楼栋楼层；
 *  - 无上报楼层显示“暂无数据”；
 *  - 超过时效阈值显示“信息可能过期”文字；
 *  - 提交上报后重新拉取看板数据，刷新可见更新。
 *
 * 楼栋楼层清单与阈值全部从 config 动态读取，不硬编码。
 */

const test = require('node:test');
const assert = require('node:assert');

const config = require('../src/config.js');
const identity = require('../src/identity.js');
const reports = require('../src/reports.js');
const page = require('../src/pages/board.js');

const NOW = '2026-03-10T10:00:00.000Z';

function reset() {
  reports.resetStore();
  identity.resetStore();
  config.resetConfig();
}

function buildings() {
  return config.getBuildings();
}

function floorsOf(buildingId) {
  return config.getFloors(buildingId);
}

test('按楼栋分组渲染：每个楼层都有文字状态标签与“x 分钟前上报”', () => {
  reset();
  const list = buildings();
  const first = list[0];
  const floors = floorsOf(first.building_id);

  reports.submitReport({
    openid: 'user-a',
    building_id: first.building_id,
    floor_id: floors[0].floor_id,
    level: 'available',
    now: '2026-03-10T09:40:00.000Z',
  });

  const view = page.createBoardPage({ now: NOW });
  const state = view.getState();

  assert.strictEqual(state.building_id, first.building_id);
  assert.strictEqual(state.groups.length, 1, '只展示当前选中楼栋');
  const group = state.groups[0];
  assert.strictEqual(group.building_id, first.building_id);
  assert.strictEqual(group.building_name, first.name);
  assert.strictEqual(group.floors.length, floors.length);

  const reported = group.floors[0];
  assert.strictEqual(reported.status_label, '有空位');
  assert.strictEqual(reported.time_text, '20 分钟前上报');
  assert.strictEqual(reported.stale, false);
  assert.strictEqual(reported.stale_text, null);
  assert.ok(reported.text.includes('有空位'));
  assert.ok(reported.text.includes('20 分钟前上报'));

  // 状态一律以文字标签呈现，颜色仅作辅助
  assert.strictEqual(typeof reported.status_color, 'string');
});

test('切换楼栋后楼层列表只含该楼栋楼层', () => {
  reset();
  const list = buildings();
  assert.ok(list.length >= 2, '配置中应至少有两个楼栋');

  const view = page.createBoardPage({ now: NOW });
  const target = list[list.length - 1];
  const expectedFloors = floorsOf(target.building_id);

  const switched = view.switchBuilding(target.building_id);
  assert.strictEqual(switched.ok, true);

  const state = view.getState();
  assert.strictEqual(state.building_id, target.building_id);
  assert.strictEqual(state.groups.length, 1);
  assert.strictEqual(state.groups[0].building_id, target.building_id);
  assert.deepStrictEqual(
    state.groups[0].floors.map((floor) => floor.floor_id),
    expectedFloors.map((floor) => floor.floor_id)
  );
  assert.ok(state.groups[0].floors.every((floor) => floor.building_id === target.building_id));
  assert.deepStrictEqual(
    state.floors.map((floor) => floor.floor_id),
    expectedFloors.map((floor) => floor.floor_id)
  );

  // 切回第一个楼栋
  view.switchBuilding(list[0].building_id);
  const back = view.getState();
  assert.strictEqual(back.building_id, list[0].building_id);
  assert.ok(back.groups[0].floors.every((floor) => floor.building_id === list[0].building_id));
});

test('切换楼栋时其他楼栋的上报不会串到当前楼栋', () => {
  reset();
  const list = buildings();
  const first = list[0];
  const second = list[1];

  reports.submitReport({
    openid: 'user-a',
    building_id: first.building_id,
    floor_id: floorsOf(first.building_id)[0].floor_id,
    level: 'full',
    now: '2026-03-10T09:50:00.000Z',
  });

  const view = page.createBoardPage({ now: NOW });
  assert.strictEqual(view.getFloorViews()[0].status_label, '无空位');

  view.switchBuilding(second.building_id);
  const views = view.getFloorViews();
  assert.ok(views.every((floor) => floor.status_label === '暂无数据'));
});

test('无上报楼层显示“暂无数据”', () => {
  reset();
  const first = buildings()[0];
  const floors = floorsOf(first.building_id);

  reports.submitReport({
    openid: 'user-a',
    building_id: first.building_id,
    floor_id: floors[0].floor_id,
    level: 'tight',
    now: '2026-03-10T09:50:00.000Z',
  });

  const view = page.createBoardPage({ now: NOW });
  const empty = view.getFloorView(floors[1].floor_id);
  assert.ok(empty);
  assert.strictEqual(empty.status_label, '暂无数据');
  assert.strictEqual(empty.time_text, null);
  assert.strictEqual(empty.minutes_ago, null);
  assert.strictEqual(empty.stale, false);
  assert.ok(empty.text.includes('暂无数据'));
});

test('超过时效阈值显示“信息可能过期”文字标记', () => {
  reset();
  const first = buildings()[0];
  const floor = floorsOf(first.building_id)[0];
  const threshold = config.getStaleThresholdMinutes();

  reports.submitReport({
    openid: 'user-a',
    building_id: first.building_id,
    floor_id: floor.floor_id,
    level: 'available',
    now: '2026-03-10T08:00:00.000Z',
  });

  const view = page.createBoardPage({ now: NOW });
  const row = view.getFloorView(floor.floor_id);
  assert.ok(row.minutes_ago > threshold);
  assert.strictEqual(row.stale, true);
  assert.strictEqual(row.stale_text, '信息可能过期');
  assert.ok(row.text.includes('信息可能过期'));
  assert.ok(row.text.includes('有空位'));
});

test('未超过阈值时不显示过期标记', () => {
  reset();
  const first = buildings()[0];
  const floor = floorsOf(first.building_id)[0];

  reports.submitReport({
    openid: 'user-a',
    building_id: first.building_id,
    floor_id: floor.floor_id,
    level: 'available',
    now: '2026-03-10T09:55:00.000Z',
  });

  const view = page.createBoardPage({ now: NOW });
  const row = view.getFloorView(floor.floor_id);
  assert.strictEqual(row.stale, false);
  assert.strictEqual(row.stale_text, null);
  assert.ok(!row.text.includes('信息可能过期'));
});

test('提交上报后重新拉取看板数据，刷新可见更新', () => {
  reset();
  const first = buildings()[0];
  const floor = floorsOf(first.building_id)[0];

  const view = page.createBoardPage({ now: NOW });
  const before = view.getFloorView(floor.floor_id);
  assert.strictEqual(before.status_label, '暂无数据');

  const submitted = view.submitReport({
    openid: 'user-a',
    floor_id: floor.floor_id,
    level: 'full',
  });
  assert.strictEqual(submitted.ok, true);
  assert.ok(submitted.report_id);

  const after = view.getFloorView(floor.floor_id);
  assert.strictEqual(after.status_label, '无空位');
  assert.strictEqual(after.time_text, '0 分钟前上报');
  assert.strictEqual(after.stale, false);
  assert.ok(after.text.includes('无空位'));

  // 页面状态同步刷新
  const state = view.getState();
  assert.strictEqual(state.last_submit.ok, true);
  assert.strictEqual(state.groups[0].floors[0].status_label, '无空位');
});

test('上报失败时返回错误且看板不被刷新为错误状态', () => {
  reset();
  const first = buildings()[0];
  const floor = floorsOf(first.building_id)[0];

  const view = page.createBoardPage({ now: NOW });
  const bad = view.submitReport({
    openid: 'user-a',
    floor_id: 'no-such-floor',
    level: 'available',
  });
  assert.strictEqual(bad.ok, false);
  assert.strictEqual(bad.error, 'invalid_floor');

  const state = view.getState();
  assert.strictEqual(state.error, null);
  assert.strictEqual(state.last_submit.ok, false);
  assert.strictEqual(view.getFloorView(floor.floor_id).status_label, '暂无数据');
});

test('上报页提供文字档位选项，切换楼栋后上报落到当前楼栋', () => {
  reset();
  const list = buildings();
  const target = list[list.length - 1];
  const floor = floorsOf(target.building_id)[0];

  const view = page.createBoardPage({ now: NOW });
  const options = view.getLevelOptions();
  assert.deepStrictEqual(
    options.map((item) => item.label),
    ['有空位', '紧张', '无空位']
  );

  view.switchBuilding(target.building_id);
  const submitted = view.submitReport({
    openid: 'user-b',
    floor_id: floor.floor_id,
    level: 'tight',
  });
  assert.strictEqual(submitted.ok, true);

  const row = view.getFloorView(floor.floor_id);
  assert.strictEqual(row.building_id, target.building_id);
  assert.strictEqual(row.status_label, '紧张');
});

test('未知楼栋切换返回 building_not_found 且保持原楼栋', () => {
  reset();
  const first = buildings()[0];
  const view = page.createBoardPage({ now: NOW });

  const result = view.switchBuilding('no-such-building');
  assert.strictEqual(result.ok, false);
  assert.strictEqual(result.error, 'building_not_found');
  assert.strictEqual(view.getState().building_id, first.building_id);
});

test('楼栋楼层清单来自 config，配置变更后页面同步变化', () => {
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

    const view = page.createBoardPage({ now: NOW });
    const state = view.getState();
    assert.strictEqual(state.buildings.length, 1);
    assert.strictEqual(state.building_id, 'lab');
    assert.strictEqual(state.stale_threshold_minutes, 5);
    assert.strictEqual(state.groups[0].floors.length, 1);

    const row = view.getFloorView('lab-1');
    assert.strictEqual(row.status_label, '有空位');
    assert.strictEqual(row.minutes_ago, 10);
    assert.strictEqual(row.stale, true);
    assert.ok(row.text.includes('信息可能过期'));
  } finally {
    config.resetConfig();
  }
});

test('formatMinutesAgo 与 normalizeStatusLabel 文案正确', () => {
  assert.strictEqual(page.formatMinutesAgo(0), '0 分钟前上报');
  assert.strictEqual(page.formatMinutesAgo(35), '35 分钟前上报');
  assert.strictEqual(page.formatMinutesAgo(null), null);
  assert.strictEqual(page.normalizeStatusLabel('有空位'), '有空位');
  assert.strictEqual(page.normalizeStatusLabel('基本满'), '紧张');
  assert.strictEqual(page.normalizeStatusLabel('已满'), '无空位');
  assert.strictEqual(page.normalizeStatusLabel('暂无数据'), '暂无数据');
  assert.strictEqual(page.normalizeStatusLabel(undefined), '暂无数据');
});
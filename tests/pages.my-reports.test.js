'use strict';

/**
 * “我的上报”页界面逻辑测试（M5 / F-07 / N-01 / C3）
 *
 * 覆盖：
 *  - 展示本人当天上报记录（档位、备注、上报时间、修正时间）；
 *  - 修正提交成功后记录中出现修正时间，且看板数据同步刷新；
 *  - 已修正记录不再提供修正入口。
 *
 * 楼栋楼层清单从 config 动态读取，不硬编码。
 */

const test = require('node:test');
const assert = require('node:assert');

const config = require('../src/config.js');
const identity = require('../src/identity.js');
const reports = require('../src/reports.js');
const boardPage = require('../src/pages/board.js');
const page = require('../src/pages/my-reports.js');

const NOW = '2026-03-10T10:00:00.000Z';

function reset() {
  reports.resetStore();
  identity.resetStore();
  config.resetConfig();
}

function firstFloor() {
  const building = config.getBuildings()[0];
  const floors = config.getFloors(building.building_id);
  return { building_id: building.building_id, floor_id: floors[0].floor_id };
}

test('展示本人当天上报记录：档位、备注、上报时间、修正时间', () => {
  reset();
  const target = firstFloor();

  reports.submitReport({
    openid: 'user-a',
    building_id: target.building_id,
    floor_id: target.floor_id,
    level: 'available',
    note: '靠窗位置',
    now: '2026-03-10T09:30:00.000Z',
  });

  const view = page.createMyReportsPage({ openid: 'user-a', now: NOW });
  const list = view.getReportViews();
  assert.strictEqual(list.length, 1);

  const item = list[0];
  assert.strictEqual(item.level, 'available');
  assert.strictEqual(item.level_label, '有空位');
  assert.strictEqual(item.note, '靠窗位置');
  assert.ok(item.created_text, '应展示上报时间');
  assert.strictEqual(item.updated_at, null);
  assert.strictEqual(item.updated_text, null);
  assert.strictEqual(item.corrected, false);
  assert.strictEqual(item.can_correct, true);
  assert.strictEqual(item.action_label, '修正');
  assert.ok(item.text.includes('有空位'));
  assert.ok(item.text.includes('靠窗位置'));
  assert.ok(item.text.includes('上报时间'));
  assert.ok(!item.text.includes('修正时间'));
});

test('只展示本人当天记录，他人与跨日记录不出现', () => {
  reset();
  const target = firstFloor();

  reports.submitReport({
    openid: 'user-a',
    building_id: target.building_id,
    floor_id: target.floor_id,
    level: 'tight',
    now: '2026-03-10T09:30:00.000Z',
  });
  reports.submitReport({
    openid: 'user-b',
    building_id: target.building_id,
    floor_id: target.floor_id,
    level: 'full',
    now: '2026-03-10T09:35:00.000Z',
  });
  reports.submitReport({
    openid: 'user-a',
    building_id: target.building_id,
    floor_id: target.floor_id,
    level: 'available',
    now: '2026-03-09T09:35:00.000Z',
  });

  const view = page.createMyReportsPage({ openid: 'user-a', now: NOW });
  const list = view.getReportViews();
  assert.strictEqual(list.length, 1);
  assert.strictEqual(list[0].level, 'tight');
});

test('修正提交成功后记录中出现修正时间，且看板数据同步刷新', () => {
  reset();
  const target = firstFloor();

  reports.submitReport({
    openid: 'user-a',
    building_id: target.building_id,
    floor_id: target.floor_id,
    level: 'available',
    note: '旧备注',
    now: '2026-03-10T09:30:00.000Z',
  });

  const board = boardPage.createBoardPage({ now: NOW });
  assert.strictEqual(board.getFloorView(target.floor_id).status_label, '有空位');

  const view = page.createMyReportsPage({ openid: 'user-a', now: NOW, board });
  const before = view.getReportViews()[0];
  assert.strictEqual(before.can_correct, true);

  const result = view.correctReport({
    report_id: before.report_id,
    level: 'full',
    note: '已满',
  });
  assert.strictEqual(result.ok, true);
  assert.ok(result.updated_at);

  const after = view.getReportView(before.report_id);
  assert.strictEqual(after.level, 'full');
  assert.strictEqual(after.level_label, '无空位');
  assert.strictEqual(after.note, '已满');
  assert.strictEqual(after.created_at, before.created_at, '上报时间不变');
  assert.ok(after.updated_at, '记录中出现修正时间');
  assert.ok(after.updated_text, '展示修正时间文案');
  assert.ok(after.text.includes('修正时间'));
  assert.strictEqual(after.corrected, true);

  // 看板数据同步刷新
  assert.strictEqual(board.getFloorView(target.floor_id).status_label, '无空位');
  assert.strictEqual(view.getState().last_correction.ok, true);
});

test('已修正记录不再提供修正入口，二次修正被拒绝', () => {
  reset();
  const target = firstFloor();

  reports.submitReport({
    openid: 'user-a',
    building_id: target.building_id,
    floor_id: target.floor_id,
    level: 'available',
    now: '2026-03-10T09:30:00.000Z',
  });

  const view = page.createMyReportsPage({ openid: 'user-a', now: NOW });
  const reportId = view.getReportViews()[0].report_id;

  assert.strictEqual(view.getCorrectableReports().length, 1);
  assert.strictEqual(view.correctReport({ report_id: reportId, level: 'tight' }).ok, true);

  const corrected = view.getReportView(reportId);
  assert.strictEqual(corrected.can_correct, false);
  assert.strictEqual(corrected.action_label, '已修正');
  assert.strictEqual(view.getCorrectableReports().length, 0);

  const again = view.correctReport({ report_id: reportId, level: 'full' });
  assert.strictEqual(again.ok, false);
  assert.strictEqual(again.error, 'already_corrected');
  assert.strictEqual(view.getReportView(reportId).level, 'tight', '二次修正不改变记录');
});

test('修正他人记录返回 not_owner，记录保持不变', () => {
  reset();
  const target = firstFloor();

  reports.submitReport({
    openid: 'user-a',
    building_id: target.building_id,
    floor_id: target.floor_id,
    level: 'available',
    now: '2026-03-10T09:30:00.000Z',
  });

  const view = page.createMyReportsPage({ openid: 'user-b', now: NOW });
  assert.strictEqual(view.getReportViews().length, 0);

  const result = view.correctReport({
    report_id: reports.getStoreSnapshot()[0].report_id,
    level: 'full',
  });
  assert.strictEqual(result.ok, false);
  assert.strictEqual(result.error, 'not_owner');
});

test('未登录时列表为空并返回 not_logged_in', () => {
  reset();
  const view = page.createMyReportsPage({ now: NOW });
  assert.strictEqual(view.getReportViews().length, 0);
  assert.strictEqual(view.getState().error, 'not_logged_in');

  view.setOpenid('user-a');
  const refreshed = view.refresh();
  assert.strictEqual(refreshed.ok, true);
  assert.strictEqual(view.getState().error, null);
});

test('档位选项与展示文案工具函数正确', () => {
  assert.deepStrictEqual(
    page.LEVEL_OPTIONS.map((item) => item.label),
    ['有空位', '紧张', '无空位']
  );
  assert.strictEqual(page.levelLabel('tight'), '紧张');
  assert.strictEqual(page.formatTime('2026-03-10T09:30:00.000Z'), '2026-03-10 09:30:00');
  assert.strictEqual(page.formatTime(null), null);
  assert.strictEqual(page.formatTime('not-a-time'), null);
});
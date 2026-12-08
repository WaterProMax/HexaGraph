'use strict';

const test = require('node:test');
const assert = require('node:assert');

const config = require('../src/config.js');
const identity = require('../src/identity.js');
const reports = require('../src/reports.js');

const {
  submitReport,
  correctReport,
  getMyReports,
  getReportById,
  getStoreSnapshot,
  resetStore,
  ERROR_INVALID_FLOOR,
  ERROR_COOLDOWN_ACTIVE,
  ERROR_NOT_OWNER,
  ERROR_ALREADY_CORRECTED,
} = reports;

const BASE = '2026-12-08T10:00:00.000Z';

function minutesLater(baseIso, minutes) {
  return new Date(Date.parse(baseIso) + minutes * 60 * 1000).toISOString();
}

test.beforeEach(() => {
  resetStore();
  identity.resetStore();
  config.resetConfig();
});

test('合法上报成功：返回 report_id 与 created_at 并入库', () => {
  const result = submitReport({
    openid: 'openid-a',
    building_id: 'lib',
    floor_id: 'lib-2',
    level: 'available',
    note: '靠窗有空位',
    now: BASE,
  });

  assert.strictEqual(result.ok, true);
  assert.strictEqual(typeof result.report_id, 'string');
  assert.ok(result.report_id.length > 0);
  assert.strictEqual(result.created_at, new Date(BASE).toISOString());

  const stored = getReportById(result.report_id);
  assert.ok(stored);
  assert.strictEqual(stored.report_id, result.report_id);
  assert.strictEqual(stored.openid, 'openid-a');
  assert.strictEqual(stored.building_id, 'lib');
  assert.strictEqual(stored.floor_id, 'lib-2');
  assert.strictEqual(stored.level, 'available');
  assert.strictEqual(stored.note, '靠窗有空位');
  assert.strictEqual(stored.created_at, new Date(BASE).toISOString());
  assert.strictEqual(stored.updated_at, null);
  assert.strictEqual(stored.report_date, '2026-12-08');

  assert.strictEqual(getStoreSnapshot().length, 1);
});

test('备注可选：不传 note 时记录为空字符串', () => {
  const result = submitReport({
    openid: 'openid-a',
    building_id: 'teach-a',
    floor_id: 'teach-a-3',
    level: 'tight',
    now: BASE,
  });
  assert.strictEqual(result.ok, true);
  assert.strictEqual(getReportById(result.report_id).note, '');
});

test('楼栋楼层不在清单内返回 invalid_floor', () => {
  const result = submitReport({
    openid: 'openid-a',
    building_id: 'lib',
    floor_id: 'lib-99',
    level: 'available',
    now: BASE,
  });

  assert.strictEqual(result.ok, false);
  assert.strictEqual(result.error, ERROR_INVALID_FLOOR);
  assert.strictEqual(getStoreSnapshot().length, 0);
});

test('楼层不属于所给楼栋时同样被拒', () => {
  const result = submitReport({
    openid: 'openid-a',
    building_id: 'lib',
    floor_id: 'teach-a-1',
    level: 'available',
    now: BASE,
  });

  assert.strictEqual(result.ok, false);
  assert.strictEqual(result.error, ERROR_INVALID_FLOOR);
  assert.strictEqual(getStoreSnapshot().length, 0);
});

test('未知楼栋被拒且不入库', () => {
  const result = submitReport({
    openid: 'openid-a',
    building_id: 'no-such-building',
    floor_id: 'lib-1',
    level: 'available',
    now: BASE,
  });

  assert.strictEqual(result.ok, false);
  assert.ok(['building_not_found', 'invalid_floor'].includes(result.error));
  assert.strictEqual(getStoreSnapshot().length, 0);
});

test('同一 openid 在冷却时间内重复上报返回 cooldown_active', () => {
  const first = submitReport({
    openid: 'openid-a',
    building_id: 'lib',
    floor_id: 'lib-1',
    level: 'available',
    now: BASE,
  });
  assert.strictEqual(first.ok, true);

  const second = submitReport({
    openid: 'openid-a',
    building_id: 'lib',
    floor_id: 'lib-1',
    level: 'full',
    now: minutesLater(BASE, 5),
  });

  assert.strictEqual(second.ok, false);
  assert.strictEqual(second.error, ERROR_COOLDOWN_ACTIVE);
  assert.strictEqual(getStoreSnapshot().length, 1);
});

test('冷却时间过后可再次上报同一楼层', () => {
  const cooldown = config.getCooldownMinutes();
  const first = submitReport({
    openid: 'openid-a',
    building_id: 'lib',
    floor_id: 'lib-1',
    level: 'available',
    now: BASE,
  });
  assert.strictEqual(first.ok, true);

  const second = submitReport({
    openid: 'openid-a',
    building_id: 'lib',
    floor_id: 'lib-1',
    level: 'tight',
    now: minutesLater(BASE, cooldown + 1),
  });
  assert.strictEqual(second.ok, true);
  assert.notStrictEqual(second.report_id, first.report_id);
  assert.strictEqual(getStoreSnapshot().length, 2);
});

test('不同 openid 对同一楼层可立即上报', () => {
  const a = submitReport({
    openid: 'openid-a',
    building_id: 'lib',
    floor_id: 'lib-1',
    level: 'available',
    now: BASE,
  });
  const b = submitReport({
    openid: 'openid-b',
    building_id: 'lib',
    floor_id: 'lib-1',
    level: 'full',
    now: minutesLater(BASE, 1),
  });
  assert.strictEqual(a.ok, true);
  assert.strictEqual(b.ok, true);
});

test('my_reports 仅返回该 openid 当天记录', () => {
  // 当天：openid-a 两条（不同楼层，避免冷却）
  const a1 = submitReport({
    openid: 'openid-a',
    building_id: 'lib',
    floor_id: 'lib-1',
    level: 'available',
    now: '2026-12-08T08:00:00.000Z',
  });
  const a2 = submitReport({
    openid: 'openid-a',
    building_id: 'lib',
    floor_id: 'lib-2',
    level: 'tight',
    now: '2026-12-08T09:00:00.000Z',
  });
  // 当天：openid-b 一条
  submitReport({
    openid: 'openid-b',
    building_id: 'lib',
    floor_id: 'lib-1',
    level: 'full',
    now: '2026-12-08T09:30:00.000Z',
  });
  // 前一天：openid-a 一条
  submitReport({
    openid: 'openid-a',
    building_id: 'lib',
    floor_id: 'lib-3',
    level: 'available',
    now: '2026-12-07T09:00:00.000Z',
  });

  const mine = getMyReports('openid-a', '2026-12-08T12:00:00.000Z');
  assert.strictEqual(mine.length, 2);
  assert.deepStrictEqual(
    mine.map((item) => item.report_id),
    [a1.report_id, a2.report_id]
  );
  for (const item of mine) {
    assert.strictEqual(item.openid, 'openid-a');
    assert.strictEqual(item.report_date, '2026-12-08');
  }

  // 前一天查询只含前一天记录
  const previousDay = getMyReports('openid-a', '2026-12-07T23:00:00.000Z');
  assert.strictEqual(previousDay.length, 1);
  assert.strictEqual(previousDay[0].report_date, '2026-12-07');

  // 无记录的 openid 返回空数组
  assert.deepStrictEqual(getMyReports('openid-c', '2026-12-08T12:00:00.000Z'), []);
});

test('非法入参被拒绝且不入库', () => {
  assert.strictEqual(submitReport({}).ok, false);
  assert.strictEqual(
    submitReport({ openid: '', building_id: 'lib', floor_id: 'lib-1', level: 'available', now: BASE }).ok,
    false
  );
  assert.strictEqual(
    submitReport({ openid: 'openid-a', building_id: 'lib', floor_id: 'lib-1', level: 'unknown', now: BASE }).ok,
    false
  );
  assert.strictEqual(
    submitReport({ openid: 'openid-a', building_id: 'lib', floor_id: 'lib-1', level: 'available', now: 'bad-time' }).ok,
    false
  );
  assert.strictEqual(getStoreSnapshot().length, 0);
  assert.deepStrictEqual(getMyReports('', BASE), []);
});

test('记录中不含姓名、学号、手机号、位置等隐私字段', () => {
  submitReport({
    openid: 'openid-a',
    building_id: 'lib',
    floor_id: 'lib-1',
    level: 'available',
    now: BASE,
  });
  const serialized = JSON.stringify(getStoreSnapshot());
  for (const forbidden of ['student', 'phone', 'latitude', 'longitude']) {
    assert.ok(!serialized.includes(forbidden), `记录中不应出现 ${forbidden}`);
  }
});

// ---------------------------------------------------------------------------
// 修正能力（F-07）
// ---------------------------------------------------------------------------

test('本人当天上报修正成功：updated_at 非空且 created_at 不变', () => {
  const created = submitReport({
    openid: 'openid-a',
    building_id: 'lib',
    floor_id: 'lib-1',
    level: 'available',
    note: '有空位',
    now: BASE,
  });
  assert.strictEqual(created.ok, true);

  const correctedAt = minutesLater(BASE, 10);
  const result = correctReport({
    openid: 'openid-a',
    report_id: created.report_id,
    level: 'full',
    note: '已坐满',
    now: correctedAt,
  });

  assert.strictEqual(result.ok, true);
  assert.strictEqual(result.report_id, created.report_id);
  assert.strictEqual(result.created_at, new Date(BASE).toISOString());
  assert.strictEqual(result.updated_at, new Date(correctedAt).toISOString());
  assert.ok(result.updated_at && result.updated_at.length > 0);

  const stored = getReportById(created.report_id);
  assert.strictEqual(stored.level, 'full');
  assert.strictEqual(stored.note, '已坐满');
  assert.strictEqual(stored.updated_at, new Date(correctedAt).toISOString());
  assert.strictEqual(stored.created_at, new Date(BASE).toISOString());
  assert.strictEqual(stored.report_date, '2026-12-08');
  assert.strictEqual(stored.building_id, 'lib');
  assert.strictEqual(stored.floor_id, 'lib-1');
  assert.strictEqual(stored.openid, 'openid-a');

  // 修正不新增记录
  assert.strictEqual(getStoreSnapshot().length, 1);
});

test('修正后备注可清空，且 my_reports 中可见 updated_at', () => {
  const created = submitReport({
    openid: 'openid-a',
    building_id: 'teach-a',
    floor_id: 'teach-a-2',
    level: 'tight',
    note: '有点挤',
    now: BASE,
  });
  assert.strictEqual(created.ok, true);

  const correctedAt = minutesLater(BASE, 20);
  const result = correctReport({
    openid: 'openid-a',
    report_id: created.report_id,
    level: 'available',
    now: correctedAt,
  });
  assert.strictEqual(result.ok, true);

  const mine = getMyReports('openid-a', minutesLater(BASE, 30));
  assert.strictEqual(mine.length, 1);
  assert.strictEqual(mine[0].report_id, created.report_id);
  assert.strictEqual(mine[0].level, 'available');
  assert.strictEqual(mine[0].note, '');
  assert.strictEqual(mine[0].updated_at, new Date(correctedAt).toISOString());
  assert.strictEqual(mine[0].created_at, new Date(BASE).toISOString());
});

test('非本人 openid 修正返回 not_owner 且记录不变', () => {
  const created = submitReport({
    openid: 'openid-a',
    building_id: 'lib',
    floor_id: 'lib-2',
    level: 'available',
    note: '原备注',
    now: BASE,
  });
  assert.strictEqual(created.ok, true);

  const result = correctReport({
    openid: 'openid-b',
    report_id: created.report_id,
    level: 'full',
    note: '篡改',
    now: minutesLater(BASE, 5),
  });

  assert.strictEqual(result.ok, false);
  assert.strictEqual(result.error, ERROR_NOT_OWNER);

  const stored = getReportById(created.report_id);
  assert.strictEqual(stored.level, 'available');
  assert.strictEqual(stored.note, '原备注');
  assert.strictEqual(stored.updated_at, null);
});

test('同一记录二次修正返回 already_corrected', () => {
  const created = submitReport({
    openid: 'openid-a',
    building_id: 'lib',
    floor_id: 'lib-3',
    level: 'available',
    now: BASE,
  });
  assert.strictEqual(created.ok, true);

  const first = correctReport({
    openid: 'openid-a',
    report_id: created.report_id,
    level: 'tight',
    now: minutesLater(BASE, 5),
  });
  assert.strictEqual(first.ok, true);

  const second = correctReport({
    openid: 'openid-a',
    report_id: created.report_id,
    level: 'full',
    now: minutesLater(BASE, 10),
  });
  assert.strictEqual(second.ok, false);
  assert.strictEqual(second.error, ERROR_ALREADY_CORRECTED);

  const stored = getReportById(created.report_id);
  assert.strictEqual(stored.level, 'tight');
  assert.strictEqual(stored.updated_at, new Date(minutesLater(BASE, 5)).toISOString());
});

test('非当天上报不可修正（already_corrected）', () => {
  const created = submitReport({
    openid: 'openid-a',
    building_id: 'lib',
    floor_id: 'lib-1',
    level: 'available',
    now: '2026-12-07T10:00:00.000Z',
  });
  assert.strictEqual(created.ok, true);

  const result = correctReport({
    openid: 'openid-a',
    report_id: created.report_id,
    level: 'full',
    now: '2026-12-08T10:00:00.000Z',
  });
  assert.strictEqual(result.ok, false);
  assert.strictEqual(result.error, ERROR_ALREADY_CORRECTED);
  assert.strictEqual(getReportById(created.report_id).updated_at, null);
});

test('修正入参非法或记录不存在时被拒', () => {
  const created = submitReport({
    openid: 'openid-a',
    building_id: 'lib',
    floor_id: 'lib-1',
    level: 'available',
    now: BASE,
  });
  assert.strictEqual(created.ok, true);

  assert.strictEqual(correctReport({}).ok, false);
  assert.strictEqual(
    correctReport({ openid: 'openid-a', report_id: created.report_id, level: 'unknown', now: BASE }).ok,
    false
  );
  assert.strictEqual(
    correctReport({ openid: 'openid-a', report_id: created.report_id, level: 'full', now: 'bad-time' }).ok,
    false
  );
  const missing = correctReport({
    openid: 'openid-a',
    report_id: 'rpt-not-exist',
    level: 'full',
    now: BASE,
  });
  assert.strictEqual(missing.ok, false);
  assert.strictEqual(missing.error, 'report_not_found');

  // 非法修正不改变原记录
  assert.strictEqual(getReportById(created.report_id).updated_at, null);
  assert.strictEqual(getReportById(created.report_id).level, 'available');
});
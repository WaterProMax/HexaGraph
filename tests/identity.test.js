'use strict';

const test = require('node:test');
const assert = require('node:assert');

const config = require('../src/config.js');
const identity = require('../src/identity.js');

const {
  checkCooldown,
  recordReport,
  getLastReportAt,
  getStoreSnapshot,
  resetStore,
  ERROR_COOLDOWN_ACTIVE,
} = identity;

const COOLDOWN = 30; // 分钟
const BASE = '2026-12-08T10:00:00.000Z';

function minutesLater(baseIso, minutes) {
  return new Date(Date.parse(baseIso) + minutes * 60 * 1000).toISOString();
}

test.beforeEach(() => {
  resetStore();
  config.resetConfig();
});

test('首次上报允许，且无历史记录', () => {
  const result = checkCooldown('openid-a', 'lib-1', BASE, COOLDOWN);
  assert.strictEqual(result.allowed, true);
  assert.strictEqual(result.last_report_at, null);
  assert.strictEqual(result.error, undefined);
});

test('冷却时间内重复上报被拒绝（cooldown_active）', () => {
  recordReport('openid-a', 'lib-1', BASE);

  const result = checkCooldown('openid-a', 'lib-1', minutesLater(BASE, 10), COOLDOWN);
  assert.strictEqual(result.allowed, false);
  assert.strictEqual(result.error, ERROR_COOLDOWN_ACTIVE);
  assert.strictEqual(result.last_report_at, new Date(BASE).toISOString());
});

test('冷却时间未满时被拒绝，达到冷却时间后允许', () => {
  recordReport('openid-a', 'lib-1', BASE);

  const justBefore = checkCooldown('openid-a', 'lib-1', minutesLater(BASE, COOLDOWN - 1), COOLDOWN);
  assert.strictEqual(justBefore.allowed, false);
  assert.strictEqual(justBefore.error, ERROR_COOLDOWN_ACTIVE);

  const atBoundary = checkCooldown('openid-a', 'lib-1', minutesLater(BASE, COOLDOWN), COOLDOWN);
  assert.strictEqual(atBoundary.allowed, true);
  assert.strictEqual(atBoundary.last_report_at, new Date(BASE).toISOString());

  const after = checkCooldown('openid-a', 'lib-1', minutesLater(BASE, COOLDOWN + 1), COOLDOWN);
  assert.strictEqual(after.allowed, true);
  assert.strictEqual(after.last_report_at, new Date(BASE).toISOString());
});

test('冷却时间取自配置模块，不硬编码', () => {
  const configured = config.getCooldownMinutes();
  assert.ok(Number.isInteger(configured) && configured > 0);

  recordReport('openid-a', 'lib-1', BASE);
  const inside = checkCooldown('openid-a', 'lib-1', minutesLater(BASE, configured - 1), configured);
  assert.strictEqual(inside.allowed, false);

  const outside = checkCooldown('openid-a', 'lib-1', minutesLater(BASE, configured + 1), configured);
  assert.strictEqual(outside.allowed, true);
});

test('不同 openid 互不影响', () => {
  recordReport('openid-a', 'lib-1', BASE);

  const other = checkCooldown('openid-b', 'lib-1', minutesLater(BASE, 1), COOLDOWN);
  assert.strictEqual(other.allowed, true);
  assert.strictEqual(other.last_report_at, null);

  const same = checkCooldown('openid-a', 'lib-1', minutesLater(BASE, 1), COOLDOWN);
  assert.strictEqual(same.allowed, false);
});

test('不同楼层互不影响', () => {
  recordReport('openid-a', 'lib-1', BASE);

  const otherFloor = checkCooldown('openid-a', 'lib-2', minutesLater(BASE, 1), COOLDOWN);
  assert.strictEqual(otherFloor.allowed, true);
  assert.strictEqual(otherFloor.last_report_at, null);

  const sameFloor = checkCooldown('openid-a', 'lib-1', minutesLater(BASE, 1), COOLDOWN);
  assert.strictEqual(sameFloor.allowed, false);
});

test('跨日后冷却自然失效', () => {
  recordReport('openid-a', 'lib-1', '2026-12-08T23:50:00.000Z');

  const sameDay = checkCooldown('openid-a', 'lib-1', '2026-12-08T23:55:00.000Z', COOLDOWN);
  assert.strictEqual(sameDay.allowed, false);

  const nextDay = checkCooldown('openid-a', 'lib-1', '2026-12-09T00:25:00.000Z', COOLDOWN);
  assert.strictEqual(nextDay.allowed, true);
  assert.strictEqual(nextDay.last_report_at, '2026-12-08T23:50:00.000Z');
});

test('recordReport 更新最近上报时间，冷却从最新一次上报重新计算', () => {
  recordReport('openid-a', 'lib-1', BASE);
  const second = minutesLater(BASE, COOLDOWN + 5);
  const recorded = recordReport('openid-a', 'lib-1', second);
  assert.strictEqual(recorded.ok, true);
  assert.strictEqual(getLastReportAt('openid-a', 'lib-1'), new Date(second).toISOString());

  const blocked = checkCooldown('openid-a', 'lib-1', minutesLater(second, 5), COOLDOWN);
  assert.strictEqual(blocked.allowed, false);
  assert.strictEqual(blocked.last_report_at, new Date(second).toISOString());

  const allowed = checkCooldown('openid-a', 'lib-1', minutesLater(second, COOLDOWN + 1), COOLDOWN);
  assert.strictEqual(allowed.allowed, true);
});

test('存储对象中不含 openid 与时间戳之外的字段', () => {
  recordReport('openid-a', 'lib-1', BASE);
  recordReport('openid-b', 'teach-a-2', BASE);

  const snapshot = getStoreSnapshot();
  assert.strictEqual(snapshot.length, 2);
  for (const entry of snapshot) {
    assert.deepStrictEqual(Object.keys(entry).sort(), ['floor_id', 'last_report_at', 'openid']);
    assert.strictEqual(typeof entry.openid, 'string');
    assert.strictEqual(typeof entry.floor_id, 'string');
    assert.strictEqual(typeof entry.last_report_at, 'string');
    assert.ok(!Number.isNaN(Date.parse(entry.last_report_at)));
  }

  // 不保存姓名、学号、手机号、位置等个人信息
  const serialized = JSON.stringify(snapshot);
  for (const forbidden of ['name', 'student', 'phone', 'location', 'latitude', 'longitude']) {
    assert.ok(!serialized.includes(forbidden), `存储中不应出现 ${forbidden}`);
  }
});

test('非法入参被拒绝', () => {
  assert.strictEqual(checkCooldown('', 'lib-1', BASE, COOLDOWN).allowed, false);
  assert.strictEqual(checkCooldown('openid-a', '', BASE, COOLDOWN).allowed, false);
  assert.strictEqual(checkCooldown('openid-a', 'lib-1', 'not-a-time', COOLDOWN).allowed, false);
  assert.strictEqual(checkCooldown('openid-a', 'lib-1', BASE, -1).allowed, false);
  assert.strictEqual(recordReport('', 'lib-1', BASE).ok, false);
  assert.strictEqual(recordReport('openid-a', 'lib-1', 'not-a-time').ok, false);
  assert.strictEqual(getStoreSnapshot().length, 0);
});
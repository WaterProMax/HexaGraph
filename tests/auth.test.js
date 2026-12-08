'use strict';

const test = require('node:test');
const assert = require('node:assert');

const config = require('../src/config.js');
const identity = require('../src/identity.js');
const auth = require('../src/auth.js');

const {
  resolveOpenid,
  assertCanReport,
  getLastReportAt,
  ERROR_IDENTITY_MISSING,
  ERROR_COOLDOWN_ACTIVE,
  MESSAGE_COOLDOWN_ACTIVE,
} = auth;

const COOLDOWN = 30; // 分钟
const BASE = '2026-12-08T10:00:00.000Z';

function minutesLater(baseIso, minutes) {
  return new Date(Date.parse(baseIso) + minutes * 60 * 1000).toISOString();
}

test.beforeEach(() => {
  identity.resetStore();
  config.resetConfig();
});

test('正常解析 openid', () => {
  assert.deepStrictEqual(resolveOpenid({ openid: 'openid-a' }), { ok: true, openid: 'openid-a' });
  assert.deepStrictEqual(resolveOpenid({ openId: 'openid-b' }), { ok: true, openid: 'openid-b' });
  assert.deepStrictEqual(resolveOpenid({ userInfo: { openid: 'openid-c' } }), {
    ok: true,
    openid: 'openid-c',
  });
  assert.deepStrictEqual(resolveOpenid({ data: { openid: 'openid-d' } }), {
    ok: true,
    openid: 'openid-d',
  });
  // 前后空白被裁剪
  assert.deepStrictEqual(resolveOpenid({ openid: '  openid-e  ' }), { ok: true, openid: 'openid-e' });
});

test('登录态缺失或 openid 为空时报身份缺失错误', () => {
  const cases = [
    undefined,
    null,
    {},
    { openid: '' },
    { openid: '   ' },
    { openid: null },
    { userInfo: {} },
    { data: { openid: '' } },
    'not-an-object',
  ];
  for (const ctx of cases) {
    const result = resolveOpenid(ctx);
    assert.strictEqual(result.ok, false, `应拒绝：${JSON.stringify(ctx)}`);
    assert.strictEqual(result.error, ERROR_IDENTITY_MISSING);
    assert.strictEqual(typeof result.message, 'string');
    assert.ok(result.message.length > 0);
  }
});

test('冷却时间内再次上报被拒绝，并提示稍后再报', () => {
  const resolved = resolveOpenid({ openid: 'openid-a' });
  assert.strictEqual(resolved.ok, true);

  identity.recordReport(resolved.openid, 'lib-1', BASE);

  const result = assertCanReport(resolved.openid, 'lib-1', minutesLater(BASE, 10), COOLDOWN);
  assert.strictEqual(result.allowed, false);
  assert.strictEqual(result.error, ERROR_COOLDOWN_ACTIVE);
  assert.strictEqual(result.message, '稍后再报');
  assert.strictEqual(result.message, MESSAGE_COOLDOWN_ACTIVE);
  assert.strictEqual(result.last_report_at, new Date(BASE).toISOString());
});

test('冷却时间外放行', () => {
  identity.recordReport('openid-a', 'lib-1', BASE);

  const justBefore = assertCanReport('openid-a', 'lib-1', minutesLater(BASE, COOLDOWN - 1), COOLDOWN);
  assert.strictEqual(justBefore.allowed, false);
  assert.strictEqual(justBefore.error, ERROR_COOLDOWN_ACTIVE);

  const atBoundary = assertCanReport('openid-a', 'lib-1', minutesLater(BASE, COOLDOWN), COOLDOWN);
  assert.strictEqual(atBoundary.allowed, true);
  assert.strictEqual(atBoundary.last_report_at, new Date(BASE).toISOString());
  assert.strictEqual(atBoundary.error, undefined);
  assert.strictEqual(atBoundary.message, undefined);

  const after = assertCanReport('openid-a', 'lib-1', minutesLater(BASE, COOLDOWN + 5), COOLDOWN);
  assert.strictEqual(after.allowed, true);
});

test('首次上报放行，last_report_at 为 null', () => {
  const result = assertCanReport('openid-new', 'lib-1', BASE, COOLDOWN);
  assert.strictEqual(result.allowed, true);
  assert.strictEqual(result.last_report_at, null);
});

test('冷却分钟数取自配置模块，不硬编码', () => {
  const configured = config.getCooldownMinutes();
  assert.ok(Number.isInteger(configured) && configured > 0);

  identity.recordReport('openid-a', 'lib-1', BASE);

  const inside = assertCanReport('openid-a', 'lib-1', minutesLater(BASE, configured - 1), configured);
  assert.strictEqual(inside.allowed, false);
  assert.strictEqual(inside.message, '稍后再报');

  const outside = assertCanReport('openid-a', 'lib-1', minutesLater(BASE, configured + 1), configured);
  assert.strictEqual(outside.allowed, true);
});

test('只读查询返回最近上报时间', () => {
  assert.strictEqual(getLastReportAt('openid-a', 'lib-1'), null);

  identity.recordReport('openid-a', 'lib-1', BASE);
  assert.strictEqual(getLastReportAt('openid-a', 'lib-1'), new Date(BASE).toISOString());

  const second = minutesLater(BASE, COOLDOWN + 5);
  identity.recordReport('openid-a', 'lib-1', second);
  assert.strictEqual(getLastReportAt('openid-a', 'lib-1'), new Date(second).toISOString());

  // 只读：查询不会改变存储
  const before = identity.getStoreSnapshot();
  getLastReportAt('openid-a', 'lib-1');
  assert.deepStrictEqual(identity.getStoreSnapshot(), before);

  // 其他楼层 / 其他用户无记录
  assert.strictEqual(getLastReportAt('openid-a', 'lib-2'), null);
  assert.strictEqual(getLastReportAt('openid-b', 'lib-1'), null);
});

test('openid 缺失时 assertCanReport 拒绝并给出身份缺失错误', () => {
  for (const openid of ['', '   ', null, undefined]) {
    const result = assertCanReport(openid, 'lib-1', BASE, COOLDOWN);
    assert.strictEqual(result.allowed, false);
    assert.strictEqual(result.error, ERROR_IDENTITY_MISSING);
  }
});

test('非法时间或楼层入参被拒绝', () => {
  const badTime = assertCanReport('openid-a', 'lib-1', 'not-a-time', COOLDOWN);
  assert.strictEqual(badTime.allowed, false);
  assert.strictEqual(badTime.error, 'invalid_input');

  const badFloor = assertCanReport('openid-a', '', BASE, COOLDOWN);
  assert.strictEqual(badFloor.allowed, false);
  assert.strictEqual(badFloor.error, 'invalid_input');
});
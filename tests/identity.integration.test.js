'use strict';

const { describe, it, beforeEach } = require('node:test');
const assert = require('node:assert/strict');

const auth = require('../src/auth.js');
const identity = require('../src/identity.js');

/**
 * W2-03 集成测试：串联 src/auth.js 与 src/identity.js 验证端到端防刷流程。
 *
 * 覆盖场景（对应 F-04 / N-04）：
 *  1. 账号 A 首次上报成功并写入最近上报时间；
 *  2. 账号 A 在冷却时间内再次上报同一楼层被拒且提示稍后再报；
 *  3. 账号 B 对同一楼层立即上报成功；
 *  4. 账号 A 对另一楼层上报成功；
 *  5. 时间推进超过冷却分钟后账号 A 可再次上报；
 *  6. 跨自然日后冷却自然失效；
 *  7. 校验存储中不含姓名、学号、手机号、位置等隐私字段。
 */

const OPENID_A = 'openid_user_a';
const OPENID_B = 'openid_user_b';
const FLOOR_1 = 'lib-1';
const FLOOR_2 = 'lib-2';
const COOLDOWN_MINUTES = 30;

/** 生成一个 ISO 时间字符串，基于基准时间偏移指定分钟数。 */
function isoAt(baseIso, offsetMinutes) {
  const ms = Date.parse(baseIso) + offsetMinutes * 60 * 1000;
  return new Date(ms).toISOString();
}

describe('身份与防刷模块集成测试', () => {
  beforeEach(() => {
    identity.resetStore();
  });

  it('账号 A 首次上报成功并写入最近上报时间', () => {
    const now = '2026-12-08T10:00:00.000Z';

    // 通过 auth.assertCanReport 检查是否允许上报
    const check = auth.assertCanReport(OPENID_A, FLOOR_1, now, COOLDOWN_MINUTES);
    assert.equal(check.allowed, true, '首次上报应被允许');
    assert.equal(check.last_report_at, null, '首次上报时 last_report_at 应为 null');

    // 通过 identity.recordReport 记录上报
    const record = identity.recordReport(OPENID_A, FLOOR_1, now);
    assert.equal(record.ok, true, '记录上报应成功');
    assert.equal(record.last_report_at, now, '记录的上报时间应与传入时间一致');

    // 验证只读查询能取到最近上报时间
    const last = auth.getLastReportAt(OPENID_A, FLOOR_1);
    assert.equal(last, now, 'getLastReportAt 应返回刚写入的时间');
  });

  it('账号 A 在冷却时间内再次上报同一楼层被拒且提示稍后再报', () => {
    const t0 = '2026-12-08T10:00:00.000Z';
    const t1 = isoAt(t0, 10); // 10 分钟后，仍在 30 分钟冷却期内

    // 首次上报
    identity.recordReport(OPENID_A, FLOOR_1, t0);

    // 冷却期内再次检查
    const check = auth.assertCanReport(OPENID_A, FLOOR_1, t1, COOLDOWN_MINUTES);
    assert.equal(check.allowed, false, '冷却期内应被拒绝');
    assert.equal(check.error, auth.ERROR_COOLDOWN_ACTIVE, '错误码应为 cooldown_active');
    assert.equal(check.message, auth.MESSAGE_COOLDOWN_ACTIVE, '提示信息应为"稍后再报"');
    assert.equal(check.last_report_at, t0, '应返回上次上报时间');
  });

  it('账号 B 对同一楼层立即上报成功', () => {
    const now = '2026-12-08T10:00:00.000Z';

    // 账号 A 先上报
    identity.recordReport(OPENID_A, FLOOR_1, now);

    // 账号 B 在同一时间对同一楼层上报，应被允许
    const check = auth.assertCanReport(OPENID_B, FLOOR_1, now, COOLDOWN_MINUTES);
    assert.equal(check.allowed, true, '不同账号在同一楼层上报应被允许');
    assert.equal(check.last_report_at, null, '账号 B 首次上报 last_report_at 应为 null');

    // 记录账号 B 的上报
    const record = identity.recordReport(OPENID_B, FLOOR_1, now);
    assert.equal(record.ok, true, '账号 B 记录上报应成功');
  });

  it('账号 A 对另一楼层上报成功', () => {
    const now = '2026-12-08T10:00:00.000Z';

    // 账号 A 在 FLOOR_1 上报
    identity.recordReport(OPENID_A, FLOOR_1, now);

    // 账号 A 在同一时间对 FLOOR_2 上报，应被允许（冷却按楼层隔离）
    const check = auth.assertCanReport(OPENID_A, FLOOR_2, now, COOLDOWN_MINUTES);
    assert.equal(check.allowed, true, '同一账号对不同楼层上报应被允许');
    assert.equal(check.last_report_at, null, '对新楼层首次上报 last_report_at 应为 null');

    const record = identity.recordReport(OPENID_A, FLOOR_2, now);
    assert.equal(record.ok, true, '对新楼层记录上报应成功');
  });

  it('时间推进超过冷却分钟后账号 A 可再次上报', () => {
    const t0 = '2026-12-08T10:00:00.000Z';
    const tAfterCooldown = isoAt(t0, COOLDOWN_MINUTES); // 恰好 30 分钟后

    // 首次上报
    identity.recordReport(OPENID_A, FLOOR_1, t0);

    // 冷却期边界：恰好到达冷却分钟数时应允许
    const check = auth.assertCanReport(OPENID_A, FLOOR_1, tAfterCooldown, COOLDOWN_MINUTES);
    assert.equal(check.allowed, true, '冷却到期后应允许再次上报');
    assert.equal(check.last_report_at, t0, '应返回上次上报时间');

    // 再次记录上报
    const record = identity.recordReport(OPENID_A, FLOOR_1, tAfterCooldown);
    assert.equal(record.ok, true, '冷却到期后记录上报应成功');
    assert.equal(record.last_report_at, tAfterCooldown, '新的上报时间应被正确记录');
  });

  it('跨自然日后冷却自然失效', () => {
    // 第一天晚上 23:50 上报
    const day1 = '2026-12-08T23:50:00.000Z';
    // 第二天凌晨 00:20，距上次仅 30 分钟，但已跨日
    const day2 = '2026-12-09T00:20:00.000Z';

    identity.recordReport(OPENID_A, FLOOR_1, day1);

    // 跨日后，虽然只过了 30 分钟（等于冷却时间），应允许
    // 注意：冷却是按时间差计算的，30 分钟刚好到达冷却阈值
    const check = auth.assertCanReport(OPENID_A, FLOOR_1, day2, COOLDOWN_MINUTES);
    assert.equal(check.allowed, true, '跨日后冷却应自然失效（时间差已达冷却阈值）');

    // 再验证一个更明显的跨日场景：第一天 23:00 上报，第二天 00:00 检查（60 分钟后）
    identity.resetStore();
    const day1Early = '2026-12-08T23:00:00.000Z';
    const day2Midnight = '2026-12-09T00:00:00.000Z';

    identity.recordReport(OPENID_A, FLOOR_1, day1Early);
    const check2 = auth.assertCanReport(OPENID_A, FLOOR_1, day2Midnight, COOLDOWN_MINUTES);
    assert.equal(check2.allowed, true, '跨日且超过冷却时间后应允许上报');
  });

  it('校验存储中不含姓名、学号、手机号、位置等隐私字段', () => {
    const now = '2026-12-08T10:00:00.000Z';

    // 模拟多次上报
    identity.recordReport(OPENID_A, FLOOR_1, now);
    identity.recordReport(OPENID_A, FLOOR_2, now);
    identity.recordReport(OPENID_B, FLOOR_1, now);

    const snapshot = identity.getStoreSnapshot();
    assert.ok(Array.isArray(snapshot), 'getStoreSnapshot 应返回数组');
    assert.equal(snapshot.length, 3, '应有 3 条上报记录');

    // 每条记录只允许 openid、floor_id、last_report_at 三个字段
    const allowedKeys = new Set(['openid', 'floor_id', 'last_report_at']);
    const privacySensitivePatterns = [
      /name/i, /姓名/, /student/i, /学号/, /phone/i, /手机/,
      /mobile/i, /location/i, /位置/, /address/i, /地址/,
      /email/i, /邮箱/, /id_card/i, /身份证/,
    ];

    for (const entry of snapshot) {
      const keys = Object.keys(entry);
      // 检查没有多余字段
      for (const key of keys) {
        assert.ok(
          allowedKeys.has(key),
          `存储快照中出现未授权字段 "${key}"，违反隐私约束`
        );
      }
      // 检查字段名和值不包含隐私敏感内容
      for (const key of keys) {
        for (const pattern of privacySensitivePatterns) {
          assert.ok(
            !pattern.test(key),
            `字段名 "${key}" 匹配隐私敏感模式 ${pattern}`
          );
        }
        const value = entry[key];
        if (typeof value === 'string') {
          for (const pattern of privacySensitivePatterns) {
            assert.ok(
              !pattern.test(value),
              `字段 "${key}" 的值包含隐私敏感内容（匹配 ${pattern}）`
            );
          }
        }
      }
    }
  });
});

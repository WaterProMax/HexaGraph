'use strict';

const { describe, it, beforeEach } = require('node:test');
const assert = require('node:assert/strict');

const config = require('../src/config.js');
const validate = require('../src/validate.js');
const identity = require('../src/identity.js');
const reports = require('../src/reports.js');

/**
 * W3-03 集成测试：串联 M1 配置校验（src/config.js + src/validate.js）、
 * M2 冷却判定（src/identity.js）与 M3 上报/查询/修正（src/reports.js）。
 *
 * 覆盖场景：
 *  1. 上报成功后本人当天记录可查到该条（F-02）；
 *  2. 换账号同楼层可上报成功、同账号冷却期内被拒（F-04）；
 *  3. 修正后记录档位与 updated_at 同步变化（F-07）；
 *  4. 非法楼栋楼层在任何入口均被拒绝（F-05）。
 */

const OPENID_A = 'openid_user_a';
const OPENID_B = 'openid_user_b';
const BASE = '2026-12-08T10:00:00.000Z';

/** 基于基准时间偏移指定分钟数，返回 ISO 字符串。 */
function isoAt(baseIso, offsetMinutes) {
  return new Date(Date.parse(baseIso) + offsetMinutes * 60 * 1000).toISOString();
}

/** 取配置中第一个合法楼栋及其第一个楼层，避免硬编码清单内容。 */
function firstValidTarget() {
  const buildings = config.getBuildings();
  assert.ok(Array.isArray(buildings) && buildings.length > 0, '配置应至少包含一个楼栋');
  const building = buildings[0];
  const floors = config.getFloors(building.building_id);
  assert.ok(Array.isArray(floors) && floors.length > 0, '楼栋应至少包含一个楼层');
  return { building_id: building.building_id, floor_id: floors[0].floor_id };
}

describe('上报与纠错模块集成测试', () => {
  beforeEach(() => {
    reports.resetStore();
    identity.resetStore();
    config.resetConfig();
  });

  it('上报成功后本人当天记录可查到该条（F-02）', () => {
    const target = firstValidTarget();

    const created = reports.submitReport({
      openid: OPENID_A,
      building_id: target.building_id,
      floor_id: target.floor_id,
      level: 'available',
      note: '靠窗有空位',
      now: BASE,
    });

    assert.equal(created.ok, true, '合法上报应成功');
    assert.equal(typeof created.report_id, 'string');
    assert.ok(created.report_id.length > 0, 'report_id 不应为空');
    assert.equal(created.created_at, new Date(BASE).toISOString());

    // 本人当天查询应能看到该条记录
    const mine = reports.getMyReports(OPENID_A, isoAt(BASE, 5));
    assert.equal(mine.length, 1, '本人当天应查到 1 条记录');
    const found = mine[0];
    assert.equal(found.report_id, created.report_id);
    assert.equal(found.openid, OPENID_A);
    assert.equal(found.building_id, target.building_id);
    assert.equal(found.floor_id, target.floor_id);
    assert.equal(found.level, 'available');
    assert.equal(found.note, '靠窗有空位');
    assert.equal(found.created_at, new Date(BASE).toISOString());
    assert.equal(found.updated_at, null, '未修正时 updated_at 应为空');

    // 其他账号查不到该条
    assert.deepEqual(reports.getMyReports(OPENID_B, isoAt(BASE, 5)), []);

    // 按 id 也能取到同一条
    const byId = reports.getReportById(created.report_id);
    assert.ok(byId);
    assert.equal(byId.report_id, created.report_id);
  });

  it('换账号同楼层可上报成功，同账号冷却期内被拒（F-04）', () => {
    const target = firstValidTarget();
    const cooldownMinutes = config.getCooldownMinutes();
    assert.ok(Number.isInteger(cooldownMinutes) && cooldownMinutes > 0, '冷却时间应为正整数');

    const first = reports.submitReport({
      openid: OPENID_A,
      building_id: target.building_id,
      floor_id: target.floor_id,
      level: 'available',
      now: BASE,
    });
    assert.equal(first.ok, true, '账号 A 首次上报应成功');

    // 同账号在冷却期内重复上报同一楼层被拒
    const withinCooldown = isoAt(BASE, Math.max(1, Math.floor(cooldownMinutes / 2)));
    const rejected = reports.submitReport({
      openid: OPENID_A,
      building_id: target.building_id,
      floor_id: target.floor_id,
      level: 'full',
      now: withinCooldown,
    });
    assert.equal(rejected.ok, false, '冷却期内同账号重复上报应被拒');
    assert.equal(rejected.error, reports.ERROR_COOLDOWN_ACTIVE);
    assert.equal(rejected.message, '稍后再报');

    // 换账号对同一楼层立即上报成功
    const other = reports.submitReport({
      openid: OPENID_B,
      building_id: target.building_id,
      floor_id: target.floor_id,
      level: 'tight',
      now: withinCooldown,
    });
    assert.equal(other.ok, true, '换账号对同一楼层上报应成功');
    assert.notEqual(other.report_id, first.report_id);

    // 两个账号各自只看到自己的记录
    const mineA = reports.getMyReports(OPENID_A, withinCooldown);
    const mineB = reports.getMyReports(OPENID_B, withinCooldown);
    assert.equal(mineA.length, 1);
    assert.equal(mineA[0].report_id, first.report_id);
    assert.equal(mineB.length, 1);
    assert.equal(mineB[0].report_id, other.report_id);

    // 冷却到期后同账号可再次上报同一楼层
    const afterCooldown = isoAt(BASE, cooldownMinutes);
    const again = reports.submitReport({
      openid: OPENID_A,
      building_id: target.building_id,
      floor_id: target.floor_id,
      level: 'full',
      now: afterCooldown,
    });
    assert.equal(again.ok, true, '冷却到期后同账号应可再次上报');
    assert.equal(reports.getMyReports(OPENID_A, afterCooldown).length, 2);
  });

  it('修正后记录档位与 updated_at 同步变化（F-07）', () => {
    const target = firstValidTarget();

    const created = reports.submitReport({
      openid: OPENID_A,
      building_id: target.building_id,
      floor_id: target.floor_id,
      level: 'available',
      note: '有空位',
      now: BASE,
    });
    assert.equal(created.ok, true);

    const correctedAt = isoAt(BASE, 10);
    const corrected = reports.correctReport({
      openid: OPENID_A,
      report_id: created.report_id,
      level: 'full',
      note: '已坐满',
      now: correctedAt,
    });

    assert.equal(corrected.ok, true, '本人当天修正应成功');
    assert.equal(corrected.report_id, created.report_id);
    assert.equal(corrected.created_at, new Date(BASE).toISOString(), 'created_at 不应变化');
    assert.equal(corrected.updated_at, new Date(correctedAt).toISOString());

    // 查询入口同步反映修正结果
    const mine = reports.getMyReports(OPENID_A, isoAt(BASE, 15));
    assert.equal(mine.length, 1, '修正不应新增记录');
    assert.equal(mine[0].report_id, created.report_id);
    assert.equal(mine[0].level, 'full', '档位应同步更新');
    assert.equal(mine[0].note, '已坐满');
    assert.equal(mine[0].updated_at, new Date(correctedAt).toISOString());
    assert.equal(mine[0].created_at, new Date(BASE).toISOString());

    // 按 id 读取同样反映修正结果
    const byId = reports.getReportById(created.report_id);
    assert.equal(byId.level, 'full');
    assert.equal(byId.updated_at, new Date(correctedAt).toISOString());

    // 非本人不可修正
    const notOwner = reports.correctReport({
      openid: OPENID_B,
      report_id: created.report_id,
      level: 'available',
      now: isoAt(BASE, 20),
    });
    assert.equal(notOwner.ok, false);
    assert.equal(notOwner.error, reports.ERROR_NOT_OWNER);
    assert.equal(reports.getReportById(created.report_id).level, 'full', '非本人修正不应改变记录');

    // 同一记录二次修正被拒
    const twice = reports.correctReport({
      openid: OPENID_A,
      report_id: created.report_id,
      level: 'available',
      now: isoAt(BASE, 25),
    });
    assert.equal(twice.ok, false);
    assert.equal(twice.error, reports.ERROR_ALREADY_CORRECTED);
    assert.equal(reports.getReportById(created.report_id).level, 'full');
  });

  it('非法楼栋楼层在任何入口均被拒绝（F-05）', () => {
    const target = firstValidTarget();
    const unknownBuilding = 'no-such-building';
    const unknownFloor = 'no-such-floor';

    // 入口 1：M1 校验函数本身
    assert.equal(validate.validateBuildingFloor(unknownBuilding, target.floor_id).valid, false);
    assert.equal(
      validate.validateBuildingFloor(unknownBuilding, target.floor_id).error,
      validate.ERROR_BUILDING_NOT_FOUND
    );
    assert.equal(validate.validateBuildingFloor(target.building_id, unknownFloor).valid, false);
    assert.equal(
      validate.validateBuildingFloor(target.building_id, unknownFloor).error,
      validate.ERROR_INVALID_FLOOR
    );

    // 入口 2：上报入口
    const badBuilding = reports.submitReport({
      openid: OPENID_A,
      building_id: unknownBuilding,
      floor_id: target.floor_id,
      level: 'available',
      now: BASE,
    });
    assert.equal(badBuilding.ok, false, '未知楼栋上报应被拒');
    assert.ok(
      [reports.ERROR_BUILDING_NOT_FOUND, reports.ERROR_INVALID_FLOOR].includes(badBuilding.error),
      `未知楼栋错误码应为 building_not_found 或 invalid_floor，实际 ${badBuilding.error}`
    );

    const badFloor = reports.submitReport({
      openid: OPENID_A,
      building_id: target.building_id,
      floor_id: unknownFloor,
      level: 'available',
      now: BASE,
    });
    assert.equal(badFloor.ok, false, '清单外楼层上报应被拒');
    assert.equal(badFloor.error, reports.ERROR_INVALID_FLOOR);

    // 楼层不属于所给楼栋同样被拒
    const buildings = config.getBuildings();
    if (buildings.length > 1) {
      const otherFloors = config.getFloors(buildings[1].building_id);
      const crossFloor = reports.submitReport({
        openid: OPENID_A,
        building_id: target.building_id,
        floor_id: otherFloors[0].floor_id,
        level: 'available',
        now: BASE,
      });
      assert.equal(crossFloor.ok, false, '楼层不属于所给楼栋应被拒');
      assert.equal(crossFloor.error, reports.ERROR_INVALID_FLOOR);
    }

    // 非法请求不入库、不产生本人记录、也不写入冷却状态
    assert.equal(reports.getStoreSnapshot().length, 0, '非法请求不应入库');
    assert.deepEqual(reports.getMyReports(OPENID_A, BASE), []);
    assert.deepEqual(identity.getStoreSnapshot(), [], '非法请求不应写入冷却状态');

    // 非法请求之后，合法上报仍可正常进行（未被冷却误伤）
    const ok = reports.submitReport({
      openid: OPENID_A,
      building_id: target.building_id,
      floor_id: target.floor_id,
      level: 'available',
      now: BASE,
    });
    assert.equal(ok.ok, true, '非法请求不应影响后续合法上报');
    assert.equal(reports.getMyReports(OPENID_A, BASE).length, 1);
  });

  it('上报-查询-修正链路闭环：多账号多楼层互不干扰', () => {
    const buildings = config.getBuildings();
    const buildingA = buildings[0];
    const floorsA = config.getFloors(buildingA.building_id);
    assert.ok(floorsA.length >= 2, '首个楼栋应至少有两个楼层以覆盖多楼层场景');

    const t0 = BASE;
    const t1 = isoAt(BASE, 1);

    const a1 = reports.submitReport({
      openid: OPENID_A,
      building_id: buildingA.building_id,
      floor_id: floorsA[0].floor_id,
      level: 'available',
      now: t0,
    });
    const a2 = reports.submitReport({
      openid: OPENID_A,
      building_id: buildingA.building_id,
      floor_id: floorsA[1].floor_id,
      level: 'tight',
      now: t1,
    });
    const b1 = reports.submitReport({
      openid: OPENID_B,
      building_id: buildingA.building_id,
      floor_id: floorsA[0].floor_id,
      level: 'full',
      now: t1,
    });
    assert.equal(a1.ok, true);
    assert.equal(a2.ok, true, '同账号不同楼层不受冷却限制');
    assert.equal(b1.ok, true, '不同账号同楼层不受冷却限制');

    const mineA = reports.getMyReports(OPENID_A, isoAt(BASE, 2));
    assert.deepEqual(
      mineA.map((item) => item.report_id),
      [a1.report_id, a2.report_id],
      '本人记录应按上报时间升序返回'
    );

    // 修正其中一条，另一条不受影响
    const correctedAt = isoAt(BASE, 3);
    const corrected = reports.correctReport({
      openid: OPENID_A,
      report_id: a2.report_id,
      level: 'full',
      now: correctedAt,
    });
    assert.equal(corrected.ok, true);

    const afterCorrect = reports.getMyReports(OPENID_A, isoAt(BASE, 4));
    const first = afterCorrect.find((item) => item.report_id === a1.report_id);
    const second = afterCorrect.find((item) => item.report_id === a2.report_id);
    assert.equal(first.level, 'available');
    assert.equal(first.updated_at, null);
    assert.equal(second.level, 'full');
    assert.equal(second.updated_at, new Date(correctedAt).toISOString());

    // 账号 B 的记录不受账号 A 修正影响
    const mineB = reports.getMyReports(OPENID_B, isoAt(BASE, 4));
    assert.equal(mineB.length, 1);
    assert.equal(mineB[0].report_id, b1.report_id);
    assert.equal(mineB[0].level, 'full');
    assert.equal(mineB[0].updated_at, null);
  });
});
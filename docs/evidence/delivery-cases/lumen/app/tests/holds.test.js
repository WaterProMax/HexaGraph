'use strict';

/**
 * T-11 选座与锁定测试（F2 / M2 / C3 / C4）。
 *
 * 全部在临时数据目录下运行，不触碰项目 data/。
 * 覆盖：1–4 座、反选（释放后可重选）、重复/越界/超限/空值拒绝、
 * 按座号重新计价、冲突 409 且不占用任何部分座位、释放、到期惰性失效。
 *
 * 注意：lib/holds.js 的 createHold / releaseHold / getHold / writeHolds
 * 均通过 serializedWrite 返回 Promise，因此所有调用都必须 await。
 */

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const holds = require('../lib/holds');
const shows = require('../lib/shows');
const seed = require('../lib/seed');

const DEFAULT_SHOW = seed.defaultShowId();

function makeDataDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'holds-test-'));
}

function withDataDir(fn) {
  return async () => {
    const dataDir = makeDataDir();
    const options = { dataDir };
    try {
      await fn(options);
    } finally {
      fs.rmSync(dataDir, { recursive: true, force: true });
    }
  };
}

function seatStatus(options, showId, label) {
  const seats = shows.readSeats(options);
  const seat = seats.find((s) => s.showId === showId && s.label === label);
  assert.ok(seat, `座位 ${label} 应存在`);
  return seat.status;
}

function seatPrice(options, showId, label) {
  const seats = shows.readSeats(options);
  const seat = seats.find((s) => s.showId === showId && s.label === label);
  assert.ok(seat, `座位 ${label} 应存在`);
  return Number(seat.price);
}

async function expectStatus(fn, statusCode) {
  let error;
  try {
    await fn();
  } catch (err) {
    error = err;
  }
  assert.ok(error, `应抛出 ${statusCode} 错误`);
  assert.equal(error.statusCode, statusCode, `错误状态码应为 ${statusCode}，实际 ${error.statusCode}`);
  return error;
}

test('一次锁定 1–4 座并按座号重新计价', withDataDir(async (options) => {
  const one = await holds.createHold({ showId: DEFAULT_SHOW, name: '小明', seats: ['B2'] }, options);
  assert.equal(typeof one.holdId, 'string');
  assert.ok(one.holdId.length > 0);
  assert.equal(one.amount, seatPrice(options, DEFAULT_SHOW, 'B2'), '金额应按座位票价计算');
  assert.equal(seatStatus(options, DEFAULT_SHOW, 'B2'), 'held');

  const labels = ['C1', 'C2', 'D1', 'A2'];
  const four = await holds.createHold(
    { showId: DEFAULT_SHOW, name: '小红', seats: labels },
    options
  );
  const expected = labels.reduce((sum, label) => sum + seatPrice(options, DEFAULT_SHOW, label), 0);
  assert.equal(four.amount, expected, '金额应按座号重新计价');
  for (const label of labels) {
    assert.equal(seatStatus(options, DEFAULT_SHOW, label), 'held');
  }
}));

test('返回随机凭据与绝对到期时间（180 秒）', withDataDir(async (options) => {
  const before = Date.now();
  const a = await holds.createHold({ showId: DEFAULT_SHOW, name: '甲', seats: ['E1'] }, options);
  const b = await holds.createHold({ showId: DEFAULT_SHOW, name: '乙', seats: ['E2'] }, options);
  assert.notEqual(a.holdId, b.holdId, '凭据应随机且互不相同');

  const expires = Date.parse(a.expiresAt);
  assert.ok(Number.isFinite(expires), 'expiresAt 应为可解析的绝对时间');
  const delta = expires - before;
  assert.ok(delta >= 179000 && delta <= 181000, `到期时间应约为 180 秒后，实际 ${delta}ms`);
}));

test('昵称去首尾空格后 1–20 字', withDataDir(async (options) => {
  const ok = await holds.createHold({ showId: DEFAULT_SHOW, name: '  阿花  ', seats: ['F1'] }, options);
  assert.equal(ok.name, '阿花');

  await expectStatus(
    () => holds.createHold({ showId: DEFAULT_SHOW, name: '   ', seats: ['F2'] }, options),
    400
  );
  await expectStatus(
    () => holds.createHold({ showId: DEFAULT_SHOW, name: '', seats: ['F2'] }, options),
    400
  );
  await expectStatus(
    () => holds.createHold({ showId: DEFAULT_SHOW, name: 'x'.repeat(21), seats: ['F2'] }, options),
    400
  );
  const twenty = await holds.createHold(
    { showId: DEFAULT_SHOW, name: ` ${'y'.repeat(20)} `, seats: ['F2'] },
    options
  );
  assert.equal(twenty.name.length, 20);
  assert.equal(seatStatus(options, DEFAULT_SHOW, 'F2'), 'held');
}));

test('拒绝重复、越界、超限与空值座号', withDataDir(async (options) => {
  await expectStatus(
    () => holds.createHold({ showId: DEFAULT_SHOW, name: '甲', seats: ['B3', 'B3'] }, options),
    400
  );
  await expectStatus(
    () => holds.createHold({ showId: DEFAULT_SHOW, name: '甲', seats: ['G1'] }, options),
    400
  );
  await expectStatus(
    () => holds.createHold({ showId: DEFAULT_SHOW, name: '甲', seats: ['A9'] }, options),
    400
  );
  await expectStatus(
    () => holds.createHold({ showId: DEFAULT_SHOW, name: '甲', seats: ['A1', 'A2', 'A3', 'A4', 'A5'] }, options),
    400
  );
  await expectStatus(
    () => holds.createHold({ showId: DEFAULT_SHOW, name: '甲', seats: [] }, options),
    400
  );
  await expectStatus(
    () => holds.createHold({ showId: DEFAULT_SHOW, name: '甲', seats: [null] }, options),
    400
  );
  await expectStatus(
    () => holds.createHold({ showId: DEFAULT_SHOW, name: '甲', seats: [''] }, options),
    400
  );
  await expectStatus(
    () => holds.createHold({ showId: DEFAULT_SHOW, name: '甲', seats: 'B3' }, options),
    400
  );

  // 被拒绝的请求不得占用任何座位
  for (const label of ['B3', 'A2', 'A3', 'A4', 'A5']) {
    assert.equal(seatStatus(options, DEFAULT_SHOW, label), 'free', `${label} 应保持空闲`);
  }
}));

test('已售座位返回 409 且不占用任何部分座位', withDataDir(async (options) => {
  // 默认场 A1 已售
  assert.equal(seatStatus(options, DEFAULT_SHOW, 'A1'), 'sold');
  await expectStatus(
    () => holds.createHold({ showId: DEFAULT_SHOW, name: '甲', seats: ['B1', 'A1'] }, options),
    409
  );
  assert.equal(seatStatus(options, DEFAULT_SHOW, 'B1'), 'free', '冲突时不得占用 B1');
  assert.equal(holds.readHolds(options).length, 0, '冲突时不得写入任何锁定');
}));

test('他人锁定座位返回 409，且原锁定不受影响', withDataDir(async (options) => {
  const first = await holds.createHold({ showId: DEFAULT_SHOW, name: '甲', seats: ['C3', 'C4'] }, options);
  await expectStatus(
    () => holds.createHold({ showId: DEFAULT_SHOW, name: '乙', seats: ['C5', 'C3'] }, options),
    409
  );
  assert.equal(seatStatus(options, DEFAULT_SHOW, 'C5'), 'free', '冲突时不得占用 C5');
  assert.equal(seatStatus(options, DEFAULT_SHOW, 'C3'), 'held');
  assert.equal(seatStatus(options, DEFAULT_SHOW, 'C4'), 'held');

  const stored = holds.readHolds(options);
  assert.equal(stored.length, 1);
  assert.equal(stored[0].id, first.holdId);
}));

test('释放后座位恢复空闲，可反选重选', withDataDir(async (options) => {
  const hold = await holds.createHold({ showId: DEFAULT_SHOW, name: '甲', seats: ['D2', 'D3'] }, options);
  assert.equal(seatStatus(options, DEFAULT_SHOW, 'D2'), 'held');

  const result = await holds.releaseHold(hold.holdId, options);
  assert.equal(result.released, true);
  assert.equal(seatStatus(options, DEFAULT_SHOW, 'D2'), 'free');
  assert.equal(seatStatus(options, DEFAULT_SHOW, 'D3'), 'free');

  // 反选：释放后可再次选中同一座位
  const again = await holds.createHold({ showId: DEFAULT_SHOW, name: '乙', seats: ['D2'] }, options);
  assert.equal(seatStatus(options, DEFAULT_SHOW, 'D2'), 'held');
  assert.notEqual(again.holdId, hold.holdId);
}));

test('释放未知凭据返回 404，空凭据返回 400', withDataDir(async (options) => {
  await expectStatus(() => holds.releaseHold('no-such-hold', options), 404);
  await expectStatus(() => holds.releaseHold('', options), 400);
}));

test('到期后即使无人刷新，也在下一次读写时失效', withDataDir(async (options) => {
  const hold = await holds.createHold({ showId: DEFAULT_SHOW, name: '甲', seats: ['E5'] }, options);
  assert.equal(seatStatus(options, DEFAULT_SHOW, 'E5'), 'held');

  // 直接把到期时间改到过去，模拟 180 秒后无人刷新
  const stored = holds.readHolds(options);
  stored[0].expiresAt = new Date(Date.now() - 1000).toISOString();
  await holds.writeHolds(stored, options);

  // 下一次读：座位图应恢复 free，锁定应被清理
  assert.equal(await holds.getHold(hold.holdId, options), null);
  assert.equal(seatStatus(options, DEFAULT_SHOW, 'E5'), 'free');

  // 到期座位可被他人重新锁定
  const next = await holds.createHold({ showId: DEFAULT_SHOW, name: '乙', seats: ['E5'] }, options);
  assert.equal(seatStatus(options, DEFAULT_SHOW, 'E5'), 'held');
  assert.notEqual(next.holdId, hold.holdId);
}));

test('到期锁定在创建新锁定时被惰性清理，不阻塞座位', withDataDir(async (options) => {
  const hold = await holds.createHold({ showId: DEFAULT_SHOW, name: '甲', seats: ['F6'] }, options);
  const stored = holds.readHolds(options);
  stored[0].expiresAt = new Date(Date.now() - 5000).toISOString();
  await holds.writeHolds(stored, options);

  const next = await holds.createHold({ showId: DEFAULT_SHOW, name: '乙', seats: ['F6'] }, options);
  assert.equal(seatStatus(options, DEFAULT_SHOW, 'F6'), 'held');
  const active = holds.readHolds(options);
  assert.equal(active.length, 1, '过期锁定应被清理');
  assert.equal(active[0].id, next.holdId);
  assert.notEqual(active[0].id, hold.holdId);
}));

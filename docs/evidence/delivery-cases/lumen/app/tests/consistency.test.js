'use strict';

/**
 * T-03 并发一致性测试（F5 / M5 / C8）。
 *
 * 使用临时数据目录（options.dataDir）与可控时钟（lib/clock.js）验证：
 * - 并发抢同一座只有一笔成功（Promise.allSettled 两次 holds.createHold，
 *   一 fulfilled 一 rejected 且 statusCode 409，座位/锁定只一份）
 * - 锁定超时后失效（越过 180 秒后可再次抢到）
 * - 旧单重复退票不释放新订单座位（再次退旧单抛 409，新单座位保持 sold）
 * - C8 可控时钟 now / setNow / advance / reset / withClock 语义
 * - C8 serializedWrite 对纯任务的串行与失败不阻塞语义
 *
 * 注意：serializedWrite 与 holds.createHold 共用 lib/clock.js 的同一串行队列，
 * 因此不得把 holds.createHold 嵌套在 serializedWrite 内（会死锁挂起）。
 */

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const clock = require('../lib/clock');
const consistency = require('../lib/consistency');
const holds = require('../lib/holds');
const orders = require('../lib/orders');
const wallet = require('../lib/wallet');
const shows = require('../lib/shows');
const seed = require('../lib/seed');

const HOLD_TTL_MS = 180 * 1000;

function makeTempDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'hexagraph-consistency-'));
}

/**
 * 在临时数据目录 + 固定可控时钟下运行异步用例，结束后清理并恢复真实时钟。
 */
async function withTempData(fn) {
  const dataDir = makeTempDir();
  const options = { dataDir };
  clock.setNow('2026-01-01T10:00:00.000Z');
  try {
    return await fn(options, dataDir);
  } finally {
    clock.reset();
    fs.rmSync(dataDir, { recursive: true, force: true });
  }
}

function readSeatsFile(dataDir) {
  return JSON.parse(fs.readFileSync(path.join(dataDir, 'seats.json'), 'utf8'));
}

function readHoldsFile(dataDir) {
  const file = path.join(dataDir, 'holds.json');
  if (!fs.existsSync(file)) return [];
  return JSON.parse(fs.readFileSync(file, 'utf8'));
}

function seatByLabel(dataDir, showId, label) {
  const seats = readSeatsFile(dataDir);
  return seats.find((seat) => seat.showId === showId && seat.label === label);
}

const DEFAULT_SHOW = seed.defaultShowId();

/* ------------------------------------------------------------------ */
/* 并发抢同一座                                                        */
/* ------------------------------------------------------------------ */

test('并发抢同一座只有一笔成功：一 fulfilled 一 rejected(409)，座位与锁定只一份', async () => {
  await withTempData(async (options, dataDir) => {
    const label = 'C3';
    const results = await Promise.allSettled([
      holds.createHold({ showId: DEFAULT_SHOW, name: '观众甲', seats: [label] }, options),
      holds.createHold({ showId: DEFAULT_SHOW, name: '观众乙', seats: [label] }, options),
    ]);

    const fulfilled = results.filter((item) => item.status === 'fulfilled');
    const rejected = results.filter((item) => item.status === 'rejected');

    assert.equal(fulfilled.length, 1, '应恰好一笔锁定成功');
    assert.equal(rejected.length, 1, '应恰好一笔锁定失败');
    assert.equal(rejected[0].reason.statusCode, 409, '冲突应返回 409');

    const winner = fulfilled[0].value;
    assert.ok(winner.holdId, '成功结果应包含锁凭据');
    assert.deepEqual(winner.seats, [label]);

    // 座位只被锁定一次，且归属成功的那笔凭据
    const seat = seatByLabel(dataDir, DEFAULT_SHOW, label);
    assert.equal(seat.status, 'held', '座位应为 held');
    assert.equal(seat.holdId, winner.holdId, '座位应归属唯一成功的锁定');

    // 锁定集合只保留一份
    const holdList = readHoldsFile(dataDir);
    const forSeat = holdList.filter(
      (hold) => hold.showId === DEFAULT_SHOW && (hold.seatLabels || []).includes(label)
    );
    assert.equal(forSeat.length, 1, '同一座位只应存在一份锁定');
    assert.equal(forSeat[0].id, winner.holdId);
  });
});

test('并发抢同一座后出票：只有成功锁定可出票，失败方无凭据', async () => {
  await withTempData(async (options, dataDir) => {
    const label = 'C4';
    const results = await Promise.allSettled([
      holds.createHold({ showId: DEFAULT_SHOW, name: '观众甲', seats: [label] }, options),
      holds.createHold({ showId: DEFAULT_SHOW, name: '观众乙', seats: [label] }, options),
    ]);
    const winner = results.find((item) => item.status === 'fulfilled').value;

    const ticket = await orders.createOrder({ holdId: winner.holdId }, options);
    assert.ok(ticket.id, '应出票成功并返回票号');
    assert.deepEqual(ticket.seats, [label]);

    const seat = seatByLabel(dataDir, DEFAULT_SHOW, label);
    assert.equal(seat.status, 'sold', '出票后座位应为 sold');
    assert.equal(seat.orderId, ticket.id, '座位应记录订单号');
  });
});

/* ------------------------------------------------------------------ */
/* 锁定超时后失效                                                      */
/* ------------------------------------------------------------------ */

test('锁定超过 180 秒后失效，可被再次抢到', async () => {
  await withTempData(async (options, dataDir) => {
    const label = 'D5';
    const first = await holds.createHold(
      { showId: DEFAULT_SHOW, name: '观众甲', seats: [label] },
      options
    );
    assert.equal(seatByLabel(dataDir, DEFAULT_SHOW, label).status, 'held');

    // 未到期时再抢仍冲突
    await assert.rejects(
      () => holds.createHold({ showId: DEFAULT_SHOW, name: '观众乙', seats: [label] }, options),
      (err) => err.statusCode === 409
    );

    // 越过 180 秒（可控时钟，不真实等待）
    clock.advance(HOLD_TTL_MS + 1000);

    const second = await holds.createHold(
      { showId: DEFAULT_SHOW, name: '观众乙', seats: [label] },
      options
    );
    assert.ok(second.holdId, '超时后应能重新锁定');
    assert.notEqual(second.holdId, first.holdId, '新锁定应有新凭据');

    const seat = seatByLabel(dataDir, DEFAULT_SHOW, label);
    assert.equal(seat.status, 'held');
    assert.equal(seat.holdId, second.holdId, '座位应归属新锁定');

    // 过期锁定已被惰性清理，只剩新锁定
    const holdList = readHoldsFile(dataDir);
    assert.equal(holdList.length, 1, '过期锁定应在下一次读写时失效');
    assert.equal(holdList[0].id, second.holdId);
  });
});

test('锁定到期后不能出票（409）', async () => {
  await withTempData(async (options) => {
    const hold = await holds.createHold(
      { showId: DEFAULT_SHOW, name: '观众甲', seats: ['E6'] },
      options
    );
    clock.advance(HOLD_TTL_MS + 1);
    await assert.rejects(
      () => orders.createOrder({ holdId: hold.holdId }, options),
      (err) => err.statusCode === 409
    );
  });
});

/* ------------------------------------------------------------------ */
/* 旧单重复退票不释放新订单座位                                        */
/* ------------------------------------------------------------------ */

test('旧单重复退票不释放新订单座位：再次退旧单抛 409，新单座位保持 sold', async () => {
  await withTempData(async (options, dataDir) => {
    const label = 'F2';
    const name = '观众丙';

    // 第一单：锁定 → 出票
    const hold1 = await holds.createHold({ showId: DEFAULT_SHOW, name, seats: [label] }, options);
    const order1 = await orders.createOrder({ holdId: hold1.holdId }, options);
    assert.equal(seatByLabel(dataDir, DEFAULT_SHOW, label).status, 'sold');

    // 退旧单：座位释放
    const refunded = await wallet.refundOrder(order1.id, name, options);
    assert.equal(refunded.status, 'refunded');
    assert.equal(seatByLabel(dataDir, DEFAULT_SHOW, label).status, 'free', '退票后座位应释放');

    // 重新下新单
    const hold2 = await holds.createHold({ showId: DEFAULT_SHOW, name, seats: [label] }, options);
    const order2 = await orders.createOrder({ holdId: hold2.holdId }, options);
    assert.notEqual(order2.id, order1.id, '新单应有新票号');
    const soldSeat = seatByLabel(dataDir, DEFAULT_SHOW, label);
    assert.equal(soldSeat.status, 'sold');
    assert.equal(soldSeat.orderId, order2.id, '座位应归属新订单');

    // 再次退旧单：409，且不释放新订单座位
    await assert.rejects(
      () => wallet.refundOrder(order1.id, name, options),
      (err) => err.statusCode === 409
    );

    const afterSeat = seatByLabel(dataDir, DEFAULT_SHOW, label);
    assert.equal(afterSeat.status, 'sold', '重复退旧单不得释放新订单座位');
    assert.equal(afterSeat.orderId, order2.id, '座位仍归属新订单');

    // 旧单状态仍为已退票，新单仍为已出票
    const walletOrders = wallet.readWalletOrders(options);
    const oldOrder = walletOrders.find((item) => item.id === order1.id);
    const newOrder = walletOrders.find((item) => item.id === order2.id);
    assert.equal(oldOrder.status, 'refunded', '旧单应保持已退票');
    assert.equal(newOrder.status, 'issued', '新单应保持已出票');
  });
});

/* ------------------------------------------------------------------ */
/* C8 可控时钟                                                         */
/* ------------------------------------------------------------------ */

test('C8 可控时钟：setNow / advance / reset / withClock 语义', async () => {
  clock.reset();
  try {
    const base = Date.parse('2026-03-01T00:00:00.000Z');
    clock.setNow(base);
    assert.equal(clock.isFake(), true);
    assert.equal(clock.now(), base);
    assert.equal(consistency.now(), base, 'consistency.now 应转发可控时钟');

    clock.advance(5000);
    assert.equal(clock.now(), base + 5000);

    // withClock 为 async，回调期间使用指定时钟，结束后恢复
    const inside = await clock.withClock(base + 60000, async () => clock.now());
    assert.equal(inside, base + 60000, 'withClock 回调内应使用指定时间');
    assert.equal(clock.now(), base + 5000, 'withClock 结束后应恢复原时钟');

    clock.reset();
    assert.equal(clock.isFake(), false);
    assert.ok(Math.abs(clock.now() - Date.now()) < 5000, 'reset 后应回到真实时间');
  } finally {
    clock.reset();
  }
});

test('C8 可控时钟驱动锁定到期判定（isHoldExpired / activeHolds）', async () => {
  await withTempData(async (options) => {
    const hold = await holds.createHold(
      { showId: DEFAULT_SHOW, name: '观众丁', seats: ['B7'] },
      options
    );
    const expiresAt = Date.parse(hold.expiresAt);
    assert.equal(expiresAt - clock.now(), HOLD_TTL_MS, '锁定应为 180 秒');

    const record = { id: hold.holdId, expiresAt: hold.expiresAt };
    assert.equal(consistency.isHoldExpired(record), false, '未到期不应失效');
    assert.equal(consistency.activeHolds([record]).length, 1);

    clock.advance(HOLD_TTL_MS);
    assert.equal(consistency.isHoldExpired(record), true, '到期即失效');
    assert.equal(consistency.activeHolds([record]).length, 0);
  });
});

/* ------------------------------------------------------------------ */
/* C8 serializedWrite（只测纯任务，不嵌套 holds.createHold）           */
/* ------------------------------------------------------------------ */

test('C8 serializedWrite 串行执行：任务不重叠且按提交顺序完成', async () => {
  const events = [];
  let running = 0;
  let maxRunning = 0;

  const tasks = [0, 1, 2, 3].map((index) =>
    consistency.serializedWrite(async () => {
      running += 1;
      maxRunning = Math.max(maxRunning, running);
      events.push(`start-${index}`);
      await new Promise((resolve) => setTimeout(resolve, 5));
      events.push(`end-${index}`);
      running -= 1;
      return index;
    })
  );

  const results = await Promise.all(tasks);
  assert.deepEqual(results, [0, 1, 2, 3], '结果应按提交顺序返回');
  assert.equal(maxRunning, 1, '同一时刻只应有一个写任务执行');
  assert.deepEqual(events, [
    'start-0',
    'end-0',
    'start-1',
    'end-1',
    'start-2',
    'end-2',
    'start-3',
    'end-3',
  ]);
});

test('C8 serializedWrite 失败不阻塞后续任务，错误原样抛给调用方', async () => {
  const boom = new Error('boom');
  const failing = consistency.serializedWrite(async () => {
    throw boom;
  });
  const following = consistency.serializedWrite(async () => 'ok');

  await assert.rejects(() => failing, (err) => err === boom);
  assert.equal(await following, 'ok', '前一个任务失败后队列应继续');
  await consistency.drain();
});

/* ------------------------------------------------------------------ */
/* 跨场同座互不影响                                                    */
/* ------------------------------------------------------------------ */

test('跨场同座号互不影响：不同场次可同时锁定同一座号', async () => {
  await withTempData(async (options, dataDir) => {
    const label = 'A2';
    const otherShow = 'm1-d1-t2';
    assert.notEqual(otherShow, DEFAULT_SHOW);

    const [a, b] = await Promise.all([
      holds.createHold({ showId: DEFAULT_SHOW, name: '观众甲', seats: [label] }, options),
      holds.createHold({ showId: otherShow, name: '观众乙', seats: [label] }, options),
    ]);
    assert.ok(a.holdId && b.holdId, '不同场次同座号应都能锁定');

    assert.equal(seatByLabel(dataDir, DEFAULT_SHOW, label).holdId, a.holdId);
    assert.equal(seatByLabel(dataDir, otherShow, label).holdId, b.holdId);

    // 座位唯一键包含场次
    assert.notEqual(
      consistency.seatKey(DEFAULT_SHOW, label),
      consistency.seatKey(otherShow, label)
    );
    assert.equal(consistency.seatKey(DEFAULT_SHOW, 'a2'), consistency.seatKey(DEFAULT_SHOW, 'A2'));
  });
});

/* ------------------------------------------------------------------ */
/* 重复出票                                                            */
/* ------------------------------------------------------------------ */

test('同一锁定重复出票幂等返回原订单，不产生第二张票', async () => {
  await withTempData(async (options) => {
    const hold = await holds.createHold(
      { showId: DEFAULT_SHOW, name: '观众庚', seats: ['B3'] },
      options
    );
    const first = await orders.createOrder({ holdId: hold.holdId }, options);
    const second = await orders.createOrder({ holdId: hold.holdId }, options);
    assert.equal(second.id, first.id, '重复出票应返回原订单');
    assert.equal(orders.readOrders(options).length, 1, '只应存在一张订单');
  });
});

/* ------------------------------------------------------------------ */
/* 座位状态辅助                                                        */
/* ------------------------------------------------------------------ */

test('一致性辅助：assertSeatsAvailable 对非 free 座位抛 409', () => {
  assert.equal(consistency.assertSeatsAvailable([{ label: 'A1', status: 'free' }]), true);
  assert.throws(
    () => consistency.assertSeatsAvailable([{ label: 'A1', status: 'held' }]),
    (err) => err.statusCode === 409
  );
  assert.deepEqual(consistency.findConflicts([{ label: 'A1', status: 'sold' }]), ['A1']);
  assert.equal(consistency.isSeatAvailable({ status: 'free' }), true);
  assert.equal(consistency.isSeatAvailable({ status: 'sold' }), false);
  assert.ok(shows.readSeats({ dataDir: makeTempDir() }).length > 0);
});

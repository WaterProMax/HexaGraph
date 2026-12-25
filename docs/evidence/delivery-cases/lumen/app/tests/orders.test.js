'use strict';

/**
 * T-12 出票测试（F3 / M3 / C5）。
 *
 * 使用真实 lib/holds.js 与 lib/orders.js 导出，在临时数据目录下验证：
 * - 凭有效锁凭据出票：整组座位转为已售并返回唯一票号；
 * - 不同锁凭据得到不同票号；
 * - 重复提交同一锁凭据幂等（只返回原订单，不重复出票）；
 * - 已释放 / 超时的锁凭据不可出票（409），未知凭据 409，空凭据 400；
 * - 保留票价快照，票面包含片名、时间、两座与总价。
 *
 * 注意：createHold / releaseHold / createOrder 均通过 serializedWrite 返回
 * Promise，因此所有调用都必须 await，测试回调也必须是 async。
 */

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const holds = require('../lib/holds');
const orders = require('../lib/orders');
const shows = require('../lib/shows');

function makeDataDir() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'hexagraph-orders-'));
  return dir;
}

async function withDataDir(fn) {
  const dir = makeDataDir();
  const options = { dataDir: dir };
  try {
    return await fn(options);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

function readSeats(options) {
  return shows.readSeats(options);
}

function seatByLabel(options, label) {
  return readSeats(options).find((seat) => seat.label === label);
}

function defaultShowId(options) {
  const list = shows.listShows ? shows.listShows(options) : null;
  if (Array.isArray(list) && list.length > 0) return list[0].id;
  return 'default';
}

test('凭有效锁凭据出票：整组座位转为已售并返回唯一票号', async () => {
  await withDataDir(async (options) => {
    const showId = defaultShowId(options);
    const hold = await holds.createHold({ showId, name: '张三', seats: ['C3', 'C4'] }, options);

    const ticket = await orders.createOrder({ holdId: hold.holdId }, options);

    assert.ok(ticket, '应返回票面');
    assert.equal(typeof ticket.id, 'string');
    assert.ok(ticket.id.length > 0, '票号非空');
    assert.equal(ticket.holdId, hold.holdId);
    assert.equal(ticket.status, 'issued');
    assert.equal(ticket.name, '张三');
    assert.deepEqual(ticket.seats.slice().sort(), ['C3', 'C4']);

    // 座位转为已售，且不再处于 held。
    for (const label of ['C3', 'C4']) {
      const seat = seatByLabel(options, label);
      assert.equal(seat.status, 'sold', `${label} 应为 sold`);
      assert.equal(seat.orderId, ticket.id);
      assert.equal(seat.holdId, undefined);
    }

    // 规格 F3/C5：重复提交同一凭据只返回原订单，不产生第二张票。
    const again = await orders.createOrder({ holdId: hold.holdId }, options);
    assert.equal(again.id, ticket.id, '重复提交同一凭据应返回同一票号');
    assert.equal(orders.readOrders(options).length, 1, '不应产生第二张票');

    // 票夹同步：可按票号与凭据读回。
    const byId = orders.getOrder(ticket.id, options);
    assert.ok(byId);
    assert.equal(byId.id, ticket.id);
    const byHold = orders.getOrderByHold(hold.holdId, options);
    assert.ok(byHold);
    assert.equal(byHold.id, ticket.id);
  });
});

test('票号唯一：不同锁凭据出票得到不同票号', async () => {
  await withDataDir(async (options) => {
    const showId = defaultShowId(options);
    const holdA = await holds.createHold({ showId, name: '甲', seats: ['C1'] }, options);
    const holdB = await holds.createHold({ showId, name: '乙', seats: ['C2'] }, options);

    const ticketA = await orders.createOrder({ holdId: holdA.holdId }, options);
    const ticketB = await orders.createOrder({ holdId: holdB.holdId }, options);

    assert.notEqual(ticketA.id, ticketB.id, '不同订单票号必须不同');
  });
});

test('重复提交同一锁凭据幂等：只返回原订单，不重复出票', async () => {
  await withDataDir(async (options) => {
    const showId = defaultShowId(options);
    const hold = await holds.createHold({ showId, name: '李四', seats: ['D1', 'D2'] }, options);

    const first = await orders.createOrder({ holdId: hold.holdId }, options);
    const second = await orders.createOrder({ holdId: hold.holdId }, options);

    assert.equal(second.id, first.id, '重复提交应返回同一票号');
    assert.deepEqual(second.seats, first.seats);
    assert.equal(second.amount, first.amount);

    const all = orders.readOrders(options);
    assert.equal(all.length, 1, '不应重复写入订单');
  });
});

test('已释放的锁凭据不可出票（409）', async () => {
  await withDataDir(async (options) => {
    const showId = defaultShowId(options);
    const hold = await holds.createHold({ showId, name: '王五', seats: ['E1'] }, options);
    await holds.releaseHold(hold.holdId, options);

    await assert.rejects(
      () => orders.createOrder({ holdId: hold.holdId }, options),
      (err) => err && err.statusCode === 409
    );
    assert.equal(orders.readOrders(options).length, 0);
    assert.equal(seatByLabel(options, 'E1').status, 'free');
  });
});

test('超时的锁凭据不可出票（409）', async () => {
  await withDataDir(async (options) => {
    const showId = defaultShowId(options);
    const hold = await holds.createHold({ showId, name: '赵六', seats: ['F1'] }, options);

    // 直接把锁的到期时间改到过去，模拟超时。
    const list = holds.readHolds(options);
    const target = list.find((item) => item.id === hold.holdId);
    assert.ok(target, '应能读到锁');
    target.expiresAt = new Date(Date.now() - 1000).toISOString();
    holds.writeHolds(list, options);

    await assert.rejects(
      () => orders.createOrder({ holdId: hold.holdId }, options),
      (err) => err && err.statusCode === 409
    );
    assert.equal(orders.readOrders(options).length, 0);
    assert.equal(seatByLabel(options, 'F1').status, 'free');
  });
});

test('未知锁凭据不可出票（409），空凭据为 400', async () => {
  await withDataDir(async (options) => {
    await assert.rejects(
      () => orders.createOrder({ holdId: 'deadbeefdeadbeef' }, options),
      (err) => err && err.statusCode === 409
    );
    // 空凭据 / 缺失凭据：createOrder 同步抛出 400（在 serializedWrite 之前校验）。
    await assert.rejects(
      async () => orders.createOrder({ holdId: '' }, options),
      (err) => err && err.statusCode === 400
    );
    await assert.rejects(
      async () => orders.createOrder({}, options),
      (err) => err && err.statusCode === 400
    );
  });
});

test('保留票价快照：票面包含片名、时间、两座与总价', async () => {
  await withDataDir(async (options) => {
    const showId = defaultShowId(options);
    const hold = await holds.createHold({ showId, name: '钱七', seats: ['A2', 'C5'] }, options);

    const ticket = await orders.createOrder({ holdId: hold.holdId }, options);

    assert.equal(typeof ticket.title, 'string');
    assert.ok(ticket.title.length > 0, '票面应含片名');
    assert.equal(typeof ticket.time, 'string');
    assert.ok(ticket.time.length > 0, '票面应含时间');
    assert.equal(ticket.seats.length, 2, '票面应含两座');
    assert.deepEqual(ticket.seats.slice().sort(), ['A2', 'C5']);

    // 票价快照：A2 属 A 排 48 元，C5 属 C 排 68 元。
    assert.equal(ticket.priceSnapshot.length, 2);
    const snapshotByLabel = new Map(ticket.priceSnapshot.map((item) => [item.label, item.price]));
    assert.equal(snapshotByLabel.get('A2'), 48);
    assert.equal(snapshotByLabel.get('C5'), 68);
    assert.equal(ticket.amount, 116);
    assert.equal(ticket.total, 116);
    assert.equal(ticket.amount, hold.amount, '总价应与锁定时金额一致');

    // 快照持久化：重新读取仍保留。
    const reloaded = orders.getOrder(ticket.id, options);
    assert.equal(reloaded.amount, 116);
    assert.equal(reloaded.priceSnapshot.length, 2);
  });
});

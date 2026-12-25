'use strict';

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const holds = require('../lib/holds');
const orders = require('../lib/orders');
const wallet = require('../lib/wallet');
const shows = require('../lib/shows');
const seed = require('../lib/seed');

function makeOptions() {
  return { dataDir: fs.mkdtempSync(path.join(os.tmpdir(), 'wallet-')) };
}

function cleanup(options) {
  try {
    fs.rmSync(options.dataDir, { recursive: true, force: true });
  } catch (_err) {
    // ignore cleanup errors
  }
}

async function createOrderFor(name, seats, options) {
  const showId = seed.defaultShowId();
  const hold = await holds.createHold({ showId, name, seats }, options);
  const order = await orders.createOrder({ holdId: hold.holdId }, options);
  return order;
}

async function seatStatus(showId, seatId, options) {
  const list = await shows.listSeats(showId, options);
  const seat = list.find((s) => s.id === seatId || s.seatId === seatId || s.label === seatId);
  assert.ok(seat, `seat ${seatId} should exist`);
  return seat;
}

test('listOrdersByOwner 返回两笔订单，最近在前且含状态与可退标识', async (t) => {
  const options = makeOptions();
  try {
    const name = '票夹观众甲';
    const first = await createOrderFor(name, ['C3'], options);
    const second = await createOrderFor(name, ['D4'], options);

    assert.strictEqual(first.status, 'issued');
    assert.strictEqual(second.status, 'issued');
    assert.ok(first.id);
    assert.ok(second.id);
    assert.notStrictEqual(first.id, second.id);

    const list = wallet.listOrdersByOwner(name, options);
    assert.ok(Array.isArray(list), 'listOrdersByOwner 应返回数组');
    assert.strictEqual(list.length, 2);

    // 最近在前
    assert.strictEqual(list[0].id, second.id);
    assert.strictEqual(list[1].id, first.id);

    for (const item of list) {
      assert.strictEqual(item.status, 'issued');
      assert.strictEqual(item.statusLabel, '已出票');
      assert.strictEqual(item.refundable, true);
    }

    const other = wallet.listOrdersByOwner('不存在的昵称', options);
    assert.ok(Array.isArray(other));
    assert.strictEqual(other.length, 0);
  } finally {
    cleanup(options);
  }
});

test('getWallet 返回昵称、说明与订单列表', async (t) => {
  const options = makeOptions();
  try {
    const name = '票夹观众乙';
    const order = await createOrderFor(name, ['C3'], options);

    const result = wallet.getWallet(name, options);
    assert.strictEqual(result.name, name);
    assert.strictEqual(typeof result.note, 'string');
    assert.ok(result.note.length > 0, '票夹说明不应为空');
    assert.ok(Array.isArray(result.orders));
    assert.strictEqual(result.orders.length, 1);
    assert.strictEqual(result.orders[0].id, order.id);
    assert.strictEqual(result.orders[0].status, 'issued');
    assert.strictEqual(result.orders[0].statusLabel, '已出票');
    assert.strictEqual(result.orders[0].refundable, true);
  } finally {
    cleanup(options);
  }
});

test('退票后状态为已退票且座位释放', async (t) => {
  const options = makeOptions();
  try {
    const name = '票夹观众丙';
    const showId = seed.defaultShowId();
    const order = await createOrderFor(name, ['C3'], options);

    const before = await seatStatus(showId, 'C3', options);
    assert.strictEqual(before.status, 'sold');

    const refunded = await wallet.refundOrder(order.id, name, options);
    assert.strictEqual(refunded.id, order.id);
    assert.strictEqual(refunded.status, 'refunded');
    assert.strictEqual(refunded.statusLabel, '已退票');
    assert.strictEqual(refunded.refundable, false);

    const after = await seatStatus(showId, 'C3', options);
    assert.strictEqual(after.status, 'free');

    const list = wallet.listOrdersByOwner(name, options);
    assert.strictEqual(list.length, 1, '退票后仍保留已退记录');
    assert.strictEqual(list[0].id, order.id);
    assert.strictEqual(list[0].status, 'refunded');
    assert.strictEqual(list[0].statusLabel, '已退票');
    assert.strictEqual(list[0].refundable, false);
  } finally {
    cleanup(options);
  }
});

test('重复退旧单抛 409 且不释放新订单座位', async (t) => {
  const options = makeOptions();
  try {
    const name = '票夹观众丁';
    const showId = seed.defaultShowId();
    const oldOrder = await createOrderFor(name, ['C3'], options);

    await wallet.refundOrder(oldOrder.id, name, options);

    // 重新下新单，占用同一座位
    const newOrder = await createOrderFor(name, ['C3'], options);
    assert.notStrictEqual(newOrder.id, oldOrder.id);
    assert.strictEqual(newOrder.status, 'issued');

    const seatAfterNew = await seatStatus(showId, 'C3', options);
    assert.strictEqual(seatAfterNew.status, 'sold');

    await assert.rejects(
      () => wallet.refundOrder(oldOrder.id, name, options),
      (err) => {
        assert.strictEqual(err.statusCode, 409);
        return true;
      }
    );

    const seatAfterRetry = await seatStatus(showId, 'C3', options);
    assert.strictEqual(seatAfterRetry.status, 'sold', '重复退旧单不得释放新订单座位');

    const list = wallet.listOrdersByOwner(name, options);
    const newEntry = list.find((o) => o.id === newOrder.id);
    assert.ok(newEntry, '新订单应仍在票夹中');
    assert.strictEqual(newEntry.status, 'issued');
    assert.strictEqual(newEntry.refundable, true);

    const oldEntry = list.find((o) => o.id === oldOrder.id);
    assert.ok(oldEntry);
    assert.strictEqual(oldEntry.status, 'refunded');
  } finally {
    cleanup(options);
  }
});

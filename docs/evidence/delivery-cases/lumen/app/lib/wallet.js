'use strict';

/**
 * 票夹与退票服务（M4，提供 C6 / C7）。
 *
 * - listOrdersByOwner(name, options)：按完整昵称查询订单，最近在前，
 *   含状态（已出票/已退票）与可退标识；昵称仅用于本地演示。
 * - refundOrder(id, name, options)：校验昵称后整单退票，保留已退记录，
 *   释放该订单对应的座位；重复退旧单不会释放同一座位上的新订单。
 * - readWalletOrders / writeWalletOrders：票夹订单集合的读写入口。
 *
 * 依赖：
 * - C5（lib/orders.js）订单读写与票面视图。
 * - C2（lib/shows.js）座位图读写。
 * - C8（lib/clock.js）可控时钟与串行写入口；未就绪时回退本地实现。
 *
 * 数据目录由 lib/store.js 解析（HEXAGRAPH_DATA_DIR 优先），本模块不写死路径。
 */

const orders = require('./orders');
const shows = require('./shows');

const STATUS_ISSUED = orders.STATUS_ISSUED || 'issued';
const STATUS_REFUNDED = orders.STATUS_REFUNDED || 'refunded';

const STATUS_LABELS = {
  [STATUS_ISSUED]: '已出票',
  [STATUS_REFUNDED]: '已退票',
};

const WALLET_NOTE = '昵称仅用于本地演示，请勿填写真实个人信息。';

class WalletError extends Error {
  constructor(message, statusCode, code) {
    super(message);
    this.name = 'WalletError';
    this.statusCode = statusCode;
    this.code = code || 'WALLET_ERROR';
  }
}

function badRequest(message) {
  return new WalletError(message, 400, 'BAD_REQUEST');
}

function notFound(message) {
  return new WalletError(message, 404, 'NOT_FOUND');
}

function conflict(message) {
  return new WalletError(message, 409, 'CONFLICT');
}

/* ------------------------------------------------------------------ */
/* C8：可控时钟与串行写入口（优先使用 lib/clock.js）                    */
/* ------------------------------------------------------------------ */

let clockModule = null;
try {
  // eslint-disable-next-line global-require
  clockModule = require('./clock');
} catch (_) {
  clockModule = null;
}

function now() {
  if (clockModule && typeof clockModule.now === 'function') {
    return clockModule.now();
  }
  return Date.now();
}

let localQueue = Promise.resolve();

function serializedWrite(task) {
  if (clockModule && typeof clockModule.serializedWrite === 'function') {
    return clockModule.serializedWrite(task);
  }
  const run = localQueue.then(() => task());
  localQueue = run.then(
    () => undefined,
    () => undefined
  );
  return run;
}

/* ------------------------------------------------------------------ */
/* 数据读写                                                            */
/* ------------------------------------------------------------------ */

function readWalletOrders(options) {
  return orders.readOrders(options);
}

function writeWalletOrders(list, options) {
  return orders.writeOrders(list, options);
}

function normalizeName(name) {
  if (typeof name !== 'string') throw badRequest('昵称不能为空');
  const trimmed = name.trim();
  if (!trimmed) throw badRequest('昵称不能为空');
  if (trimmed.length > 40) throw badRequest('昵称过长');
  return trimmed;
}

function normalizeOrderId(id) {
  if (typeof id !== 'string') throw badRequest('票号不能为空');
  const trimmed = id.trim();
  if (!trimmed) throw badRequest('票号不能为空');
  return trimmed;
}

function statusLabel(status) {
  return STATUS_LABELS[status] || String(status || '');
}

function isRefundable(order) {
  return Boolean(order) && order.status === STATUS_ISSUED;
}

function createdAtMs(order) {
  const value = order && order.createdAt;
  const ms = value ? Date.parse(value) : NaN;
  return Number.isFinite(ms) ? ms : 0;
}

/**
 * 票夹条目：票面 + 状态文案 + 可退标识。
 */
function toWalletEntry(order) {
  const ticket = orders.toTicket(order);
  if (!ticket) return null;
  return {
    ...ticket,
    statusLabel: statusLabel(order.status),
    refundable: isRefundable(order),
    refundedAt: order.refundedAt || null,
  };
}

/* ------------------------------------------------------------------ */
/* C6：按昵称查询                                                      */
/* ------------------------------------------------------------------ */

/**
 * 按完整昵称查询订单，最近在前。
 * 返回数组（含已出票与已退票记录），每项含 status / statusLabel / refundable。
 */
function listOrdersByOwner(name, options) {
  const owner = normalizeName(name);
  const list = readWalletOrders(options);
  return list
    .filter((order) => order && order.name === owner)
    .map((order, index) => ({ order, index }))
    .sort((a, b) => {
      const diff = createdAtMs(b.order) - createdAtMs(a.order);
      if (diff !== 0) return diff;
      return b.index - a.index;
    })
    .map((item) => toWalletEntry(item.order))
    .filter(Boolean);
}

/**
 * 票夹视图：订单列表 + 演示说明。
 */
function getWallet(name, options) {
  const owner = normalizeName(name);
  return {
    name: owner,
    note: WALLET_NOTE,
    orders: listOrdersByOwner(owner, options),
  };
}

/* ------------------------------------------------------------------ */
/* C7：退票                                                            */
/* ------------------------------------------------------------------ */

/**
 * 校验昵称后整单退票。
 * - 昵称缺失/非法：400
 * - 订单不存在：404
 * - 昵称不匹配：400
 * - 已退票：409（保留原记录，不重复释放座位）
 *
 * 释放座位时只释放仍归属于该订单的座位（seat.orderId === order.id），
 * 因此重复退旧单不会释放同一座位上的新订单。
 */
function refundOrder(id, name, options) {
  const orderId = normalizeOrderId(id);
  const owner = normalizeName(name);

  return serializedWrite(() => {
    const list = readWalletOrders(options);
    const index = list.findIndex((order) => order && order.id === orderId);
    if (index < 0) throw notFound('订单不存在');
    const order = list[index];

    if (order.name !== owner) throw badRequest('昵称与订单不匹配');
    if (order.status === STATUS_REFUNDED) throw conflict('该订单已退票');
    if (order.status !== STATUS_ISSUED) throw conflict('该订单当前不可退票');

    const at = now();
    const seatIds = Array.isArray(order.seatIds) ? order.seatIds.slice() : [];
    const seatIdSet = new Set(seatIds);

    const allSeats = shows.readSeats(options);
    const released = [];
    for (const seat of allSeats) {
      if (!seat || !seatIdSet.has(seat.id)) continue;
      if (seat.showId !== order.showId) continue;
      // 只释放仍属于本订单的座位，避免误放新订单占用的同一座位。
      if (seat.orderId !== order.id) continue;
      if (seat.status !== 'sold') continue;
      seat.status = 'free';
      delete seat.orderId;
      delete seat.soldTo;
      delete seat.holdId;
      released.push(seat.id);
    }

    order.status = STATUS_REFUNDED;
    order.refundedAt = new Date(at).toISOString();
    order.releasedSeatIds = released;

    // 一次落盘：座位图与订单同步写入。
    shows.writeSeats(allSeats, options);
    writeWalletOrders(list, options);

    return toWalletEntry(order);
  });
}

module.exports = {
  STATUS_ISSUED,
  STATUS_REFUNDED,
  STATUS_LABELS,
  WALLET_NOTE,
  WalletError,
  readWalletOrders,
  writeWalletOrders,
  listOrdersByOwner,
  getWallet,
  refundOrder,
  toWalletEntry,
  isRefundable,
};

'use strict';

/**
 * 出票服务（M3，提供 C5）。
 *
 * - createOrder({ holdId })：凭有效锁凭据把整组座位转为已售，返回唯一票号；
 *   重复提交同一凭据只返回原订单（幂等）；超时或已释放不可出票。
 * - 保留票价快照（每个座位的单价与总价），票面包含片名、时间、座位与总价。
 * - 出票后座图与票夹同步：座位状态置为 sold 并记录 orderId / soldTo，
 *   订单写入 orders 集合供票夹读取。
 * - 刷新可用会话凭据恢复未过期锁：getOrderByHold / listOrders 供 M4/M7 使用。
 *
 * 依赖：
 * - C3（lib/holds.js）读取锁定与惰性清理到期项。
 * - C2（lib/shows.js）读取场次与座位图。
 * - C8（lib/clock.js）可控时钟 now() 与串行写入口 serializedWrite()；
 *   若该模块尚未就绪，回退到本地实现（Date.now + 进程内串行队列）。
 *
 * 数据目录由 lib/store.js 解析（HEXAGRAPH_DATA_DIR 优先），本模块不写死路径。
 */

const crypto = require('node:crypto');

const store = require('./store');
const shows = require('./shows');
const holds = require('./holds');

const ORDERS_COLLECTION = 'orders';

const STATUS_ISSUED = 'issued';
const STATUS_REFUNDED = 'refunded';

class OrdersError extends Error {
  constructor(message, statusCode, code) {
    super(message);
    this.name = 'OrdersError';
    this.statusCode = statusCode;
    this.code = code || 'ORDERS_ERROR';
  }
}

function badRequest(message) {
  return new OrdersError(message, 400, 'BAD_REQUEST');
}

function conflict(message) {
  return new OrdersError(message, 409, 'HOLD_INVALID');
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

function readOrders(options) {
  const value = store.readCollection(ORDERS_COLLECTION, [], options);
  if (!Array.isArray(value)) {
    throw new OrdersError('订单数据格式非法', 500, 'INVALID_DATA');
  }
  return value;
}

function writeOrders(orders, options) {
  return store.writeCollection(ORDERS_COLLECTION, orders, options);
}

function normalizeHoldId(id) {
  if (typeof id !== 'string') throw badRequest('锁凭据不能为空');
  const trimmed = id.trim();
  if (!trimmed) throw badRequest('锁凭据不能为空');
  return trimmed;
}

function newOrderId() {
  return `T${crypto.randomBytes(8).toString('hex').toUpperCase()}`;
}

function uniqueOrderId(orders) {
  const used = new Set(orders.map((order) => order && order.id));
  let id = newOrderId();
  while (used.has(id)) id = newOrderId();
  return id;
}

/**
 * 票面视图：唯一票号、片名、时间、座位、总价与票价快照。
 */
function toTicket(order) {
  if (!order || typeof order !== 'object') return null;
  return {
    id: order.id,
    orderId: order.id,
    holdId: order.holdId,
    status: order.status,
    name: order.name,
    showId: order.showId,
    title: order.title,
    dayLabel: order.dayLabel,
    time: order.time,
    seats: Array.isArray(order.seats) ? order.seats.slice() : [],
    seatLabels: Array.isArray(order.seatLabels) ? order.seatLabels.slice() : [],
    amount: order.amount,
    total: order.amount,
    priceSnapshot: Array.isArray(order.priceSnapshot)
      ? order.priceSnapshot.map((item) => ({ ...item }))
      : [],
    createdAt: order.createdAt,
  };
}

/* ------------------------------------------------------------------ */
/* C5：出票                                                            */
/* ------------------------------------------------------------------ */

/**
 * 凭有效锁凭据出票。返回票面对象（含唯一票号）。
 * - 凭据缺失/非法：400
 * - 凭据不存在、已过期或已释放：409
 * - 重复提交同一凭据：返回原订单（幂等）
 */
function createOrder(input, options) {
  const payload = input && typeof input === 'object' ? input : {};
  const holdId = normalizeHoldId(payload.holdId);

  return serializedWrite(() => {
    const orders = readOrders(options);

    // 幂等：同一凭据重复提交只返回原订单。
    const existing = orders.find((order) => order && order.holdId === holdId);
    if (existing) return toTicket(existing);

    const at = now();
    const allSeats = shows.readSeats(options);
    const holdList = holds.readHolds(options);

    // 惰性清理到期锁定（同时把座位恢复为 free）。
    const activeHolds = holds.purgeExpired(holdList, allSeats, at);
    const hold = activeHolds.find((item) => item && item.id === holdId);
    if (!hold) {
      if (activeHolds.length !== holdList.length) {
        shows.writeSeats(allSeats, options);
        holds.writeHolds(activeHolds, options);
      }
      throw conflict('锁已过期或已释放，无法出票');
    }

    const show = shows.findShow(hold.showId, options);
    const seatIds = Array.isArray(hold.seatIds) ? hold.seatIds : [];
    if (seatIds.length === 0) throw conflict('锁凭据没有可用座位');

    const byId = new Map();
    for (const seat of allSeats) byId.set(seat.id, seat);

    const chosen = [];
    for (const seatId of seatIds) {
      const seat = byId.get(seatId);
      if (!seat || seat.showId !== show.id) throw conflict('锁定的座位不存在');
      if (seat.status === 'sold') throw conflict(`座位已售出：${seat.label}`);
      if (seat.status !== 'held' || seat.holdId !== holdId) {
        throw conflict(`座位未被该凭据锁定：${seat.label}`);
      }
      chosen.push(seat);
    }

    const orderId = uniqueOrderId(orders);
    const priceSnapshot = chosen.map((seat) => ({
      seatId: seat.id,
      label: seat.label,
      price: Number(seat.price || 0),
    }));
    const amount = priceSnapshot.reduce((sum, item) => sum + item.price, 0);

    for (const seat of chosen) {
      seat.status = 'sold';
      delete seat.holdId;
      seat.orderId = orderId;
      seat.soldTo = hold.name;
    }

    const order = {
      id: orderId,
      holdId,
      status: STATUS_ISSUED,
      name: hold.name,
      showId: show.id,
      title: show.title,
      dayLabel: show.dayLabel,
      time: show.time,
      seatIds: chosen.map((seat) => seat.id),
      seatLabels: chosen.map((seat) => seat.label),
      seats: chosen.map((seat) => seat.label),
      amount,
      total: amount,
      priceSnapshot,
      createdAt: new Date(at).toISOString(),
    };

    orders.push(order);

    // 一次落盘：座位图与订单同步写入。
    shows.writeSeats(allSeats, options);
    holds.writeHolds(activeHolds, options);
    writeOrders(orders, options);

    return toTicket(order);
  });
}

/**
 * 按锁凭据读取已出票订单（供刷新会话恢复票夹）。未知返回 null。
 */
function getOrderByHold(holdId, options) {
  const id = normalizeHoldId(holdId);
  const orders = readOrders(options);
  const order = orders.find((item) => item && item.holdId === id);
  return order ? toTicket(order) : null;
}

/**
 * 按票号读取订单。未知返回 null。
 */
function getOrder(orderId, options) {
  if (typeof orderId !== 'string' || !orderId.trim()) throw badRequest('票号不能为空');
  const id = orderId.trim();
  const orders = readOrders(options);
  const order = orders.find((item) => item && item.id === id);
  return order ? toTicket(order) : null;
}

/**
 * 票夹：按昵称（可选）列出已出票订单。
 */
function listOrders(filter, options) {
  const payload = filter && typeof filter === 'object' ? filter : {};
  const name = typeof payload.name === 'string' ? payload.name.trim() : '';
  const orders = readOrders(options);
  return orders
    .filter((order) => order && order.status === STATUS_ISSUED)
    .filter((order) => (name ? order.name === name : true))
    .map((order) => toTicket(order));
}

module.exports = {
  ORDERS_COLLECTION,
  STATUS_ISSUED,
  STATUS_REFUNDED,
  OrdersError,
  createOrder,
  getOrder,
  getOrderByHold,
  listOrders,
  readOrders,
  writeOrders,
  toTicket,
};

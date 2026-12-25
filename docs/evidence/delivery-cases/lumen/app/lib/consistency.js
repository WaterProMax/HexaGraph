'use strict';

/**
 * 并发一致性工具（M5，提供 C8 的串行写入口与一致性断言辅助）。
 *
 * 职责：
 * - 复用 lib/clock.js 的可控时钟 now() 与串行写入口 serializedWrite()，
 *   保证所有写操作「串行校验后一次落盘」。
 * - 提供一致性校验与冲突判定辅助，供锁定 / 出票 / 退票流程复用：
 *   * 同一场次同一座位只能有一个有效占用（free / held / sold 互斥）；
 *   * 跨场次同座号互不影响（座位以 showId + label 唯一标识）；
 *   * 重复出票被拒绝（同一锁定只能出票一次）；
 *   * 退票后座位释放，可再次出售。
 *
 * 本模块不直接读写数据文件，只提供纯函数与串行化包装。
 */

const clock = require('./clock');

const SEAT_STATUSES = Object.freeze(['free', 'held', 'sold']);

class ConsistencyError extends Error {
  constructor(message, statusCode, code) {
    super(message);
    this.name = 'ConsistencyError';
    this.statusCode = statusCode;
    this.code = code || 'CONSISTENCY_ERROR';
  }
}

function conflict(message, code) {
  return new ConsistencyError(message, 409, code || 'STATE_CONFLICT');
}

function badRequest(message) {
  return new ConsistencyError(message, 400, 'BAD_REQUEST');
}

/* ------------------------------------------------------------------ */
/* C8 转发                                                             */
/* ------------------------------------------------------------------ */

/**
 * 可控时钟（转发 lib/clock.js）。
 */
function now() {
  return clock.now();
}

/**
 * 串行写入口（转发 lib/clock.js）：排队执行，前一个任务结束后才开始下一个。
 */
function serializedWrite(task) {
  return clock.serializedWrite(task);
}

/**
 * 等待串行队列排空（测试辅助）。
 */
function drain() {
  return clock.drain();
}

/* ------------------------------------------------------------------ */
/* 座位标识与状态                                                      */
/* ------------------------------------------------------------------ */

/**
 * 座位唯一键：场次 + 座号。跨场同座号因此互不冲突。
 */
function seatKey(showId, label) {
  if (typeof showId !== 'string' || !showId.trim()) throw badRequest('场次不能为空');
  if (typeof label !== 'string' || !label.trim()) throw badRequest('座号不能为空');
  return `${showId.trim()}::${label.trim().toUpperCase()}`;
}

function isSeatStatus(status) {
  return SEAT_STATUSES.includes(status);
}

/**
 * 判断座位是否可被新锁定占用。
 */
function isSeatAvailable(seat) {
  if (!seat || typeof seat !== 'object') return false;
  return seat.status === 'free';
}

/**
 * 校验一组座位是否全部可用；返回冲突座位标签数组（空数组表示全部可用）。
 */
function findConflicts(seats) {
  if (!Array.isArray(seats)) throw badRequest('座位必须是数组');
  const conflicts = [];
  for (const seat of seats) {
    if (!isSeatAvailable(seat)) {
      conflicts.push(seat && seat.label ? seat.label : String(seat));
    }
  }
  return conflicts;
}

/**
 * 断言一组座位全部可用，否则抛 409（不占用任何部分座位）。
 */
function assertSeatsAvailable(seats) {
  const conflicts = findConflicts(seats);
  if (conflicts.length > 0) {
    throw conflict(`座位不可用：${conflicts.join(', ')}`, 'SEAT_CONFLICT');
  }
  return true;
}

/* ------------------------------------------------------------------ */
/* 锁定到期                                                            */
/* ------------------------------------------------------------------ */

/**
 * 锁定是否已到期（到期在下一次读写时失效）。
 */
function isHoldExpired(hold, at) {
  if (!hold || typeof hold !== 'object') return true;
  const expires = Date.parse(hold.expiresAt);
  if (!Number.isFinite(expires)) return true;
  const current = at === undefined ? now() : at;
  return expires <= current;
}

/**
 * 过滤出仍然有效的锁定。
 */
function activeHolds(holds, at) {
  if (!Array.isArray(holds)) return [];
  const current = at === undefined ? now() : at;
  return holds.filter((hold) => hold && typeof hold === 'object' && !isHoldExpired(hold, current));
}

/* ------------------------------------------------------------------ */
/* 出票 / 退票一致性                                                   */
/* ------------------------------------------------------------------ */

/**
 * 校验出票前置条件：锁定存在、未到期、未被使用过。
 * 重复出票（同一锁定已出票）抛 409。
 */
function assertHoldUsable(hold, orders, at) {
  if (!hold) throw conflict('锁定不存在或已失效', 'HOLD_NOT_FOUND');
  if (isHoldExpired(hold, at)) throw conflict('锁定已到期', 'HOLD_EXPIRED');
  const list = Array.isArray(orders) ? orders : [];
  const duplicated = list.some(
    (order) => order && order.holdId && order.holdId === hold.id && order.status !== 'refunded'
  );
  if (duplicated) throw conflict('该锁定已出票，不能重复出票', 'DUPLICATE_ORDER');
  return true;
}

/**
 * 校验退票前置条件：订单存在且状态为已出票。
 */
function assertOrderRefundable(order) {
  if (!order) throw conflict('订单不存在', 'ORDER_NOT_FOUND');
  if (order.status === 'refunded') throw conflict('订单已退票', 'ALREADY_REFUNDED');
  if (order.status !== 'issued') throw conflict('订单状态不可退票', 'ORDER_NOT_REFUNDABLE');
  return true;
}

/**
 * 退票后座位应恢复为 free，可再次出售。
 */
function releaseSeatsForOrder(seats, order) {
  if (!Array.isArray(seats) || !order) return [];
  const released = [];
  const seatIds = new Set(order.seatIds || []);
  for (const seat of seats) {
    if (!seat || !seatIds.has(seat.id)) continue;
    if (seat.showId !== order.showId) continue;
    seat.status = 'free';
    delete seat.holdId;
    delete seat.orderId;
    released.push(seat.label);
  }
  return released;
}

module.exports = {
  SEAT_STATUSES,
  ConsistencyError,
  now,
  serializedWrite,
  drain,
  seatKey,
  isSeatStatus,
  isSeatAvailable,
  findConflicts,
  assertSeatsAvailable,
  isHoldExpired,
  activeHolds,
  assertHoldUsable,
  assertOrderRefundable,
  releaseSeatsForOrder,
};

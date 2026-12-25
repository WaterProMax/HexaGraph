'use strict';

/**
 * 选座与锁定服务（M2，提供 C3 / C4）。
 *
 * - createHold({ showId, name, seats })：
 *   校验昵称（去首尾空格后 1–20 字）与座号数组（去重前提交，拒绝重复、
 *   越界、超限、空值），按座号重新计价，整组原子锁定 180 秒，返回随机
 *   凭据、金额与绝对到期时间；冲突抛 409 且不占用任何部分座位。
 * - releaseHold(id)：凭凭据释放，返回 { released }；未知凭据抛 404。
 * - 到期即使无人刷新，也在下一次读写时失效（惰性清理）。
 *
 * 依赖：
 * - C2（lib/shows.js）读取座位图与票价。
 * - C8（lib/clock.js）提供可控时钟 now() 与串行写入口 serializedWrite()。
 *   若该模块尚未就绪，回退到本地实现（Date.now + 进程内串行队列），
 *   保证本模块可独立工作。
 *
 * 数据目录由 lib/store.js 解析（HEXAGRAPH_DATA_DIR 优先），本模块不写死路径。
 */

const crypto = require('node:crypto');

const store = require('./store');
const shows = require('./shows');

const HOLDS_COLLECTION = 'holds';
const HOLD_TTL_MS = 180 * 1000;
const MAX_SEATS = 4;
const NAME_MIN = 1;
const NAME_MAX = 20;

class HoldsError extends Error {
  constructor(message, statusCode, code) {
    super(message);
    this.name = 'HoldsError';
    this.statusCode = statusCode;
    this.code = code || 'HOLDS_ERROR';
  }
}

function badRequest(message) {
  return new HoldsError(message, 400, 'BAD_REQUEST');
}

function conflict(message) {
  return new HoldsError(message, 409, 'SEAT_CONFLICT');
}

function notFound(message) {
  return new HoldsError(message, 404, 'NOT_FOUND');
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
/* 校验                                                                */
/* ------------------------------------------------------------------ */

function normalizeName(name) {
  if (typeof name !== 'string') throw badRequest('请输入昵称');
  const trimmed = name.trim();
  if (trimmed.length < NAME_MIN) throw badRequest('请输入昵称');
  if (trimmed.length > NAME_MAX) throw badRequest('昵称最多 20 字');
  return trimmed;
}

/**
 * 座号数组校验：去重前提交，拒绝空值、重复、越界、超限。
 * 返回规范化后的座位标签数组（保持提交顺序）。
 */
function normalizeSeatLabels(rawSeats) {
  if (!Array.isArray(rawSeats)) throw badRequest('座号必须是数组');
  if (rawSeats.length === 0) throw badRequest('请选择座位');
  if (rawSeats.length > MAX_SEATS) throw badRequest(`一次最多选择 ${MAX_SEATS} 个座位`);

  const labels = [];
  const seen = new Set();
  for (const raw of rawSeats) {
    if (raw === null || raw === undefined) throw badRequest('座号不能为空');
    if (typeof raw !== 'string') throw badRequest('座号格式非法');
    const label = raw.trim().toUpperCase();
    if (!label) throw badRequest('座号不能为空');
    if (!/^[A-F][1-8]$/.test(label)) throw badRequest(`座号越界：${raw}`);
    if (seen.has(label)) throw badRequest(`座号重复：${label}`);
    seen.add(label);
    labels.push(label);
  }
  return labels;
}

/* ------------------------------------------------------------------ */
/* 数据读写                                                            */
/* ------------------------------------------------------------------ */

function readHolds(options) {
  const value = store.readCollection(HOLDS_COLLECTION, [], options);
  if (!Array.isArray(value)) {
    throw new HoldsError('锁定数据格式非法', 500, 'INVALID_DATA');
  }
  return value;
}

function writeHolds(holds, options) {
  return store.writeCollection(HOLDS_COLLECTION, holds, options);
}

function isExpired(hold, at) {
  const expires = Date.parse(hold.expiresAt);
  if (!Number.isFinite(expires)) return true;
  return expires <= at;
}

/**
 * 惰性清理：移除已到期的锁定，并把其占用的座位恢复为 free。
 * 返回清理后的 holds 数组（原地修改）。
 */
function purgeExpired(holds, seatList, at) {
  const active = [];
  const expiredSeatIds = new Set();
  for (const hold of holds) {
    if (!hold || typeof hold !== 'object') continue;
    if (isExpired(hold, at)) {
      for (const seatId of hold.seatIds || []) expiredSeatIds.add(seatId);
    } else {
      active.push(hold);
    }
  }
  if (expiredSeatIds.size > 0) {
    for (const seat of seatList) {
      if (expiredSeatIds.has(seat.id) && seat.status === 'held') {
        seat.status = 'free';
        delete seat.holdId;
      }
    }
  }
  return active;
}

function newHoldId() {
  return crypto.randomBytes(16).toString('hex');
}

/**
 * 一次落盘：座位与锁定同时写入。
 *
 * 若 store 支持原子多集合写入（writeCollections / writeMany），优先使用，
 * 避免「座位已 held 但 holds 缺失」的中间态；否则退化为顺序写入，并在
 * 第二次写失败时回滚第一次写入，保证不留下不一致状态。
 */
function persistSeatsAndHolds(seatList, holds, options) {
  if (typeof store.writeCollections === 'function') {
    return store.writeCollections(
      [
        [shows.SEATS_COLLECTION, seatList],
        [HOLDS_COLLECTION, holds],
      ],
      options
    );
  }
  if (typeof store.writeMany === 'function') {
    return store.writeMany(
      {
        [shows.SEATS_COLLECTION]: seatList,
        [HOLDS_COLLECTION]: holds,
      },
      options
    );
  }

  const previousSeats = shows.readSeats(options);
  const previousHolds = readHolds(options);
  shows.writeSeats(seatList, options);
  try {
    writeHolds(holds, options);
  } catch (error) {
    try {
      shows.writeSeats(previousSeats, options);
      writeHolds(previousHolds, options);
    } catch (_) {
      // 回滚失败时保留原始错误，交由上层报告。
    }
    throw error;
  }
  return undefined;
}

/* ------------------------------------------------------------------ */
/* C3：创建锁定                                                        */
/* ------------------------------------------------------------------ */

/**
 * 创建锁定。返回 { holdId, amount, expiresAt, showId, name, seats }。
 * 校验失败抛 400；座位冲突抛 409（不占用任何部分座位）。
 */
function createHold(input, options) {
  const payload = input && typeof input === 'object' ? input : {};
  const showId = shows.normalizeShowId(payload.showId);
  const name = normalizeName(payload.name);
  const labels = normalizeSeatLabels(payload.seats);

  return serializedWrite(() => {
    const show = shows.findShow(showId, options);
    const at = now();

    const allSeats = shows.readSeats(options);
    const holds = purgeExpired(readHolds(options), allSeats, at);

    const byLabel = new Map();
    for (const seat of allSeats) {
      if (seat && seat.showId === show.id) byLabel.set(seat.label, seat);
    }

    const chosen = [];
    for (const label of labels) {
      const seat = byLabel.get(label);
      if (!seat) throw badRequest(`座号越界：${label}`);
      if (seat.status === 'sold') throw conflict(`座位已售出：${label}`);
      if (seat.status === 'held') throw conflict(`座位已被锁定：${label}`);
      chosen.push(seat);
    }

    // 按座号重新计价（不信任客户端金额）。
    const amount = chosen.reduce((sum, seat) => sum + Number(seat.price || 0), 0);

    const holdId = newHoldId();
    const expiresAt = new Date(at + HOLD_TTL_MS).toISOString();
    const seatIds = chosen.map((seat) => seat.id);

    for (const seat of chosen) {
      seat.status = 'held';
      seat.holdId = holdId;
    }

    holds.push({
      id: holdId,
      showId: show.id,
      name,
      seatIds,
      seatLabels: chosen.map((seat) => seat.label),
      amount,
      createdAt: new Date(at).toISOString(),
      expiresAt,
    });

    persistSeatsAndHolds(allSeats, holds, options);

    return {
      holdId,
      amount,
      expiresAt,
      showId: show.id,
      name,
      seats: chosen.map((seat) => seat.label),
    };
  });
}

/* ------------------------------------------------------------------ */
/* C4：释放锁定                                                        */
/* ------------------------------------------------------------------ */

/**
 * 凭凭据释放锁定。返回 { released: true }；未知凭据抛 404。
 * 已到期的锁定在下一次读写时失效，此时释放同样返回 released: true，
 * 并顺带清理该锁占用的座位（即使此前无人触发惰性清理）。
 */
function releaseHold(id, options) {
  if (typeof id !== 'string' || !id.trim()) throw badRequest('锁凭据不能为空');
  const holdId = id.trim();

  return serializedWrite(() => {
    const at = now();
    const allSeats = shows.readSeats(options);
    const holds = readHolds(options);

    const target = holds.find((hold) => hold && hold.id === holdId);
    if (!target) throw notFound(`锁凭据不存在：${holdId}`);

    const expired = isExpired(target, at);
    const remaining = holds.filter((hold) => hold && hold.id !== holdId);

    if (!expired) {
      const seatIds = new Set(target.seatIds || []);
      for (const seat of allSeats) {
        if (seatIds.has(seat.id) && seat.status === 'held' && seat.holdId === holdId) {
          seat.status = 'free';
          delete seat.holdId;
        }
      }
    }

    // 无论是否已到期，都顺带清理其它到期锁，保持座位状态一致。
    const active = purgeExpired(remaining, allSeats, at);

    persistSeatsAndHolds(allSeats, active, options);
    return { released: true, holdId, expired };
  });
}

/**
 * 读取锁定（惰性清理到期项）。未知或已过期返回 null。
 */
function getHold(id, options) {
  if (typeof id !== 'string' || !id.trim()) throw badRequest('锁凭据不能为空');
  const holdId = id.trim();
  const at = now();
  const allSeats = shows.readSeats(options);
  const holds = readHolds(options);
  const active = purgeExpired(holds, allSeats, at);
  if (active.length !== holds.length) {
    persistSeatsAndHolds(allSeats, active, options);
  }
  const hold = active.find((item) => item && item.id === holdId);
  return hold || null;
}

/**
 * 清理所有到期锁定（供其他模块在读写前调用）。
 */
function purgeExpiredHolds(options) {
  return serializedWrite(() => {
    const at = now();
    const allSeats = shows.readSeats(options);
    const holds = readHolds(options);
    const active = purgeExpired(holds, allSeats, at);
    if (active.length !== holds.length) {
      persistSeatsAndHolds(allSeats, active, options);
    }
    return active;
  });
}

module.exports = {
  HOLDS_COLLECTION,
  HOLD_TTL_MS,
  MAX_SEATS,
  NAME_MIN,
  NAME_MAX,
  HoldsError,
  normalizeName,
  normalizeSeatLabels,
  createHold,
  releaseHold,
  getHold,
  purgeExpired,
  purgeExpiredHolds,
  readHolds,
  writeHolds,
};

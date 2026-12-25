'use strict';

/**
 * 场次与座位图数据服务（M1，提供 C1 / C2）。
 *
 * - 首次缺文件时用 lib/seed.js 初始化 shows / seats 两个集合。
 * - listShows() 返回影片、固定展期日序（第 1 天/第 2 天）、14:00 与 19:30
 *   场次及默认场标识。
 * - getSeats(showId) 返回该场 A–F 排 × 1–8 座座位及其状态 free/held/sold
 *   与票价（A/B 48 元，其余 68 元）；非法 id 抛 400，未知场次抛 404。
 *
 * 数据目录由 lib/store.js 解析（HEXAGRAPH_DATA_DIR 优先），本模块不写死路径。
 */

const store = require('./store');
const seed = require('./seed');

const SHOWS_COLLECTION = 'shows';
const SEATS_COLLECTION = 'seats';

const VALID_STATUSES = ['free', 'held', 'sold'];

class ShowsError extends Error {
  constructor(message, statusCode, code) {
    super(message);
    this.name = 'ShowsError';
    this.statusCode = statusCode;
    this.code = code || 'SHOWS_ERROR';
  }
}

function badRequest(message) {
  return new ShowsError(message, 400, 'BAD_REQUEST');
}

function notFound(message) {
  return new ShowsError(message, 404, 'NOT_FOUND');
}

function normalizeShowId(id) {
  if (typeof id !== 'string') throw badRequest('场次标识必须是字符串');
  const trimmed = id.trim();
  if (!trimmed) throw badRequest('场次标识不能为空');
  if (!/^[A-Za-z0-9_-]{1,64}$/.test(trimmed)) throw badRequest('场次标识格式非法');
  return trimmed;
}

function readShows(options) {
  const value = store.readCollection(SHOWS_COLLECTION, seed.initialShows, options);
  if (!Array.isArray(value)) {
    throw new ShowsError('场次数据格式非法', 500, 'INVALID_DATA');
  }
  return value;
}

function readSeats(options) {
  const value = store.readCollection(SEATS_COLLECTION, seed.initialSeats, options);
  if (!Array.isArray(value)) {
    throw new ShowsError('座位数据格式非法', 500, 'INVALID_DATA');
  }
  return value;
}

function writeSeats(seats, options) {
  return store.writeCollection(SEATS_COLLECTION, seats, options);
}

function writeShows(shows, options) {
  return store.writeCollection(SHOWS_COLLECTION, shows, options);
}

function isSold(seat) {
  return seat.status === 'sold';
}

function isHeld(seat) {
  return seat.status === 'held';
}

/**
 * 余座统计：free 为可售座位数。
 */
function summarizeSeats(seats) {
  let free = 0;
  let held = 0;
  let sold = 0;
  for (const seat of seats) {
    if (seat.status === 'sold') sold += 1;
    else if (seat.status === 'held') held += 1;
    else free += 1;
  }
  return { total: seats.length, free, held, sold };
}

/**
 * C1：场次列表（含默认场标识与余座统计）。
 */
function listShows(options) {
  const shows = readShows(options);
  const seats = readSeats(options);
  const byShow = new Map();
  for (const seat of seats) {
    if (!byShow.has(seat.showId)) byShow.set(seat.showId, []);
    byShow.get(seat.showId).push(seat);
  }
  const defaultId = defaultShowId(shows);
  return shows.map((show) => {
    const showSeats = byShow.get(show.id) || [];
    return {
      ...show,
      isDefault: show.id === defaultId,
      seatCount: showSeats.length,
      availability: summarizeSeats(showSeats),
    };
  });
}

/**
 * 默认场：首片首日 14:00；数据缺失时回退到 seed 的默认场标识。
 */
function defaultShowId(shows) {
  const list = Array.isArray(shows) ? shows : readShows();
  const flagged = list.find((show) => show && show.isDefault);
  if (flagged) return flagged.id;
  const first = list.find((show) => show && show.dayIndex === 1 && show.time === '14:00');
  if (first) return first.id;
  return seed.defaultShowId();
}

function getDefaultShow(options) {
  const shows = listShows(options);
  const id = defaultShowId(shows);
  return shows.find((show) => show.id === id) || null;
}

function findShow(id, options) {
  const showIdValue = normalizeShowId(id);
  const shows = readShows(options);
  const show = shows.find((item) => item && item.id === showIdValue);
  if (!show) throw notFound(`场次不存在：${showIdValue}`);
  return show;
}

/**
 * C2：某场座位图（按排、座号排序）。
 */
function getSeats(id, options) {
  const show = findShow(id, options);
  const seats = readSeats(options).filter((seat) => seat && seat.showId === show.id);
  seats.sort((a, b) => {
    if (a.row !== b.row) return a.row < b.row ? -1 : 1;
    return a.number - b.number;
  });
  return {
    show: {
      id: show.id,
      title: show.title,
      dayLabel: show.dayLabel,
      time: show.time,
      isDefault: show.isDefault === true,
    },
    rows: seed.ROWS,
    seatsPerRow: seed.SEATS_PER_ROW,
    aisleAfter: seed.AISLE_AFTER,
    availability: summarizeSeats(seats),
    seats,
  };
}

/**
 * 只返回座位数组（C2 的 seats 输出）。
 */
function listSeats(id, options) {
  return getSeats(id, options).seats;
}

/**
 * 更新某场座位状态（供锁定/出票/退票模块复用）。
 * 返回更新后的座位数组。
 */
function updateSeatStatuses(id, updates, options) {
  const show = findShow(id, options);
  if (!Array.isArray(updates)) throw badRequest('座位更新必须是数组');
  const seats = readSeats(options);
  const index = new Map();
  for (const seat of seats) index.set(seat.id, seat);
  for (const update of updates) {
    if (!update || typeof update !== 'object') throw badRequest('座位更新项非法');
    const seat = index.get(update.seatId);
    if (!seat || seat.showId !== show.id) {
      throw notFound(`座位不存在：${String(update.seatId)}`);
    }
    if (update.status !== undefined) {
      if (!VALID_STATUSES.includes(update.status)) throw badRequest('座位状态非法');
      seat.status = update.status;
    }
    if (update.holdId !== undefined) {
      if (update.holdId === null) delete seat.holdId;
      else seat.holdId = update.holdId;
    }
    if (update.orderId !== undefined) {
      if (update.orderId === null) delete seat.orderId;
      else seat.orderId = update.orderId;
    }
    if (update.soldTo !== undefined) {
      if (update.soldTo === null) delete seat.soldTo;
      else seat.soldTo = update.soldTo;
    }
  }
  writeSeats(seats, options);
  return seats.filter((seat) => seat.showId === show.id);
}

/**
 * 确保数据已初始化（首次缺文件时写入 seed 数据）。
 */
function ensureInitialized(options) {
  const shows = readShows(options);
  const seats = readSeats(options);
  return { shows: shows.length, seats: seats.length };
}

module.exports = {
  SHOWS_COLLECTION,
  SEATS_COLLECTION,
  VALID_STATUSES,
  ShowsError,
  normalizeShowId,
  readShows,
  readSeats,
  writeShows,
  writeSeats,
  isSold,
  isHeld,
  summarizeSeats,
  listShows,
  defaultShowId,
  getDefaultShow,
  findShow,
  getSeats,
  listSeats,
  updateSeatStatuses,
  ensureInitialized,
};

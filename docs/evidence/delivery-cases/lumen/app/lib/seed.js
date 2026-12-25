'use strict';

/**
 * 首次缺文件时的初始化数据（固定展期，不依赖本机日期）。
 *
 * - 三部影片：《潮汐之后》《高架夜行》《风的背面》
 * - 每片连续两天：第 1 天 / 第 2 天
 * - 每天两场：14:00 / 19:30
 * - 每场 A–F 排 × 1–8 座，中间留过道（第 4/5 座之间）
 * - A/B 排每座 48 元，其余 68 元
 * - 默认场（首片首日 14:00）A1 已售给示例观众，其余座位空闲
 */

const DAY_LABELS = ['第 1 天', '第 2 天'];
const SHOW_TIMES = ['14:00', '19:30'];
const ROWS = ['A', 'B', 'C', 'D', 'E', 'F'];
const SEATS_PER_ROW = 8;
const AISLE_AFTER = 4;
const PREMIUM_ROWS = ['A', 'B'];
const PREMIUM_PRICE = 48;
const STANDARD_PRICE = 68;
const SAMPLE_VIEWER = '示例观众';

const MOVIES = [
  {
    title: '潮汐之后',
    durationMinutes: 118,
    genre: '剧情',
    blurb: '潮水退去，旧日秘密浮出水面。',
  },
  {
    title: '高架夜行',
    durationMinutes: 104,
    genre: '悬疑',
    blurb: '末班高架列车载着不肯下车的人。',
  },
  {
    title: '风的背面',
    durationMinutes: 96,
    genre: '动画',
    blurb: '追着风跑的少年，终于看见了风的背面。',
  },
];

function pad2(value) {
  return String(value).padStart(2, '0');
}

function showId(movieIndex, dayIndex, timeIndex) {
  return `m${movieIndex + 1}-d${dayIndex + 1}-t${timeIndex + 1}`;
}

function seatId(showIdValue, row, number) {
  return `${showIdValue}-${row}${number}`;
}

function priceForRow(row) {
  return PREMIUM_ROWS.includes(row) ? PREMIUM_PRICE : STANDARD_PRICE;
}

/**
 * 生成座位图（不含状态，状态由调用方按场次填充）。
 */
function buildSeatLayout(showIdValue) {
  const seats = [];
  for (const row of ROWS) {
    for (let number = 1; number <= SEATS_PER_ROW; number += 1) {
      seats.push({
        id: seatId(showIdValue, row, number),
        showId: showIdValue,
        row,
        number,
        label: `${row}${number}`,
        price: priceForRow(row),
        aisleAfter: number === AISLE_AFTER,
        status: 'free',
      });
    }
  }
  return seats;
}

/**
 * 生成场次列表（C1）。默认场为首片首日 14:00。
 */
function buildShows() {
  const shows = [];
  MOVIES.forEach((movie, movieIndex) => {
    DAY_LABELS.forEach((dayLabel, dayIndex) => {
      SHOW_TIMES.forEach((time, timeIndex) => {
        const id = showId(movieIndex, dayIndex, timeIndex);
        shows.push({
          id,
          movieId: `movie-${movieIndex + 1}`,
          title: movie.title,
          durationMinutes: movie.durationMinutes,
          genre: movie.genre,
          blurb: movie.blurb,
          dayIndex: dayIndex + 1,
          dayLabel,
          time,
          dateLabel: dayLabel,
          isDefault: movieIndex === 0 && dayIndex === 0 && timeIndex === 0,
        });
      });
    });
  });
  return shows;
}

/**
 * 生成座位列表（C2）。默认场 A1 已售给示例观众。
 */
function buildSeats() {
  const shows = buildShows();
  const seats = [];
  for (const show of shows) {
    const layout = buildSeatLayout(show.id);
    for (const seat of layout) {
      if (show.isDefault && seat.row === 'A' && seat.number === 1) {
        seat.status = 'sold';
        seat.soldTo = SAMPLE_VIEWER;
      }
      seats.push(seat);
    }
  }
  return seats;
}

function defaultShowId() {
  return showId(0, 0, 0);
}

function initialShows() {
  return buildShows();
}

function initialSeats() {
  return buildSeats();
}

module.exports = {
  DAY_LABELS,
  SHOW_TIMES,
  ROWS,
  SEATS_PER_ROW,
  AISLE_AFTER,
  PREMIUM_ROWS,
  PREMIUM_PRICE,
  STANDARD_PRICE,
  SAMPLE_VIEWER,
  MOVIES,
  pad2,
  showId,
  seatId,
  priceForRow,
  buildSeatLayout,
  buildShows,
  buildSeats,
  defaultShowId,
  initialShows,
  initialSeats,
};

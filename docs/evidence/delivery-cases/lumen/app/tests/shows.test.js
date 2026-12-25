'use strict';

/**
 * T-10 场次与座位图测试（F1 / M1 / C1 / C2）。
 *
 * 使用临时数据目录（options.dataDir）验证：
 * - 首次启动初始化三部影片、每片连续两天、每天 14:00 / 19:30 两场
 * - 固定展期日序“第 1 天 / 第 2 天”，不依赖本机日期
 * - 默认场为首片首日 14:00
 * - 每场 A–F 排 × 1–8 座，中间留过道
 * - A/B 每座 48 元，其余 68 元
 * - 默认场 A1 已售给示例观众，其余座位空闲
 * - 余座统计与座位状态真实反映数据
 */

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const shows = require('../lib/shows');
const seed = require('../lib/seed');

const MOVIE_TITLES = ['潮汐之后', '高架夜行', '风的背面'];
const DAY_LABELS = ['第 1 天', '第 2 天'];
const SHOW_TIMES = ['14:00', '19:30'];
const ROWS = ['A', 'B', 'C', 'D', 'E', 'F'];

function makeTempDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'hexagraph-shows-'));
}

function withTempDir(fn) {
  const dir = makeTempDir();
  try {
    return fn(dir);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

test('首次启动在临时数据目录初始化三部影片，每片连续两天、每天两场', () => {
  withTempDir((dataDir) => {
    const options = { dataDir };
    const list = shows.listShows(options);

    assert.equal(list.length, 3 * 2 * 2, '应为 3 部影片 × 2 天 × 2 场 = 12 场');

    const titles = [...new Set(list.map((show) => show.title))];
    assert.deepEqual(titles, MOVIE_TITLES, '影片应为《潮汐之后》《高架夜行》《风的背面》');

    for (const title of MOVIE_TITLES) {
      const ofMovie = list.filter((show) => show.title === title);
      assert.equal(ofMovie.length, 4, `${title} 应有 4 场（2 天 × 2 场）`);
      assert.deepEqual(
        [...new Set(ofMovie.map((show) => show.dayLabel))].sort(),
        [...DAY_LABELS].sort(),
        `${title} 应覆盖第 1 天与第 2 天`
      );
      assert.deepEqual(
        [...new Set(ofMovie.map((show) => show.time))].sort(),
        [...SHOW_TIMES].sort(),
        `${title} 每天应有 14:00 与 19:30 两场`
      );
      for (const dayLabel of DAY_LABELS) {
        const times = ofMovie
          .filter((show) => show.dayLabel === dayLabel)
          .map((show) => show.time)
          .sort();
        assert.deepEqual(times, [...SHOW_TIMES].sort(), `${title} ${dayLabel} 场次时间不正确`);
      }
    }

    // 数据文件确实写入临时目录
    assert.ok(fs.existsSync(path.join(dataDir, 'shows.json')), '应在临时目录写入 shows.json');
    assert.ok(fs.existsSync(path.join(dataDir, 'seats.json')), '应在临时目录写入 seats.json');
  });
});

test('展期日序固定为“第 1 天 / 第 2 天”，不依赖本机日期', () => {
  withTempDir((dataDir) => {
    const list = shows.listShows({ dataDir });
    const dayLabels = [...new Set(list.map((show) => show.dayLabel))];
    assert.deepEqual(dayLabels.sort(), [...DAY_LABELS].sort());
    for (const show of list) {
      assert.ok(DAY_LABELS.includes(show.dayLabel), `日序应为固定标签，实际 ${show.dayLabel}`);
      assert.ok([1, 2].includes(show.dayIndex), `dayIndex 应为 1 或 2，实际 ${show.dayIndex}`);
      // 不得出现本机日期格式（如 2024-01-01）
      assert.ok(
        !/\d{4}-\d{2}-\d{2}/.test(String(show.dayLabel)),
        `日序不应包含具体日期：${show.dayLabel}`
      );
    }
  });
});

test('默认场为首片首日 14:00，且唯一', () => {
  withTempDir((dataDir) => {
    const options = { dataDir };
    const list = shows.listShows(options);
    const defaults = list.filter((show) => show.isDefault === true);
    assert.equal(defaults.length, 1, '默认场应唯一');

    const def = defaults[0];
    assert.equal(def.title, MOVIE_TITLES[0], '默认场应属于首片《潮汐之后》');
    assert.equal(def.dayLabel, DAY_LABELS[0], '默认场应为第 1 天');
    assert.equal(def.time, '14:00', '默认场应为 14:00');

    assert.equal(shows.defaultShowId(list), def.id);
    const viaGetter = shows.getDefaultShow(options);
    assert.ok(viaGetter, 'getDefaultShow 应返回默认场');
    assert.equal(viaGetter.id, def.id);
  });
});

test('每场 A–F 排、每排 1–8 座，中间留过道', () => {
  withTempDir((dataDir) => {
    const options = { dataDir };
    const list = shows.listShows(options);
    for (const show of list) {
      const seats = shows.listSeats(show.id, options);
      assert.equal(seats.length, ROWS.length * 8, `${show.id} 应有 48 个座位`);

      const rows = [...new Set(seats.map((seat) => seat.row))];
      assert.deepEqual(rows.sort(), [...ROWS].sort(), `${show.id} 排应为 A–F`);

      for (const row of ROWS) {
        const numbers = seats
          .filter((seat) => seat.row === row)
          .map((seat) => seat.number)
          .sort((a, b) => a - b);
        assert.deepEqual(numbers, [1, 2, 3, 4, 5, 6, 7, 8], `${show.id} ${row} 排座号应为 1–8`);
      }

      // 过道：第 4 座之后
      const aisleSeats = seats.filter((seat) => seat.aisleAfter === true);
      assert.equal(aisleSeats.length, ROWS.length, `${show.id} 每排应有一个过道标记`);
      for (const seat of aisleSeats) {
        assert.equal(seat.number, 4, `${show.id} ${seat.row} 排过道应在第 4 座之后`);
      }
    }
  });
});

test('票价：A/B 每座 48 元，其余 68 元', () => {
  withTempDir((dataDir) => {
    const options = { dataDir };
    const list = shows.listShows(options);
    for (const show of list) {
      const seats = shows.listSeats(show.id, options);
      for (const seat of seats) {
        const expected = seat.row === 'A' || seat.row === 'B' ? 48 : 68;
        assert.equal(seat.price, expected, `${show.id} ${seat.label} 票价应为 ${expected}`);
      }
    }
  });
});

test('默认场 A1 已售给示例观众，其余座位空闲', () => {
  withTempDir((dataDir) => {
    const options = { dataDir };
    const def = shows.getDefaultShow(options);
    assert.ok(def, '应存在默认场');

    const seats = shows.listSeats(def.id, options);
    const a1 = seats.find((seat) => seat.row === 'A' && seat.number === 1);
    assert.ok(a1, '默认场应存在 A1 座位');
    assert.equal(a1.status, 'sold', '默认场 A1 应为已售');
    assert.equal(a1.soldTo, '示例观众', '默认场 A1 应售给示例观众');

    const others = seats.filter((seat) => !(seat.row === 'A' && seat.number === 1));
    assert.equal(others.length, 47);
    for (const seat of others) {
      assert.equal(seat.status, 'free', `默认场 ${seat.label} 应为空闲`);
    }

    // 非默认场不应有已售座位
    const list = shows.listShows(options);
    for (const show of list) {
      if (show.id === def.id) continue;
      const otherSeats = shows.listSeats(show.id, options);
      assert.equal(
        otherSeats.filter((seat) => seat.status === 'sold').length,
        0,
        `${show.id} 不应有已售座位`
      );
    }
  });
});

test('C1 余座统计与 C2 座位状态一致，且反映真实数据变化', () => {
  withTempDir((dataDir) => {
    const options = { dataDir };
    const def = shows.getDefaultShow(options);

    const before = shows.listShows(options).find((show) => show.id === def.id);
    assert.equal(before.seatCount, 48);
    assert.deepEqual(before.availability, { total: 48, free: 47, held: 0, sold: 1 });

    const detail = shows.getSeats(def.id, options);
    assert.equal(detail.seats.length, 48);
    assert.deepEqual(detail.availability, { total: 48, free: 47, held: 0, sold: 1 });
    assert.deepEqual(detail.rows, ROWS);
    assert.equal(detail.seatsPerRow, 8);
    assert.equal(detail.aisleAfter, 4);

    // 修改座位状态后，余座统计应真实变化
    const target = detail.seats.find((seat) => seat.row === 'C' && seat.number === 3);
    shows.updateSeatStatuses(def.id, [{ seatId: target.id, status: 'held', holdId: 'hold-test' }], options);

    const after = shows.listShows(options).find((show) => show.id === def.id);
    assert.deepEqual(after.availability, { total: 48, free: 46, held: 1, sold: 1 });

    const afterSeats = shows.listSeats(def.id, options);
    const heldSeat = afterSeats.find((seat) => seat.id === target.id);
    assert.equal(heldSeat.status, 'held');
    assert.equal(heldSeat.holdId, 'hold-test');
  });
});

test('C2 非法场次标识返回 400，未知场次返回 404', () => {
  withTempDir((dataDir) => {
    const options = { dataDir };

    for (const badId of ['', '   ', 'bad id!', null, 42]) {
      assert.throws(
        () => shows.getSeats(badId, options),
        (err) => err && err.statusCode === 400,
        `非法标识 ${JSON.stringify(badId)} 应返回 400`
      );
    }

    assert.throws(
      () => shows.getSeats('m9-d9-t9', options),
      (err) => err && err.statusCode === 404,
      '未知场次应返回 404'
    );
  });
});

test('初始化数据不依赖本机日期，且重复读取保持稳定', () => {
  withTempDir((dataDir) => {
    const options = { dataDir };
    const first = shows.listShows(options);
    const second = shows.listShows(options);
    assert.deepEqual(
      second.map((show) => show.id),
      first.map((show) => show.id),
      '重复读取场次顺序应稳定'
    );

    const built = seed.buildShows();
    assert.equal(built.length, 12);
    assert.equal(seed.defaultShowId(), built.find((show) => show.isDefault).id);
  });
});

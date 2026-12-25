'use strict';

const { test } = require('node:test');
const assert = require('assert');
const { calculateLightPath } = require('../src/engine.js');
const { firstLevel } = require('../src/levels.js');

// ── 四向反射：斜镜与反斜镜 ──
test('引擎应正确计算光路', () => {
  const level = {
    size: [5, 5],
    source: { row: 3, col: 1, direction: 'right' },
    pieces: [
      { row: 3, col: 2, type: 'slimirror', orientation: '/' },
      { row: 1, col: 2, type: 'slimirror', orientation: '/' }
    ],
    crystals: [{ row: 1, col: 4 }],
    lighthouses: [{ row: 1, col: 5 }]
  };

  const result = calculateLightPath(level, {
    '3-2': '/',
    '1-2': '/'
  });

  // C1: segments record incident direction at each cell.
  // Light: source(3,1) right → (3,2) slimirror '/' (incident right, reflects up)
  //        → (2,2) up → (1,2) slimirror '/' (incident up, reflects right)
  //        → (1,3) right → (1,4) crystal → (1,5) lighthouse (absorbed)

  // Find segment entering slimirror (3,2) — incident direction is 'right'
  const segSlimirror = result.segments.find(s => s.row === 3 && s.col === 2);
  assert.ok(segSlimirror, '应有进入斜镜 (3,2) 的段');
  assert.equal(segSlimirror.direction, 'right', '进入斜镜的入射方向应为 right');

  // Find segment entering slimirror (1,2) — incident direction is 'up'
  const segSlimirror2 = result.segments.find(s => s.row === 1 && s.col === 2);
  assert.ok(segSlimirror2, '应有进入斜镜 (1,2) 的段');
  assert.equal(segSlimirror2.direction, 'up', '进入斜镜的入射方向应为 up');

  // The segment after reflection from first slimirror: (2,2) with direction 'up'
  const segAfterFirst = result.segments.find(s => s.row === 2 && s.col === 2);
  assert.ok(segAfterFirst, '应有斜镜反射后的段 (2,2)');
  assert.equal(segAfterFirst.direction, 'up', '斜镜反射后方向应为 up');

  // The segment after reflection from second slimirror: (1,3) with direction 'right'
  const segAfterSecond = result.segments.find(s => s.row === 1 && s.col === 3);
  assert.ok(segAfterSecond, '应有斜镜反射后的段 (1,3)');
  assert.equal(segAfterSecond.direction, 'right', '斜镜反射后方向应为 right');

  // Crystal and lighthouse should be lit (using engine's key format)
  assert.equal(result.lit['crystal-1-4'], true, '晶石 (1,4) 应点亮');
  assert.equal(result.lit['lighthouse-1-5'], true, '灯塔 (1,5) 应点亮');
  assert.equal(result.solved, true, '应通关');
});

// ── 分光器直射+反射汇合 ──
test('分光器直射+反射汇合', () => {
  const level = {
    size: [5, 5],
    source: { row: 3, col: 1, direction: 'right' },
    pieces: [
      { row: 3, col: 2, type: 'splitter', orientation: '/' },
      { row: 2, col: 2, type: 'slimirror', orientation: '/' },
      { row: 2, col: 4, type: 'slimirror', orientation: '/' }
    ],
    crystals: [{ row: 1, col: 4 }, { row: 3, col: 5 }],
    lighthouses: []
  };

  const result = calculateLightPath(level, {
    '3-2': '/',
    '2-2': '/',
    '2-4': '/'
  });

  // Splitter at (3,2) '/': straight continues right, reflected goes up (follows '/' rules)
  // Reflected: up→(2,2) '/' → reflect(up, '/') = 'right' → (2,3)→(2,4) '/' → reflect(right, '/') = 'up' → (1,4) crystal
  // Straight: right→(3,3)→(3,4)→(3,5) crystal
  assert.equal(result.lit['crystal-1-4'], true, '晶石 (1,4) 应点亮');
  assert.equal(result.lit['crystal-3-5'], true, '晶石 (3,5) 应点亮');
  assert.equal(result.solved, true, '应通关');
});

// ── 方向滤片通过/阻挡 ──
test('方向滤片通过/阻挡', () => {
  const level = {
    size: [5, 5],
    source: { row: 3, col: 1, direction: 'right' },
    pieces: [
      { row: 3, col: 2, type: 'slimirror', orientation: '/' },
      { row: 2, col: 2, type: 'slimirror', orientation: '/' },
      { row: 2, col: 3, type: 'filter', orientation: 'up' }
    ],
    crystals: [{ row: 1, col: 3 }],
    lighthouses: []
  };

  // Filter 'up' blocks right-going light → light stops at filter cell
  const result = calculateLightPath(level, {
    '3-2': '/',
    '2-2': '/',
    '2-3': 'up'
  });

  // C1: segments include source cell + intermediate cells + filter cell (incident segment), then stop
  // source(3,1) right → (3,2) '/' up → (2,2) '/' right → (2,3) filter 'up' blocked
  assert.equal(result.segments.length, 4, '应有 4 段：源格 + (3,2) + (2,2) + 滤片格入射段');
  assert.equal(result.solved, false, '滤片阻挡时应未通关');

  // Now rotate filter to 'right' so it passes
  const result2 = calculateLightPath(level, {
    '3-2': '/',
    '2-2': '/',
    '2-3': 'right'
  });

  // Light passes through filter: (2,3) right → (2,4)→(2,5)→out. Crystal at (1,3) not hit.
  assert.equal(result2.solved, false, '滤片通过但光路未达晶石时应未通关');
});

// ── 礁石挡光 ──
test('礁石挡光', () => {
  const level = {
    size: [5, 5],
    source: { row: 3, col: 1, direction: 'right' },
    pieces: [
      { row: 3, col: 2, type: 'reef', orientation: null }
    ],
    crystals: [{ row: 3, col: 4 }],
    lighthouses: []
  };

  const result = calculateLightPath(level, {});

  // C1: segments include source cell + reef cell (incident segment), then stop
  // source(3,1) right → (3,2) reef blocked
  assert.equal(result.segments.length, 2, '应有 2 段：源格段 + 礁石格入射段');
  assert.equal(result.solved, false, '礁石挡光时应未通关');
});

// ── 环路终止（四面镜循环） ──
test('环路终止（两面镜循环）', () => {
  const level = {
    size: [5, 5],
    source: { row: 3, col: 1, direction: 'right' },
    pieces: [
      { row: 3, col: 2, type: 'slimirror', orientation: '/' },
      { row: 2, col: 2, type: 'slimirror', orientation: '/' },
      { row: 2, col: 3, type: 'slimirror', orientation: '\\' },
      { row: 3, col: 3, type: 'slimirror', orientation: '\\' }
    ],
    crystals: [],
    lighthouses: []
  };

  // Four mirrors form a potential loop:
  // right→(3,2) '/' up→(2,2) '/' right→(2,3) '\' down→(3,3) '\' left→(3,2)
  // (3,2) visited with 'right', now entering from right with 'left' — new direction, continues:
  // (3,2) '/' with 'left' → reflect(left, '/') = 'down' → (4,2)→(5,2)→out
  // Engine must terminate via visited set.

  const result = calculateLightPath(level, {
    '3-2': '/',
    '2-2': '/',
    '2-3': '\\',
    '3-3': '\\'
  });

  // The key assertion: engine must terminate (not hang). If we got here, it terminated.
  assert.ok(Array.isArray(result.segments), '光路应正常终止，不挂起');
  assert.equal(result.solved, false, '循环无目标应未通关');
});

// ── 引擎应能正确判断点亮状态 ──
test('引擎应能正确判断点亮状态', () => {
  // firstLevel: source(3,1) right, reverse-slimirror(3,2) '\', reverse-slimirror(1,2) '\'
  // Engine treats reverse-slimirror same as slimirror for reflection.
  // '\': right→down. So initial: right→(3,2) '\' down→(4,2)→(5,2)→out. Not solved.
  const result = calculateLightPath(firstLevel, {
    '3-2': '\\',
    '1-2': '\\'
  });

  assert.equal(result.solved, false, '初始朝向应未通关');
  assert.equal(typeof result.solved, 'boolean', 'solved 应为布尔值');
  assert.equal(typeof result.lit, 'object', 'lit 应为对象');
  assert.ok(Array.isArray(result.segments), 'segments 应为数组');

  // Click (3,2): '\'→'/', (1,2): '\'→'/'
  // right→(3,2) '/' up→(2,2)→(1,2) '/' right→(1,3)→(1,4) crystal→(1,5) lighthouse. Solved!
  const result2 = calculateLightPath(firstLevel, {
    '3-2': '/',
    '1-2': '/'
  });

  assert.equal(result2.solved, true, '点击两个反斜镜后应通关');
  assert.equal(result2.lit['crystal-1-4'], true, '晶石 (1,4) 应点亮');
  assert.equal(result2.lit['lighthouse-1-5'], true, '灯塔 (1,5) 应点亮');
});

// ── 分光器双路同时点亮 ──
test('分光器双路同时点亮', () => {
  const level = {
    size: [5, 5],
    source: { row: 3, col: 1, direction: 'right' },
    pieces: [
      { row: 3, col: 2, type: 'splitter', orientation: '/' }
    ],
    crystals: [{ row: 2, col: 2 }, { row: 3, col: 4 }],
    lighthouses: []
  };

  const result = calculateLightPath(level, { '3-2': '/' });

  // Splitter '/': straight right→(3,3)→(3,4) crystal; reflected up→(2,2) crystal
  assert.equal(result.lit['crystal-2-2'], true, '反射路晶石 (2,2) 应点亮');
  assert.equal(result.lit['crystal-3-4'], true, '直射路晶石 (3,4) 应点亮');
  assert.equal(result.solved, true, '双路点亮应通关');
});
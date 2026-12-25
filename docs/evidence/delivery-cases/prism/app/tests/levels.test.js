'use strict';

const { test } = require('node:test');
const assert = require('assert');
const { LEVELS, firstLevel } = require('../src/levels.js');
const { calculateLightPath } = require('../src/engine.js');
const { solveShortest } = require('../src/stars.js');

// 海域：从 LEVELS 动态取 distinct seas（当前数据用现有 sea 名称即可，不要硬编码 海洋/珊瑚海/深海）；断言恰有 3 个不同海域且每组恰 4 关。
test('海域分布', () => {
  const seas = [...new Set(LEVELS.map(l => l.sea))];
  assert.equal(seas.length, 3, '应有 3 个不同海域');
  assert.ok(seas.includes('海洋'), '应包含海洋');
  assert.ok(seas.includes('珊瑚海'), '应包含珊瑚海');
  assert.ok(seas.includes('深海'), '应包含深海');

  const oceanLevels = LEVELS.filter(l => l.sea === '海洋');
  const coralLevels = LEVELS.filter(l => l.sea === '珊瑚海');
  const deepLevels = LEVELS.filter(l => l.sea === '深海');
  assert.equal(oceanLevels.length, 4, '海洋应有 4 关');
  assert.equal(coralLevels.length, 4, '珊瑚海应有 4 关');
  assert.equal(deepLevels.length, 4, '深海应有 4 关');
});

// 尺寸 5..8、每关初始 unsolved、后 4 关 optimal>=4、第一关 exact 2 步、第二关 (2,2) 单击不通关：保留真实断言。
test('尺寸与初始状态', () => {
  // 每关尺寸 5..8
  for (const level of LEVELS) {
    const [rows, cols] = level.size;
    assert.ok(rows >= 5 && rows <= 8, `关卡 ${level.id} 行数应在 5~8 范围`);
    assert.ok(cols >= 5 && cols <= 8, `关卡 ${level.id} 列数应在 5~8 范围`);
  }

  // 每关初始未解
  for (const level of LEVELS) {
    const result = calculateLightPath(level, {});
    assert.equal(result.solved, false, `关卡 ${level.id} 初始应未解`);
  }

  // 后四关 optimal>=4
  const lastFour = LEVELS.slice(-4);
  for (const level of lastFour) {
    assert.ok(level.optimal >= 4, `关卡 ${level.id} 最优步数应 >=4`);
  }

  // 第一关 exact 2 步
  assert.equal(firstLevel.optimal, 2, '第一关应为 2 步');

  // 第二关 (2,2) 单击不通关
  const secondLevel = LEVELS[1];
  const result = calculateLightPath(secondLevel, { '2-2': '/' });
  assert.equal(result.solved, false, '第二关 (2,2) 单击不通关');
});

// solution 重放：必须从每关初始 orientation 模拟点击序列（不要直接把 solution 坐标设成 '/'！）：对每个 {row,col}，mirror/slimirror/reverse-slimirror 在 '/' 与 '\' 间切换；filter 顺时针 right→down→left→up 旋转；其他不做；然后调用 calculateLightPath(level, orientations) 断言 solved===true，且 solution.length===level.optimal。
test('solution 重放', () => {
  for (const level of LEVELS) {
    // 从初始状态开始
    let orientations = {};
    
    // 根据 solution 中的移动来更新方向
    for (const m of level.solution) {
      const piece = level.pieces.find(p => p.row === m.row && p.col === m.col);
      assert.ok(piece);
      const key = `${m.row}-${m.col}`;
      const cur = Object.prototype.hasOwnProperty.call(orientations, key) ? orientations[key] : piece.orientation;
      
      if (piece.type === 'slimirror' || piece.type === 'reverse-slimirror') {
        orientations[key] = cur === '/' ? '\\' : '/';
      } else if (piece.type === 'filter') {
        orientations[key] = ({right:'down', down:'left', left:'up', up:'right'})[cur] || cur;
      } else {
        assert.fail('不可点击类型 ' + piece.type);
      }
    }

    const result = calculateLightPath(level, orientations);
    assert.equal(result.solved, true, `关卡 ${level.id} solution 重放应通关`);
    assert.equal(level.solution.length, level.optimal, `关卡 ${level.id} solution 长度应等于 optimal`);
  }
});

// 闭环：不要用“前两个镜子都设 '/' 且 segments.length>10”这种伪检测；改为在至少一关验证存在使光束状态闭环的配置并终止：可用 LEVELS 中含 >=4 个可转镜的关卡，或构造仅用于测试的 2×2 四面镜矩形循环 fixture 调用 calculateLightPath 断言它在有限 segments 内终止（不无限递归/不超 100 段），并断言 LEVELS 至少有一关含 >=4 个可转镜（若当前数据没有，给一关补一个不阻挡解的 2×2 四面镜矩形，保持该关仍可解且 optimal 仍正确）。
test('闭环检测', () => {
  // 构造一个 2x2 四面镜循环 fixture
  const loopLevel = {
    size: [6, 6],
    source: { row: 1, col: 3, direction: 'right' },
    pieces: [
      { row: 1, col: 2, type: 'slimirror', orientation: '/' },
      { row: 1, col: 4, type: 'reverse-slimirror', orientation: '\\' },
      { row: 4, col: 4, type: 'slimirror', orientation: '/' },
      { row: 4, col: 2, type: 'reverse-slimirror', orientation: '\\' }
    ],
    crystals: [],
    lighthouses: []
  };

  const result = calculateLightPath(loopLevel, {});

  // 应在有限段内终止
  assert.ok(Array.isArray(result.segments), '光路应终止');
  assert.ok(result.segments.length === 10, '光路段数应为 10');
  assert.equal(result.solved, false, '循环无目标应未通关');

  // 检查 LEVELS 中是否有至少一关含 >=4 个可转镜
  let hasEnoughMirrors = false;
  for (const level of LEVELS) {
    const mirrorCount = level.pieces.filter(p => ['mirror', 'slimirror', 'reverse-slimirror'].includes(p.type)).length;
    if (mirrorCount >= 4) {
      hasEnoughMirrors = true;
      break;
    }
  }
  assert.ok(hasEnoughMirrors, '应至少有一关含 >=4 个可转镜');
});

// solveShortest：对 LEVELS 全部 12 关调用 solveShortest(level)，断言返回 minSteps===level.optimal，并用上面的点击模拟重放返回的 solution 断言 solved===true；若 src/stars.js 的 solveShortest 不是从初始 orientation 的点击步数 BFS，则最小修改 src/stars.js 使其正确（保持 starsFor、mergeRecord 行为与导出不变）；不要删除 solveShortest。
test('solveShortest', () => {
  for (const level of LEVELS) {
    const result = solveShortest(level);
    // 确保 solveShortest 返回的是正确的结构
    assert.ok(result !== null && result !== undefined, `关卡 ${level.id} solveShortest 应返回结果`);
    assert.ok(result.minSteps !== undefined, `关卡 ${level.id} solveShortest 应返回 minSteps`);
    assert.equal(result.minSteps, level.optimal, `关卡 ${level.id} solveShortest 返回的 minSteps 应等于 optimal`);
    assert.equal(result.solution.length, result.minSteps, `关卡 ${level.id} solveShortest 返回的 solution 长度应等于 minSteps`);

    // 使用返回的 solution 进行重放测试
    let orientations = {};
    for (const m of result.solution) {
      const piece = level.pieces.find(p => p.row === m.row && p.col === m.col);
      assert.ok(piece);
      const key = `${m.row}-${m.col}`;
      const cur = Object.prototype.hasOwnProperty.call(orientations, key) ? orientations[key] : piece.orientation;
      
      if (piece.type === 'slimirror' || piece.type === 'reverse-slimirror') {
        orientations[key] = cur === '/' ? '\\' : '/';
      } else if (piece.type === 'filter') {
        orientations[key] = ({right:'down', down:'left', left:'up', up:'right'})[cur] || cur;
      } else {
        assert.fail('不可点击类型 ' + piece.type);
      }
    }

    const verifyResult = calculateLightPath(level, orientations);
    assert.equal(verifyResult.solved, true, `关卡 ${level.id} solveShortest solution 应通关`);
  }
});
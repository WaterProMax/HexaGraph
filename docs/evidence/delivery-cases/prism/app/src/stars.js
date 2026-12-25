'use strict';

const { calculateLightPath } = require('./engine.js');

// BFS 搜索最短解
function solveShortest(level) {
  // 获取所有可转件
  const movablePieces = level.pieces.filter(p => 
    p.type === 'slimirror' || 
    p.type === 'reverse-slimirror' || 
    p.type === 'filter'
  );

  // 如果可转件超过4个，返回null
  if (movablePieces.length > 4) {
    return null;
  }

  // BFS 队列，存储状态：{ orientations, path }
  const queue = [{
    orientations: {},
    path: []
  }];

  // 记录已访问的状态，防止重复计算
  const visited = new Set();

  while (queue.length > 0) {
    const { orientations, path } = queue.shift();

    // 如果路径长度超过可转件数，剪枝
    if (path.length > movablePieces.length) {
      continue;
    }

    // 检查是否已访问过此状态
    const stateKey = JSON.stringify({ orientations: orientations });
    if (visited.has(stateKey)) {
      continue;
    }
    visited.add(stateKey);

    // 计算当前光路
    const result = calculateLightPath(level, orientations);

    // 如果已通关，返回结果
    if (result.solved) {
      return {
        minSteps: path.length,
        solution: path
      };
    }

    // 如果路径长度已达上限，不再扩展
    if (path.length >= movablePieces.length) {
      continue;
    }

    // 为每个可转件生成新的状态
    for (const piece of movablePieces) {
      const key = `${piece.row}-${piece.col}`;
      const currentOrientation = orientations[key] || piece.orientation;

      let newOrientations = { ...orientations };
      let newPath = [...path];

      if (piece.type === 'slimirror' || piece.type === 'reverse-slimirror') {
        // 镜子在 '/' 和 '\' 之间切换
        newOrientations[key] = currentOrientation === '/' ? '\\' : '/';
      } else if (piece.type === 'filter') {
        // 滤片顺时针旋转
        const directions = ['right', 'down', 'left', 'up'];
        const currentIndex = directions.indexOf(currentOrientation);
        const newIndex = (currentIndex + 1) % directions.length;
        newOrientations[key] = directions[newIndex];
      }

      newPath.push({ row: piece.row, col: piece.col });

      queue.push({
        orientations: newOrientations,
        path: newPath
      });
    }
  }

  // 无解
  return null;
}

// 为关卡计算星级
function starsFor(level, moves) {
  const diff = moves - level.optimal;
  if (diff <= 0) return 3;
  if (diff <= 2) return 2;
  return 1;
}

// 合并记录
function mergeRecord(levelId, moves, stars) {
  // 实现细节暂略
  return { levelId, moves, stars };
}

module.exports = { solveShortest, starsFor, mergeRecord };
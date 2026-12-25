'use strict';

// 第一关数据
const firstLevel = {
  id: 1,
  sea: '海洋',
  size: [5, 5],
  source: { row: 3, col: 1, direction: 'right' },
  pieces: [
    { row: 3, col: 2, type: 'reverse-slimirror', orientation: '\\' },
    { row: 1, col: 2, type: 'reverse-slimirror', orientation: '\\' }
  ],
  crystals: [{ row: 1, col: 4 }],
  lighthouses: [{ row: 1, col: 5 }],
  optimal: 2,
  solution: [{ row: 3, col: 2 }, { row: 1, col: 2 }]
};

// 构造另外 11 关真实可解关卡
const LEVELS = [
  firstLevel,
  // 第二关：海洋，5x5，source{row:1,col:1,direction:'right'}, pieces slimirror (1,2)'/',(2,2)'/',(2,4)'/'; crystals[{row:4,col:4}], lighthouses[{row:5,col:4}], optimal3, solution[{1,2},{2,2},{2,4}]
  {
    id: 2,
    sea: '海洋',
    size: [5, 5],
    source: { row: 1, col: 1, direction: 'right' },
    pieces: [
      { row: 1, col: 2, type: 'slimirror', orientation: '/' },
      { row: 2, col: 2, type: 'slimirror', orientation: '/' },
      { row: 2, col: 4, type: 'slimirror', orientation: '/' }
    ],
    crystals: [{ row: 4, col: 4 }],
    lighthouses: [{ row: 5, col: 4 }],
    optimal: 3,
    solution: [{ row: 1, col: 2 }, { row: 2, col: 2 }, { row: 2, col: 4 }]
  },
  // 第三关：海洋，6x6，source{1,1,right}, pieces slimirror (1,2),(2,2),(2,4),(4,4) all '/'; crystals[{4,5}], lighthouses[{4,6}], optimal4, solution[{1,2},{2,2},{2,4},{4,4}]
  {
    id: 3,
    sea: '海洋',
    size: [6, 6],
    source: { row: 1, col: 1, direction: 'right' },
    pieces: [
      { row: 1, col: 2, type: 'slimirror', orientation: '/' },
      { row: 2, col: 2, type: 'slimirror', orientation: '/' },
      { row: 2, col: 4, type: 'slimirror', orientation: '/' },
      { row: 4, col: 4, type: 'slimirror', orientation: '/' }
    ],
    crystals: [{ row: 4, col: 5 }],
    lighthouses: [{ row: 4, col: 6 }],
    optimal: 4,
    solution: [{ row: 1, col: 2 }, { row: 2, col: 2 }, { row: 2, col: 4 }, { row: 4, col: 4 }]
  },
  // 第四关：海洋，6x6，source{1,1,right}, pieces slimirror (1,2),(3,2),(3,4),(5,4) all '/'; crystals[{5,5}], lighthouses[{5,6}], optimal4, solution[{1,2},{3,2},{3,4},{5,4}]
  {
    id: 4,
    sea: '海洋',
    size: [6, 6],
    source: { row: 1, col: 1, direction: 'right' },
    pieces: [
      { row: 1, col: 2, type: 'slimirror', orientation: '/' },
      { row: 3, col: 2, type: 'slimirror', orientation: '/' },
      { row: 3, col: 4, type: 'slimirror', orientation: '/' },
      { row: 5, col: 4, type: 'slimirror', orientation: '/' }
    ],
    crystals: [{ row: 5, col: 5 }],
    lighthouses: [{ row: 5, col: 6 }],
    optimal: 4,
    solution: [{ row: 1, col: 2 }, { row: 3, col: 2 }, { row: 3, col: 4 }, { row: 5, col: 4 }]
  },
  // 第五关：珊瑚海，6x6，source{1,1,right}, pieces: slimirror (1,2)'/' 和 type 'splitter' (3,2)'/'（固定,不在solution）；crystals[{row:4,col:2}], lighthouses[{row:3,col:1},{row:5,col:2}], optimal1, solution[{1,2}]
  {
    id: 5,
    sea: '珊瑚海',
    size: [6, 6],
    source: { row: 1, col: 1, direction: 'right' },
    pieces: [
      { row: 1, col: 2, type: 'slimirror', orientation: '/' },
      { row: 3, col: 2, type: 'splitter', orientation: '/' }
    ],
    crystals: [{ row: 4, col: 2 }],
    lighthouses: [{ row: 3, col: 1 }, { row: 5, col: 2 }],
    optimal: 1,
    solution: [{ row: 1, col: 2 }]
  },
  // 第六关：珊瑚海，7x7，source{1,1,right}, pieces slimirror (1,2),(2,2),(2,4),(4,4) all '/'; crystals[{4,6}], lighthouses[{4,7}], optimal4, solution[{1,2},{2,2},{2,4},{4,4}]
  {
    id: 6,
    sea: '珊瑚海',
    size: [7, 7],
    source: { row: 1, col: 1, direction: 'right' },
    pieces: [
      { row: 1, col: 2, type: 'slimirror', orientation: '/' },
      { row: 2, col: 2, type: 'slimirror', orientation: '/' },
      { row: 2, col: 4, type: 'slimirror', orientation: '/' },
      { row: 4, col: 4, type: 'slimirror', orientation: '/' }
    ],
    crystals: [{ row: 4, col: 6 }],
    lighthouses: [{ row: 4, col: 7 }],
    optimal: 4,
    solution: [{ row: 1, col: 2 }, { row: 2, col: 2 }, { row: 2, col: 4 }, { row: 4, col: 4 }]
  },
  // 第七关：珊瑚海，7x7，source{1,1,right}, pieces slimirror (1,2),(3,2),(3,4),(5,4) all '/'; crystals[{5,6}], lighthouses[{5,7}], optimal4, solution[{1,2},{3,2},{3,4},{5,4}]
  {
    id: 7,
    sea: '珊瑚海',
    size: [7, 7],
    source: { row: 1, col: 1, direction: 'right' },
    pieces: [
      { row: 1, col: 2, type: 'slimirror', orientation: '/' },
      { row: 3, col: 2, type: 'slimirror', orientation: '/' },
      { row: 3, col: 4, type: 'slimirror', orientation: '/' },
      { row: 5, col: 4, type: 'slimirror', orientation: '/' }
    ],
    crystals: [{ row: 5, col: 6 }],
    lighthouses: [{ row: 5, col: 7 }],
    optimal: 4,
    solution: [{ row: 1, col: 2 }, { row: 3, col: 2 }, { row: 3, col: 4 }, { row: 5, col: 4 }]
  },
  // 第八关：珊瑚海，8x8，source{1,1,right}, pieces slimirror (1,2),(2,2),(2,4),(4,4) all '/'; crystals[{4,7}], lighthouses[{4,8}], optimal4, solution[{1,2},{2,2},{2,4},{4,4}]
  {
    id: 8,
    sea: '珊瑚海',
    size: [8, 8],
    source: { row: 1, col: 1, direction: 'right' },
    pieces: [
      { row: 1, col: 2, type: 'slimirror', orientation: '/' },
      { row: 2, col: 2, type: 'slimirror', orientation: '/' },
      { row: 2, col: 4, type: 'slimirror', orientation: '/' },
      { row: 4, col: 4, type: 'slimirror', orientation: '/' }
    ],
    crystals: [{ row: 4, col: 7 }],
    lighthouses: [{ row: 4, col: 8 }],
    optimal: 4,
    solution: [{ row: 1, col: 2 }, { row: 2, col: 2 }, { row: 2, col: 4 }, { row: 4, col: 4 }]
  },
  // 第九关：深海，6x6，source{1,1,right}, pieces slimirror (1,2),(2,2),(2,5) all '/' 和 filter (2,4) orientation 'up'; crystals[{5,5}], lighthouses[{6,5}], optimal4, solution[{1,2},{2,2},{2,4},{2,5}]
  {
    id: 9,
    sea: '深海',
    size: [6, 6],
    source: { row: 1, col: 1, direction: 'right' },
    pieces: [
      { row: 1, col: 2, type: 'slimirror', orientation: '/' },
      { row: 2, col: 2, type: 'slimirror', orientation: '/' },
      { row: 2, col: 4, type: 'filter', orientation: 'up' },
      { row: 2, col: 5, type: 'slimirror', orientation: '/' }
    ],
    crystals: [{ row: 5, col: 5 }],
    lighthouses: [{ row: 6, col: 5 }],
    optimal: 4,
    solution: [{ row: 1, col: 2 }, { row: 2, col: 2 }, { row: 2, col: 4 }, { row: 2, col: 5 }]
  },
  // 第十关：深海，7x7，source{1,1,right}, pieces slimirror (1,2),(2,2),(2,5) all '/' 和 filter (2,4) 'up'; crystals[{6,5}], lighthouses[{7,5}], optimal4, solution[{1,2},{2,2},{2,4},{2,5}]
  {
    id: 10,
    sea: '深海',
    size: [7, 7],
    source: { row: 1, col: 1, direction: 'right' },
    pieces: [
      { row: 1, col: 2, type: 'slimirror', orientation: '/' },
      { row: 2, col: 2, type: 'slimirror', orientation: '/' },
      { row: 2, col: 4, type: 'filter', orientation: 'up' },
      { row: 2, col: 5, type: 'slimirror', orientation: '/' }
    ],
    crystals: [{ row: 6, col: 5 }],
    lighthouses: [{ row: 7, col: 5 }],
    optimal: 4,
    solution: [{ row: 1, col: 2 }, { row: 2, col: 2 }, { row: 2, col: 4 }, { row: 2, col: 5 }]
  },
  // 第十一关：深海，7x7，source{1,1,right}, pieces slimirror (1,3),(3,3),(3,5),(5,5) all '/'; crystals[{5,6}], lighthouses[{5,7}], optimal4, solution[{1,3},{3,3},{3,5},{5,5}]
  {
    id: 11,
    sea: '深海',
    size: [7, 7],
    source: { row: 1, col: 1, direction: 'right' },
    pieces: [
      { row: 1, col: 3, type: 'slimirror', orientation: '/' },
      { row: 3, col: 3, type: 'slimirror', orientation: '/' },
      { row: 3, col: 5, type: 'slimirror', orientation: '/' },
      { row: 5, col: 5, type: 'slimirror', orientation: '/' }
    ],
    crystals: [{ row: 5, col: 6 }],
    lighthouses: [{ row: 5, col: 7 }],
    optimal: 4,
    solution: [{ row: 1, col: 3 }, { row: 3, col: 3 }, { row: 3, col: 5 }, { row: 5, col: 5 }]
  },
  // 第十二关：深海，8x8，source{1,1,right}, pieces slimirror (1,3),(3,3),(3,6) all '/' 和 filter (3,5)'up'; crystals[{5,6}], lighthouses[{6,6}], optimal4, solution[{1,3},{3,3},{3,5},{3,6}]
  {
    id: 12,
    sea: '深海',
    size: [8, 8],
    source: { row: 1, col: 1, direction: 'right' },
    pieces: [
      { row: 1, col: 3, type: 'slimirror', orientation: '/' },
      { row: 3, col: 3, type: 'slimirror', orientation: '/' },
      { row: 3, col: 5, type: 'filter', orientation: 'up' },
      { row: 3, col: 6, type: 'slimirror', orientation: '/' }
    ],
    crystals: [{ row: 5, col: 6 }],
    lighthouses: [{ row: 6, col: 6 }],
    optimal: 4,
    solution: [{ row: 1, col: 3 }, { row: 3, col: 3 }, { row: 3, col: 5 }, { row: 3, col: 6 }]
  }
];

module.exports = { firstLevel, LEVELS };
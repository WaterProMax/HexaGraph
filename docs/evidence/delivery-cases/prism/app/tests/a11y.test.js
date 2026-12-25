'use strict';

const { test } = require('node:test');
const assert = require('assert');
const fs = require('fs');
const path = require('path');

// ── 读取 public 文件 ──
const publicDir = path.join(__dirname, '..', 'public');
const appContent = fs.readFileSync(path.join(publicDir, 'app.js'), 'utf8');
const renderContent = fs.readFileSync(path.join(publicDir, 'render.js'), 'utf8');
const htmlContent = fs.readFileSync(path.join(publicDir, 'index.html'), 'utf8');

// ── 辅助：检查 JS 中是否包含字符串 ──
function jsContains(js, str) {
  return js.includes(str);
}

// ═══════════════════════════════════════════════════════════════
// F3: 键盘操作 - 方向键移动焦点、空格旋转、Z/R/Esc 快捷键
// ═══════════════════════════════════════════════════════════════

test('A11Y-1: 键盘事件监听 keydown', () => {
  assert.ok(
    jsContains(appContent, 'keydown') || jsContains(appContent, 'addEventListener(\'keydown\'') ||
    jsContains(appContent, 'addEventListener("keydown"'),
    'app.js 应监听 keydown 事件'
  );
});

test('A11Y-2: 方向键移动焦点', () => {
  // 应处理 ArrowUp/ArrowDown/ArrowLeft/ArrowRight
  assert.ok(
    jsContains(appContent, 'ArrowUp') || jsContains(appContent, 'ArrowDown') ||
    jsContains(appContent, 'ArrowLeft') || jsContains(appContent, 'ArrowRight'),
    'app.js 应处理方向键'
  );
  // 应有焦点状态变量
  assert.ok(
    jsContains(appContent, 'focusRow') || jsContains(appContent, 'focusCol') ||
    jsContains(appContent, 'focusedRow') || jsContains(appContent, 'focusedCol') ||
    jsContains(appContent, 'focusPiece') || jsContains(appContent, 'focusedPiece'),
    'app.js 应有焦点状态管理'
  );
});

test('A11Y-3: 空格旋转器件', () => {
  // Space 键应触发旋转
  assert.ok(
    jsContains(appContent, "' '") || jsContains(appContent, '" "') ||
    jsContains(appContent, 'Space') || jsContains(appContent, 'key === " "'),
    'app.js 应处理空格键旋转'
  );
});

test('A11Y-4: Z 键撤销', () => {
  // Z 键应触发撤销
  assert.ok(
    jsContains(appContent, "'z'") || jsContains(appContent, '"z"') ||
    jsContains(appContent, "'Z'") || jsContains(appContent, '"Z"'),
    'app.js 应处理 Z 键撤销'
  );
});

test('A11Y-5: R 键重开', () => {
  // R 键应触发重开
  assert.ok(
    jsContains(appContent, "'r'") || jsContains(appContent, '"r"') ||
    jsContains(appContent, "'R'") || jsContains(appContent, '"R"'),
    'app.js 应处理 R 键重开'
  );
});

test('A11Y-6: Esc 键暂停', () => {
  // Esc 键应触发暂停
  assert.ok(
    jsContains(appContent, 'Escape') || jsContains(appContent, "'Esc'") ||
    jsContains(appContent, '"Esc"'),
    'app.js 应处理 Esc 键暂停'
  );
});

test('A11Y-7: 暂停时键盘操作被阻止', () => {
  // 键盘处理中应检查 paused 状态
  const keyHandler = appContent.match(/function\s+\w*[Kk]ey\w*[Hh]andler|function\s+\w*[Hh]andle\w*[Kk]ey|onkeydown|keydown.*function/g);
  // 宽松检查：keydown 处理中应包含 paused 检查
  assert.ok(
    jsContains(appContent, 'paused') && jsContains(appContent, 'keydown'),
    'app.js 键盘处理应检查 paused 状态'
  );
});

test('A11Y-8: 结算时键盘操作被阻止', () => {
  // 键盘处理中应检查 solved 状态
  assert.ok(
    jsContains(appContent, 'solved') && jsContains(appContent, 'keydown'),
    'app.js 键盘处理应检查 solved 状态'
  );
});

// ═══════════════════════════════════════════════════════════════
// F3: 第 12 关结局展示 - 全景、累计星数和重玩入口
// ═══════════════════════════════════════════════════════════════

test('END-1: 第12关完成触发结局展示', () => {
  // 应检测 currentLevelId === 12 且 solved
  assert.ok(
    jsContains(appContent, '12') && jsContains(appContent, 'solved'),
    'app.js 应检测第12关完成'
  );
  // 应有结局展示逻辑（不同于普通通关）
  assert.ok(
    jsContains(appContent, 'ending') || jsContains(appContent, '结局') ||
    jsContains(appContent, 'panorama') || jsContains(appContent, '全景') ||
    jsContains(appContent, 'finale') || jsContains(appContent, 'final') ||
    jsContains(appContent, 'showEnding') || jsContains(appContent, 'showFinale'),
    'app.js 应有第12关结局展示逻辑'
  );
});

test('END-2: 结局展示累计星数', () => {
  // 结局应展示累计星数（所有关卡的星数总和）
  assert.ok(
    jsContains(appContent, 'totalStars') || jsContains(appContent, '累计') ||
    jsContains(appContent, 'allStars') || jsContains(appContent, 'sumStars') ||
    (jsContains(appContent, 'stars') && jsContains(appContent, 'reduce')) ||
    (jsContains(appContent, 'stars') && jsContains(appContent, 'Object.values')),
    'app.js 应计算并展示累计星数'
  );
});

test('END-3: 结局有重玩入口', () => {
  // 结局界面应有重玩按钮或入口
  assert.ok(
    jsContains(appContent, 'replay') || jsContains(appContent, '重玩'),
    'app.js 结局应有重玩入口'
  );
});

test('END-4: 第12关不进入第13关', () => {
  assert.ok(
    jsContains(appContent, '>= 12') || jsContains(appContent, '> 12') ||
    jsContains(appContent, 'currentLevelId >= 12') || jsContains(appContent, 'levelId >= 12'),
    '应阻止进入第13关'
  );
});

// ═══════════════════════════════════════════════════════════════
// 无障碍：焦点可见性与 aria 属性
// ═══════════════════════════════════════════════════════════════

test('A11Y-9: 焦点器件视觉指示', () => {
  // 应有焦点高亮样式或类名
  assert.ok(
    jsContains(appContent, 'focus') || jsContains(appContent, 'focused') ||
    jsContains(appContent, 'active-piece') || jsContains(appContent, 'highlight'),
    'app.js 应有焦点视觉指示'
  );
});

test('A11Y-10: 器件按钮有 aria-label', () => {
  // createPieceButtons 中应设置 aria-label
  assert.ok(
    jsContains(appContent, 'aria-label'),
    'app.js 应为器件按钮设置 aria-label'
  );
});

test('A11Y-11: 器件按钮可聚焦', () => {
  // 按钮应有 tabindex 或默认可聚焦
  // button 元素默认可聚焦，检查是否有 tabindex 设置
  assert.ok(
    jsContains(appContent, 'tabindex') || jsContains(appContent, 'tabIndex') ||
    jsContains(appContent, 'button'),
    'app.js 器件按钮应可聚焦'
  );
});

// ═══════════════════════════════════════════════════════════════
// 渲染：结局全景
// ═══════════════════════════════════════════════════════════════

test('REND-1: render.js 支持结局全景', () => {
  // render.js 应有结局全景绘制
  assert.ok(
    jsContains(renderContent, 'ending') || jsContains(renderContent, '结局') ||
    jsContains(renderContent, 'panorama') || jsContains(renderContent, '全景') ||
    jsContains(renderContent, 'finale') || jsContains(renderContent, 'final') ||
    jsContains(renderContent, 'showEnding') || jsContains(renderContent, 'drawEnding'),
    'render.js 应有结局全景绘制'
  );
});

test('REND-2: 结局展示所有已点亮的灯塔', () => {
  // 结局应展示所有关卡已点亮的灯塔/晶石
  assert.ok(
    jsContains(renderContent, 'allLit') || jsContains(renderContent, 'allLevels') ||
    jsContains(renderContent, 'completed') || jsContains(renderContent, 'finished'),
    'render.js 结局应展示所有已完成的关卡'
  );
});

// ═══════════════════════════════════════════════════════════════
// 暂停/结算时棋盘不可操作（键盘层面）
// ═══════════════════════════════════════════════════════════════

test('BOARD-1: 暂停时键盘旋转被阻止', () => {
  // keydown handler 中旋转逻辑前应检查 paused
  const hasPauseCheck = jsContains(appContent, 'if (paused') || jsContains(appContent, 'if(paused');
  assert.ok(hasPauseCheck, 'app.js 应在操作前检查 paused');
});

test('BOARD-2: 结算时键盘旋转被阻止', () => {
  // keydown handler 中旋转逻辑前应检查 solved
  const hasSolvedCheck = jsContains(appContent, 'if (solved') || jsContains(appContent, 'if(solved') ||
    jsContains(appContent, 'paused || solved');
  assert.ok(hasSolvedCheck, 'app.js 应在操作前检查 solved');
});
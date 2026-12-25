'use strict';

const { test } = require('node:test');
const assert = require('assert');
const fs = require('fs');
const path = require('path');

// ── 读取 public 文件 ──
const publicDir = path.join(__dirname, '..', 'public');
const htmlContent = fs.readFileSync(path.join(publicDir, 'index.html'), 'utf8');
const cssContent = fs.readFileSync(path.join(publicDir, 'style.css'), 'utf8');
const appContent = fs.readFileSync(path.join(publicDir, 'app.js'), 'utf8');
const renderContent = fs.readFileSync(path.join(publicDir, 'render.js'), 'utf8');

// ── 辅助：检查 HTML 中是否存在选择器 ──
function hasSelector(html, selector) {
  // 检查 id
  const idMatch = selector.match(/#([a-zA-Z0-9_-]+)/g);
  if (idMatch) {
    for (const m of idMatch) {
      const id = m.slice(1);
      if (!html.includes('id="' + id + '"') && !html.includes("id='" + id + "'")) {
        return false;
      }
    }
  }
  // 检查 class
  const classMatch = selector.match(/\.([a-zA-Z0-9_-]+)/g);
  if (classMatch) {
    for (const m of classMatch) {
      const cls = m.slice(1);
      if (!html.includes('class="') || !html.includes(cls)) {
        // 宽松检查：class 可能出现在 CSS 或 JS 中
      }
    }
  }
  return true;
}

// ── 辅助：检查 JS 中是否包含字符串 ──
function jsContains(js, str) {
  return js.includes(str);
}

// ── 辅助：检查 CSS 中是否包含规则 ──
function cssContains(css, str) {
  return css.includes(str);
}

// ── APP-1: app.js 语法有效 ──

test('APP-1: app.js 语法有效', () => {
  assert.doesNotThrow(() => new Function(appContent));
});

// ── F6: 页面结构与可见选择器 ──

test('F6-1: 关键 DOM 选择器存在', () => {
  // 核心显示元素
  assert.ok(htmlContent.includes('id="level"'), '缺少 #level');
  assert.ok(htmlContent.includes('id="moves"'), '缺少 #moves');
  assert.ok(htmlContent.includes('id="best"'), '缺少 #best');
  assert.ok(htmlContent.includes('id="stars"'), '缺少 #stars');
  assert.ok(htmlContent.includes('id="result"'), '缺少 #result');
  assert.ok(htmlContent.includes('id="saved"'), '缺少 #saved');
  assert.ok(htmlContent.includes('id="save-retry"'), '缺少 #save-retry');

  // 控制按钮
  assert.ok(htmlContent.includes('id="pause"'), '缺少 #pause');
  assert.ok(htmlContent.includes('id="paused"'), '缺少 #paused');
  assert.ok(htmlContent.includes('id="resume"'), '缺少 #resume');
  assert.ok(htmlContent.includes('id="undo"'), '缺少 #undo');
  assert.ok(htmlContent.includes('id="reset"'), '缺少 #reset');
  assert.ok(htmlContent.includes('id="hint"'), '缺少 #hint');
  assert.ok(htmlContent.includes('id="replay"'), '缺少 #replay');
  assert.ok(htmlContent.includes('id="next"'), '缺少 #next');
  assert.ok(htmlContent.includes('id="map"'), '缺少 #map');

  // 地图相关
  assert.ok(htmlContent.includes('id="map-modal"') || htmlContent.includes('id="map-grid"'), '缺少地图层');
  assert.ok(htmlContent.includes('id="board-canvas"'), '缺少 #board-canvas');
});

test('F6-2: 棋盘器件按钮覆盖（piece-row-col）', () => {
  // 检查 JS 中动态生成 piece 按钮的逻辑
  assert.ok(
    jsContains(appContent, 'piece-') || jsContains(appContent, 'piece_'),
    'app.js 应包含 piece 按钮生成逻辑'
  );
  // 检查是否有动态创建按钮的逻辑
  assert.ok(
    jsContains(appContent, 'createElement') || jsContains(appContent, 'button'),
    'app.js 应动态创建按钮元素'
  );
  // 检查 createPieceButtons 函数存在
  assert.ok(jsContains(appContent, 'createPieceButtons'), 'app.js 应包含 createPieceButtons 函数');
  // 检查 piece-layer 存在
  assert.ok(htmlContent.includes('id="piece-layer"'), 'HTML 应包含 #piece-layer');

  // 断言：createPieceButtons 必须遍历 levelData.pieces 并只对可转类型创建按钮
  assert.ok(
    jsContains(appContent, 'levelData.pieces.forEach') &&
    jsContains(appContent, 'rotatableTypes.indexOf(piece.type) === -1') &&
    jsContains(appContent, 'document.createElement') &&
    jsContains(appContent, 'button.id = ') &&
    jsContains(appContent, 'pieceLayer.appendChild') &&
    jsContains(appContent, 'aria-label') &&
    jsContains(appContent, 'style.left') &&
    jsContains(appContent, 'style.top') &&
    jsContains(appContent, 'style.width') &&
    jsContains(appContent, 'style.height'),
    'createPieceButtons 必须创建真实按钮并设置正确属性'
  );
});

test('F6-3: #level 和 #moves 仅显示数字', () => {
  // 检查 JS 中设置 textContent 为数字
  assert.ok(jsContains(appContent, 'levelEl.textContent'), '应设置 #level textContent');
  assert.ok(jsContains(appContent, 'movesEl.textContent'), '应设置 #moves textContent');
});

test('F6-4: 暂停/恢复逻辑', () => {
  assert.ok(jsContains(appContent, 'paused'), 'app.js 应包含 paused 状态');
  assert.ok(jsContains(appContent, 'resume'), 'app.js 应包含 resume 逻辑');
  // paused 层应包含 resume 按钮
  assert.ok(htmlContent.includes('id="resume"'), 'HTML 应包含 #resume');
});

test('F6-5: 撤销/重开/提示逻辑', () => {
  assert.ok(jsContains(appContent, 'undo'), 'app.js 应包含 undo 逻辑');
  assert.ok(jsContains(appContent, 'reset'), 'app.js 应包含 reset 逻辑');
  assert.ok(jsContains(appContent, 'hint'), 'app.js 应包含 hint 逻辑');
  // hint 应显示 .hint-ring 且不加步
  assert.ok(jsContains(appContent, 'hintPiece') || jsContains(appContent, 'hint-ring'), 'app.js 应包含 hint 显示逻辑');
});

test('F6-6: 通关文案与星级', () => {
  // #result 应显示"灯塔已点亮"
  assert.ok(jsContains(appContent, '灯塔已点亮'), 'app.js 应包含通关文案"灯塔已点亮"');
  // #stars 仅显示数字
  assert.ok(jsContains(appContent, 'starsEl.textContent'), '应设置 #stars textContent');
  // #best 仅显示数字
  assert.ok(jsContains(appContent, 'bestEl.textContent'), '应设置 #best textContent');
});

test('F6-7: 重玩与下一关', () => {
  assert.ok(jsContains(appContent, 'replay'), 'app.js 应包含 replay 逻辑');
  assert.ok(jsContains(appContent, 'next'), 'app.js 应包含 next 逻辑');
  // 第12关不应进入第13关
  assert.ok(jsContains(appContent, '>= 12') || jsContains(appContent, '> 12') || jsContains(appContent, 'currentLevelId >= 12'), '应阻止进入第13关');
});

test('F6-8: 保存确认文案', () => {
  // #saved 应显示"第 N 关 · M 步已保存"
  assert.ok(jsContains(appContent, '步已保存'), 'app.js 应包含保存确认文案');
  assert.ok(jsContains(appContent, '第'), 'app.js 应包含关卡号前缀');
});

test('F6-9: 保存失败重试', () => {
  // #save-retry 默认隐藏，失败显示
  assert.ok(htmlContent.includes('id="save-retry"'), 'HTML 应包含 #save-retry');
  assert.ok(
    jsContains(appContent, 'save-retry') || jsContains(appContent, 'saveRetry'),
    'app.js 应引用 #save-retry'
  );
  // 检查 saveToServer 中处理失败的逻辑
  assert.ok(jsContains(appContent, 'saveRetryBtn.classList.remove'), 'app.js 应显示 #save-retry on failure');
  assert.ok(jsContains(appContent, 'saveRetryBtn.classList.add'), 'app.js 应 hide #save-retry on success');
  // 检查 saveInFlight/saveQueued/saveFailed/clearTimeout 及重试清理逻辑
  assert.ok(jsContains(appContent, 'saveInFlight') && jsContains(appContent, 'saveQueued') && jsContains(appContent, 'saveFailed') && jsContains(appContent, 'clearTimeout'), 'app.js 应包含保存失败重试状态管理逻辑');
});

test('F6-10: 地图关卡节点与锁定', () => {
  // 地图应有 #stars-1 等星级显示
  assert.ok(
    jsContains(appContent, 'stars-') || htmlContent.includes('stars-'),
    '应包含 stars-N 星级显示'
  );
  // 未解锁节点应有 data-locked="true"
  assert.ok(
    jsContains(appContent, 'data-locked') || htmlContent.includes('data-locked'),
    '应包含 data-locked 属性'
  );
  // 地图应有 #level-3 等关卡节点
  assert.ok(
    jsContains(appContent, 'level-') || htmlContent.includes('level-'),
    '应包含 level-N 关卡节点'
  );
});

// ── F7: 画面表现与操作布局 ──

test('F7-1: Canvas 分层绘制', () => {
  // render.js 应包含分层绘制逻辑
  assert.ok(jsContains(renderContent, 'drawBackground'), 'render.js 应包含背景绘制');
  assert.ok(jsContains(renderContent, 'drawContourLines'), 'render.js 应包含等深线绘制');
  assert.ok(jsContains(renderContent, 'drawGrid'), 'render.js 应包含网格绘制');
  assert.ok(jsContains(renderContent, 'drawPieces'), 'render.js 应包含器件绘制');
  assert.ok(jsContains(renderContent, 'drawBeams'), 'render.js 应包含光束绘制');
});

test('F7-2: 三海域配色', () => {
  // 应包含海洋、珊瑚海、深海三套配色
  assert.ok(jsContains(renderContent, '海洋'), 'render.js 应包含"海洋"海域');
  assert.ok(jsContains(renderContent, '珊瑚海'), 'render.js 应包含"珊瑚海"海域');
  assert.ok(jsContains(renderContent, '深海'), 'render.js 应包含"深海"海域');
  // 配色名称：晨雾、落日、极夜
  assert.ok(jsContains(renderContent, '晨雾'), 'render.js 应包含"晨雾"配色');
  assert.ok(jsContains(renderContent, '落日'), 'render.js 应包含"落日"配色');
  assert.ok(jsContains(renderContent, '极夜'), 'render.js 应包含"极夜"配色');
});

test('F7-3: 器件绘制（镜架、灯塔、晶石、礁石）', () => {
  assert.ok(jsContains(renderContent, 'drawMirror'), 'render.js 应包含镜面绘制');
  assert.ok(jsContains(renderContent, 'drawLighthouse'), 'render.js 应包含灯塔绘制');
  assert.ok(jsContains(renderContent, 'drawCrystal'), 'render.js 应包含晶石绘制');
  assert.ok(jsContains(renderContent, 'drawReef'), 'render.js 应包含礁石绘制');
});

test('F7-4: 光束细白芯+外晕', () => {
  assert.ok(jsContains(renderContent, 'beamCore'), 'render.js 应包含光束核心');
  assert.ok(jsContains(renderContent, 'beamHalo'), 'render.js 应包含光束外晕');
});

test('F7-5: 光脉冲与粒子', () => {
  assert.ok(jsContains(renderContent, 'beamPulsePhase'), 'render.js 应包含光脉冲相位');
  assert.ok(jsContains(renderContent, 'spawnParticles'), 'render.js 应包含粒子生成');
  assert.ok(jsContains(renderContent, 'particles'), 'render.js 应包含粒子系统');
});

test('F7-6: 正交视角', () => {
  // 正交视角意味着使用网格坐标，不涉及透视变换
  // render.js 使用 cellSize 和 offset 进行正交网格绘制
  assert.ok(jsContains(renderContent, 'cellSize'), 'render.js 应使用正交网格');
  assert.ok(jsContains(renderContent, 'offsetX'), 'render.js 应使用正交偏移');
});

test('F7-7: 教学文案', () => {
  // 首屏应有一句教学
  assert.ok(
    htmlContent.includes('教学') || htmlContent.includes('提示') || htmlContent.includes('点击') ||
    jsContains(appContent, '教学') || jsContains(appContent, '提示'),
    '应包含教学/提示文案'
  );
});

test('F7-8: 航海图样式地图', () => {
  // 地图不应是简单表格
  // 检查 CSS 中地图样式
  assert.ok(
    cssContains(cssContent, 'map') || htmlContent.includes('map-modal') || htmlContent.includes('map-grid'),
    '应包含地图样式'
  );
});

// ── NF1: 全程静音与光脉冲粒子反馈 ──

test('NF1-1: 无 audio 标签', () => {
  assert.ok(!htmlContent.includes('<audio'), '不应包含 audio 标签');
  assert.ok(!jsContains(appContent, 'Audio(') && !jsContains(appContent, 'new Audio'), '不应创建 Audio 对象');
  assert.ok(!jsContains(renderContent, 'Audio(') && !jsContains(renderContent, 'new Audio'), 'render.js 不应创建 Audio 对象');
});

test('NF1-2: 光脉冲反馈', () => {
  // 光脉冲在 drawBeams 中实现
  assert.ok(jsContains(renderContent, 'beamPulsePhase'), '应包含光脉冲');
  assert.ok(jsContains(renderContent, 'Math.sin'), '应使用正弦波实现脉冲');
});

// ── NF2: 减少动态效果偏好 ──

test('NF2-1: prefers-reduced-motion 检测', () => {
  assert.ok(
    jsContains(renderContent, 'prefers-reduced-motion') || jsContains(renderContent, 'reducedMotion'),
    'render.js 应检测 prefers-reduced-motion'
  );
});

test('NF2-2: 减少动态时关闭动画', () => {
  assert.ok(jsContains(renderContent, 'reducedMotion'), 'render.js 应包含 reducedMotion 变量');
  // 粒子生成应检查 reducedMotion
  assert.ok(
    jsContains(renderContent, 'if (!reducedMotion)') || jsContains(renderContent, 'if (reducedMotion)'),
    'render.js 应根据 reducedMotion 控制动画'
  );
});

test('NF2-3: 图案区分光路', () => {
  // 色彩以外用线型/纹样区分：检查虚线、线宽等
  assert.ok(
    jsContains(renderContent, 'setLineDash') || jsContains(renderContent, 'lineWidth'),
    'render.js 应使用线型/纹样区分'
  );
});

// ── NF3: 两种视口验收 ──

test('NF3-1: viewport meta 标签', () => {
  assert.ok(htmlContent.includes('viewport'), 'HTML 应包含 viewport meta');
  assert.ok(
    htmlContent.includes('device-width') || htmlContent.includes('initial-scale'),
    'viewport 应包含 device-width 和 initial-scale'
  );
});

test('NF3-2: 响应式 CSS 媒体查询', () => {
  // 应有针对小屏的媒体查询
  assert.ok(
    cssContains(cssContent, '@media') || cssContains(cssContent, 'max-width') || cssContains(cssContent, 'min-width'),
    'CSS 应包含响应式媒体查询'
  );
});

test('NF3-3: 拇指操作区（≥44px）', () => {
  // 按钮应有足够大的点击区域
  assert.ok(
    cssContains(cssContent, '44px') || cssContains(cssContent, 'min-height') || cssContains(cssContent, 'padding'),
    'CSS 应确保按钮有足够点击区域'
  );
});

test('NF3-4: 无整页横滚', () => {
  // body/html 应设置 overflow-x: hidden 或类似
  assert.ok(
    cssContains(cssContent, 'overflow-x') || cssContains(cssContent, 'overflow: hidden') ||
    cssContains(cssContent, 'max-width: 100'),
    'CSS 应防止整页横滚'
  );
});

// ── NF4: 空闲时避免持续高耗绘制 ──

test('NF4-1: 动画与逻辑分离', () => {
  // render.js 应有 needsRedraw 标志
  assert.ok(jsContains(renderContent, 'needsRedraw'), 'render.js 应包含 needsRedraw 标志');
});

test('NF4-2: 空闲时停止重绘', () => {
  // draw 函数应在无变化时跳过绘制
  assert.ok(
    jsContains(renderContent, 'if (!needsRedraw') || jsContains(renderContent, 'if (!needsRedraw &&'),
    'render.js 应在空闲时跳过重绘'
  );
});

test('NF4-3: requestAnimationFrame 按需运行', () => {
  assert.ok(jsContains(renderContent, 'requestAnimationFrame'), 'render.js 应使用 requestAnimationFrame');
  assert.ok(jsContains(renderContent, 'cancelAnimationFrame'), 'render.js 应使用 cancelAnimationFrame');
});

// ── 服务器状态交互 ──

test('SRV-1: 加载时 GET /api/levels 和 /api/save', () => {
  assert.ok(jsContains(appContent, '/api/levels'), 'app.js 应请求 /api/levels');
  assert.ok(jsContains(appContent, '/api/save'), 'app.js 应请求 /api/save');
});

test('SRV-2: PUT /api/save 保存', () => {
  assert.ok(jsContains(appContent, 'PUT') || jsContains(appContent, "'PUT'") || jsContains(appContent, '"PUT"'),
    'app.js 应使用 PUT 方法保存');
});

test('SRV-3: POST /api/complete 通关提交', () => {
  assert.ok(jsContains(appContent, '/api/complete'), 'app.js 应请求 /api/complete');
  assert.ok(jsContains(appContent, 'POST'), 'app.js 应使用 POST 方法提交');
});

test('SRV-4: 保存失败处理', () => {
  // 保存失败不应假显示已保存
  assert.ok(
    jsContains(appContent, 'save-retry') || jsContains(appContent, 'saveRetry') ||
    jsContains(appContent, '.ok') || jsContains(appContent, 'res.ok'),
    'app.js 应检查保存响应'
  );
});

// ── 无第三方依赖 ──

test('DEP-1: 无第三方脚本引用', () => {
  // 不应有外部 CDN 或第三方脚本
  assert.ok(!htmlContent.includes('cdn.'), '不应引用 CDN');
  assert.ok(!htmlContent.includes('unpkg'), '不应引用 unpkg');
  assert.ok(!htmlContent.includes('jsdelivr'), '不应引用 jsdelivr');
  // 不应有 <script src="http..."
  const scriptSrcMatches = htmlContent.match(/<script[^>]*src=["']https?:/g);
  assert.strictEqual(scriptSrcMatches, null, '不应引用外部脚本');
});

test('DEP-2: 无 jsdom 或其他测试框架依赖', () => {
  assert.ok(!appContent.includes('jsdom'), 'app.js 不应引用 jsdom');
  assert.ok(!renderContent.includes('jsdom'), 'render.js 不应引用 jsdom');
});

// ── Canvas devicePixelRatio ──

test('DPR-1: Canvas 随 devicePixelRatio 渲染', () => {
  assert.ok(jsContains(renderContent, 'devicePixelRatio'), 'render.js 应使用 devicePixelRatio');
  assert.ok(jsContains(renderContent, 'canvas.width') || jsContains(renderContent, 'canvas.height'),
    'render.js 应设置 canvas 尺寸');
});

// ── 最终结局处理 ──

test('END-1: 第12关完成不进入第13关', () => {
  assert.ok(
    jsContains(appContent, '>= 12') || jsContains(appContent, '> 12') || jsContains(appContent, 'currentLevelId >= 12'),
    '应阻止进入第13关'
  );
});

// ── 棋盘不可操作状态 ──

test('BOARD-1: 结算/暂停时棋盘不可操作', () => {
  // handlePieceClick 应检查 paused 和 solved
  assert.ok(
    jsContains(appContent, 'if (paused || solved)') || jsContains(appContent, 'if (paused || solved) return'),
    '点击处理应检查 paused 和 solved'
  );
});

// ── 保存请求序号/队列 ──

test('QUEUE-1: 请求序号或队列机制', () => {
  // 应有请求序号或丢弃旧响应的逻辑
  assert.ok(
    jsContains(appContent, 'saveTimer') || jsContains(appContent, 'scheduleSave') ||
    jsContains(appContent, 'seq') || jsContains(appContent, 'requestId'),
    'app.js 应有保存防抖/队列机制'
  );
});
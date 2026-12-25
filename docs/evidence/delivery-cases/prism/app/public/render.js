'use strict';

// ── 渲染模块 M5：Canvas 分层绘制 ──

const Renderer = (function() {
  // ── 三海域配色 ──
  const SEA_PALETTES = {
    '海洋': {
      name: '晨雾',
      bg: '#1a2a3a',
      deepWater: '#0d1f2d',
      shallowWater: '#1e3d4f',
      contourLine: '#2a5a6a',
      island: '#3d6b4f',
      islandHighlight: '#5a9a6a',
      reef: '#6b4a3a',
      mirrorFrame: '#b87333',
      lighthouse: '#f5e6d3',
      lighthouseGlow: '#ffe8a0',
      crystal: '#7ec8e3',
      crystalGlow: '#b3e5fc',
      beamCore: '#ffffff',
      beamHalo: 'rgba(200,230,255,0.3)',
      particle: '#c8e6ff',
      gridLine: 'rgba(42,90,106,0.3)',
      text: '#c8d6e5'
    },
    '珊瑚海': {
      name: '落日',
      bg: '#2a1a1a',
      deepWater: '#1a0f0f',
      shallowWater: '#3d2020',
      contourLine: '#5a3030',
      island: '#4f3d2a',
      islandHighlight: '#7a5a3a',
      reef: '#5a3a2a',
      mirrorFrame: '#c08040',
      lighthouse: '#f5e0c0',
      lighthouseGlow: '#ffcc80',
      crystal: '#e8a040',
      crystalGlow: '#ffcc80',
      beamCore: '#ffffff',
      beamHalo: 'rgba(255,200,150,0.3)',
      particle: '#ffcc80',
      gridLine: 'rgba(90,48,48,0.3)',
      text: '#e8d0c0'
    },
    '深海': {
      name: '极夜',
      bg: '#0a0a1a',
      deepWater: '#050510',
      shallowWater: '#0f0f2a',
      contourLine: '#1a1a3a',
      island: '#1a2a2a',
      islandHighlight: '#2a4a3a',
      reef: '#2a1a2a',
      mirrorFrame: '#8060a0',
      lighthouse: '#d0d0f0',
      lighthouseGlow: '#a0c0ff',
      crystal: '#6080c0',
      crystalGlow: '#a0c0ff',
      beamCore: '#ffffff',
      beamHalo: 'rgba(150,180,255,0.3)',
      particle: '#a0c0ff',
      gridLine: 'rgba(26,26,58,0.3)',
      text: '#c0c0e0'
    }
  };

  let canvas, ctx;
  let currentLevel = null;
  let currentState = null;
  let animationId = null;
  let particles = [];
  let beamPulsePhase = 0;
  let reducedMotion = false;
  let lastFrameTime = 0;
  let needsRedraw = true;
  // 焦点状态
  let focusPiece = null;
  // 结局展示状态
  let endingData = null;
  let endingPhase = 0;

  // ── 初始化 ──
  function init(canvasEl) {
    canvas = canvasEl;
    ctx = canvas.getContext('2d');

    // 检测减少动态效果偏好
    const mediaQuery = window.matchMedia('(prefers-reduced-motion: reduce)');
    reducedMotion = mediaQuery.matches;
    mediaQuery.addEventListener('change', function(e) {
      reducedMotion = e.matches;
      needsRedraw = true;
    });

    resize();
    window.addEventListener('resize', resize);
  }

  function resize() {
    if (!canvas) return;
    const container = canvas.parentElement;
    const rect = container.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const w = rect.width;
    const h = Math.min(w, window.innerHeight * 0.6);

    canvas.style.width = w + 'px';
    canvas.style.height = h + 'px';
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.scale(dpr, dpr);

    needsRedraw = true;
  }

  // ── 设置关卡数据 ──
  function setLevel(level) {
    currentLevel = level;
    needsRedraw = true;
  }

  // ── 设置游戏状态 ──
  function setState(state) {
    currentState = state;
    needsRedraw = true;
  }

  // ── 设置焦点 ──
  function setFocus(focus) {
    focusPiece = focus;
    needsRedraw = true;
  }

  // ── 展示结局全景 ──
  function showEnding(data) {
    endingData = data;
    endingPhase = 0;
    needsRedraw = true;
  }

  // ── 获取当前海域配色 ──
  function getPalette() {
    if (!currentLevel || !currentLevel.sea) return SEA_PALETTES['海洋'];
    return SEA_PALETTES[currentLevel.sea] || SEA_PALETTES['海洋'];
  }

  // ── 粒子系统 ──
  function spawnParticles(x, y, count, palette) {
    if (reducedMotion) return;
    for (let i = 0; i < count; i++) {
      particles.push({
        x: x,
        y: y,
        vx: (Math.random() - 0.5) * 2,
        vy: (Math.random() - 0.5) * 2,
        life: 1,
        decay: 0.02 + Math.random() * 0.04,
        size: 1 + Math.random() * 2,
        color: palette.particle
      });
    }
  }

  function updateParticles() {
    for (let i = particles.length - 1; i >= 0; i--) {
      const p = particles[i];
      p.x += p.vx;
      p.y += p.vy;
      p.life -= p.decay;
      if (p.life <= 0) {
        particles.splice(i, 1);
      }
    }
  }

  function drawParticles(ctx, palette) {
    for (const p of particles) {
      ctx.globalAlpha = p.life * 0.6;
      ctx.fillStyle = p.color;
      ctx.beginPath();
      ctx.arc(p.x, p.y, p.size, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.globalAlpha = 1;
  }

  // ── 主绘制循环 ──
  function draw(timestamp) {
    if (!canvas || !ctx) return;

    // 空闲时避免持续高耗绘制 (NF4)
    if (!needsRedraw && particles.length === 0 && !reducedMotion && !endingData) {
      animationId = requestAnimationFrame(draw);
      return;
    }

    const palette = getPalette();
    const w = canvas.width / (window.devicePixelRatio || 1);
    const h = canvas.height / (window.devicePixelRatio || 1);

    // 更新动画
    if (!reducedMotion) {
      beamPulsePhase += 0.03;
      updateParticles();
      if (endingData) {
        endingPhase += 0.01;
      }
    }

    // 清除画布
    ctx.clearRect(0, 0, w, h);

    // 结局全景展示
    if (endingData) {
      drawEndingPanorama(ctx, w, h);
      needsRedraw = true; // 持续重绘结局动画
      animationId = requestAnimationFrame(draw);
      return;
    }

    // ── 第1层：深海背景 ──
    drawBackground(ctx, w, h, palette);

    // ── 第2层：海浪等深线 ──
    drawContourLines(ctx, w, h, palette);

    // ── 第3层：棋盘网格 ──
    if (currentLevel) {
      drawGrid(ctx, w, h, palette);
    }

    // ── 第4层：礁石、器件、晶石、灯塔 ──
    if (currentLevel) {
      drawPieces(ctx, w, h, palette);
    }

    // ── 第5层：光束 ──
    if (currentState && currentState.segments) {
      drawBeams(ctx, w, h, palette);
    }

    // ── 第6层：粒子 ──
    drawParticles(ctx, palette);

    // ── 第7层：提示环 ──
    if (currentState && currentState.hintPiece) {
      drawHintRing(ctx, w, h, palette);
    }

    // ── 第8层：焦点指示 ──
    if (focusPiece) {
      drawFocusIndicator(ctx, w, h, palette);
    }

    needsRedraw = false;
    animationId = requestAnimationFrame(draw);
  }

  function startLoop() {
    if (animationId) return;
    lastFrameTime = performance.now();
    animationId = requestAnimationFrame(draw);
  }

  function stopLoop() {
    if (animationId) {
      cancelAnimationFrame(animationId);
      animationId = null;
    }
  }

  function requestRedraw() {
    needsRedraw = true;
  }

  // ── 背景绘制 ──
  function drawBackground(ctx, w, h, palette) {
    // 深靛海面渐变
    const grad = ctx.createLinearGradient(0, 0, 0, h);
    grad.addColorStop(0, palette.shallowWater);
    grad.addColorStop(0.5, palette.bg);
    grad.addColorStop(1, palette.deepWater);
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, w, h);

    // 漂浮小岛（岩层切面青绿）
    if (currentLevel) {
      const cellSize = getCellSize(w, h);
      const offsetX = getBoardOffsetX(w, cellSize);
      const offsetY = getBoardOffsetY(h, cellSize);

      // 在棋盘周围绘制岛屿轮廓
      ctx.fillStyle = palette.island;
      ctx.strokeStyle = palette.islandHighlight;
      ctx.lineWidth = 2;

      // 左上角岛屿
      ctx.beginPath();
      ctx.moveTo(offsetX - cellSize * 0.3, offsetY - cellSize * 0.2);
      ctx.lineTo(offsetX + cellSize * 0.1, offsetY - cellSize * 0.5);
      ctx.lineTo(offsetX + cellSize * 0.4, offsetY - cellSize * 0.3);
      ctx.lineTo(offsetX + cellSize * 0.3, offsetY + cellSize * 0.1);
      ctx.closePath();
      ctx.fill();
      ctx.stroke();

      // 右下角岛屿
      const boardW = cellSize * currentLevel.size[1];
      const boardH = cellSize * currentLevel.size[0];
      ctx.beginPath();
      ctx.moveTo(offsetX + boardW + cellSize * 0.3, offsetY + boardH + cellSize * 0.2);
      ctx.lineTo(offsetX + boardW - cellSize * 0.1, offsetY + boardH + cellSize * 0.5);
      ctx.lineTo(offsetX + boardW - cellSize * 0.4, offsetY + boardH + cellSize * 0.3);
      ctx.lineTo(offsetX + boardW - cellSize * 0.3, offsetY + boardH - cellSize * 0.1);
      ctx.closePath();
      ctx.fill();
      ctx.stroke();
    }
  }

  // ── 等深线 ──
  function drawContourLines(ctx, w, h, palette) {
    ctx.strokeStyle = palette.contourLine;
    ctx.lineWidth = 0.5;
    ctx.globalAlpha = 0.3;

    const spacing = 40;
    for (let y = spacing; y < h; y += spacing) {
      ctx.beginPath();
      for (let x = 0; x < w; x += 5) {
        const waveY = y + Math.sin(x * 0.02 + y * 0.01 + beamPulsePhase * 0.5) * 8;
        if (x === 0) ctx.moveTo(x, waveY);
        else ctx.lineTo(x, waveY);
      }
      ctx.stroke();
    }
    ctx.globalAlpha = 1;
  }

  // ── 棋盘网格 ──
  function getCellSize(w, h) {
    if (!currentLevel) return 60;
    const maxCellW = (w * 0.85) / currentLevel.size[1];
    const maxCellH = (h * 0.85) / currentLevel.size[0];
    return Math.floor(Math.min(maxCellW, maxCellH, 100));
  }

  function getBoardOffsetX(w, cellSize) {
    if (!currentLevel) return 0;
    return (w - cellSize * currentLevel.size[1]) / 2;
  }

  function getBoardOffsetY(h, cellSize) {
    if (!currentLevel) return 0;
    return (h - cellSize * currentLevel.size[0]) / 2;
  }

  function drawGrid(ctx, w, h, palette) {
    const cellSize = getCellSize(w, h);
    const offsetX = getBoardOffsetX(w, cellSize);
    const offsetY = getBoardOffsetY(h, cellSize);
    const rows = currentLevel.size[0];
    const cols = currentLevel.size[1];

    ctx.strokeStyle = palette.gridLine;
    ctx.lineWidth = 1;

    for (let r = 0; r <= rows; r++) {
      ctx.beginPath();
      ctx.moveTo(offsetX, offsetY + r * cellSize);
      ctx.lineTo(offsetX + cols * cellSize, offsetY + r * cellSize);
      ctx.stroke();
    }
    for (let c = 0; c <= cols; c++) {
      ctx.beginPath();
      ctx.moveTo(offsetX + c * cellSize, offsetY);
      ctx.lineTo(offsetX + c * cellSize, offsetY + rows * cellSize);
      ctx.stroke();
    }
  }

  // ── 器件绘制 ──
  function drawPieces(ctx, w, h, palette) {
    const cellSize = getCellSize(w, h);
    const offsetX = getBoardOffsetX(w, cellSize);
    const offsetY = getBoardOffsetY(h, cellSize);

    // 绘制光源
    const src = currentLevel.source;
    const srcCX = offsetX + (src.col - 1) * cellSize + cellSize / 2;
    const srcCY = offsetY + (src.row - 1) * cellSize + cellSize / 2;

    // 光源光晕
    const srcGrad = ctx.createRadialGradient(srcCX, srcCY, 0, srcCX, srcCY, cellSize * 0.4);
    srcGrad.addColorStop(0, palette.beamCore);
    srcGrad.addColorStop(0.3, palette.beamHalo);
    srcGrad.addColorStop(1, 'transparent');
    ctx.fillStyle = srcGrad;
    ctx.beginPath();
    ctx.arc(srcCX, srcCY, cellSize * 0.4, 0, Math.PI * 2);
    ctx.fill();

    // 光源方向指示
    ctx.fillStyle = palette.beamCore;
    ctx.beginPath();
    const dirAngle = { right: 0, down: Math.PI / 2, left: Math.PI, up: -Math.PI / 2 }[src.direction] || 0;
    ctx.arc(srcCX + Math.cos(dirAngle) * cellSize * 0.15, srcCY + Math.sin(dirAngle) * cellSize * 0.15, cellSize * 0.08, 0, Math.PI * 2);
    ctx.fill();

    // 绘制每个器件
    for (const piece of currentLevel.pieces) {
      const cx = offsetX + (piece.col - 1) * cellSize + cellSize / 2;
      const cy = offsetY + (piece.row - 1) * cellSize + cellSize / 2;
      const key = piece.row + '-' + piece.col;
      const orientation = (currentState && currentState.orientations && currentState.orientations[key]) || piece.orientation;

      if (piece.type === 'slimirror' || piece.type === 'reverse-slimirror') {
        drawMirror(ctx, cx, cy, cellSize, orientation, palette);
      } else if (piece.type === 'splitter') {
        drawSplitter(ctx, cx, cy, cellSize, orientation, palette);
      } else if (piece.type === 'filter') {
        drawFilter(ctx, cx, cy, cellSize, orientation, palette);
      } else if (piece.type === 'rock' || piece.type === 'reef') {
        drawReef(ctx, cx, cy, cellSize, palette);
      }
    }

    // 绘制晶石
    if (currentLevel.crystals) {
      for (const crystal of currentLevel.crystals) {
        const cx = offsetX + (crystal.col - 1) * cellSize + cellSize / 2;
        const cy = offsetY + (crystal.row - 1) * cellSize + cellSize / 2;
        const litKey = 'crystal-' + crystal.row + '-' + crystal.col;
        const isLit = currentState && currentState.lit && currentState.lit[litKey];
        drawCrystal(ctx, cx, cy, cellSize, isLit, palette);
      }
    }

    // 绘制灯塔
    if (currentLevel.lighthouses) {
      for (const lighthouse of currentLevel.lighthouses) {
        const cx = offsetX + (lighthouse.col - 1) * cellSize + cellSize / 2;
        const cy = offsetY + (lighthouse.row - 1) * cellSize + cellSize / 2;
        const litKey = 'lighthouse-' + lighthouse.row + '-' + lighthouse.col;
        const isLit = currentState && currentState.lit && currentState.lit[litKey];
        drawLighthouse(ctx, cx, cy, cellSize, isLit, palette);
      }
    }
  }

  function drawMirror(ctx, cx, cy, cellSize, orientation, palette) {
    // 铜制镜架
    const half = cellSize * 0.35;

    ctx.save();
    ctx.translate(cx, cy);

    // 镜架底座
    ctx.fillStyle = palette.mirrorFrame;
    ctx.strokeStyle = palette.mirrorFrame;
    ctx.lineWidth = 2;

    // 圆形底座
    ctx.beginPath();
    ctx.arc(0, 0, half * 0.7, 0, Math.PI * 2);
    ctx.fill();

    // 镜面线
    ctx.strokeStyle = '#ffffff';
    ctx.lineWidth = 2.5;
    ctx.beginPath();
    if (orientation === '/') {
      ctx.moveTo(-half, half);
      ctx.lineTo(half, -half);
    } else {
      ctx.moveTo(-half, -half);
      ctx.lineTo(half, half);
    }
    ctx.stroke();

    // 镜面光泽
    ctx.strokeStyle = 'rgba(255,255,255,0.4)';
    ctx.lineWidth = 1;
    ctx.beginPath();
    if (orientation === '/') {
      ctx.moveTo(-half + 2, half - 2);
      ctx.lineTo(half - 2, -half + 2);
    } else {
      ctx.moveTo(-half + 2, -half + 2);
      ctx.lineTo(half - 2, half - 2);
    }
    ctx.stroke();

    ctx.restore();
  }

  function drawSplitter(ctx, cx, cy, cellSize, orientation, palette) {
    const half = cellSize * 0.35;

    ctx.save();
    ctx.translate(cx, cy);

    // 分光器底座
    ctx.fillStyle = palette.mirrorFrame;
    ctx.beginPath();
    ctx.arc(0, 0, half * 0.7, 0, Math.PI * 2);
    ctx.fill();

    // 分光器标记：十字 + 斜线
    ctx.strokeStyle = '#ffffff';
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(-half, 0);
    ctx.lineTo(half, 0);
    ctx.stroke();

    ctx.beginPath();
    if (orientation === '/') {
      ctx.moveTo(-half, half);
      ctx.lineTo(half, -half);
    } else {
      ctx.moveTo(-half, -half);
      ctx.lineTo(half, half);
    }
    ctx.stroke();

    ctx.restore();
  }

  function drawFilter(ctx, cx, cy, cellSize, orientation, palette) {
    const half = cellSize * 0.35;

    ctx.save();
    ctx.translate(cx, cy);

    // 滤片底座
    ctx.fillStyle = palette.mirrorFrame;
    ctx.beginPath();
    ctx.arc(0, 0, half * 0.7, 0, Math.PI * 2);
    ctx.fill();

    // 方向箭头
    const dirMap = { up: -Math.PI / 2, right: 0, down: Math.PI / 2, left: Math.PI };
    const angle = dirMap[orientation] || 0;

    ctx.fillStyle = '#ffffff';
    ctx.beginPath();
    ctx.moveTo(Math.cos(angle) * half * 0.8, Math.sin(angle) * half * 0.8);
    ctx.lineTo(
      Math.cos(angle + 2.5) * half * 0.4,
      Math.sin(angle + 2.5) * half * 0.4
    );
    ctx.lineTo(
      Math.cos(angle - 2.5) * half * 0.4,
      Math.sin(angle - 2.5) * half * 0.4
    );
    ctx.closePath();
    ctx.fill();

    ctx.restore();
  }

  function drawReef(ctx, cx, cy, cellSize, palette) {
    const half = cellSize * 0.35;

    ctx.fillStyle = palette.reef;
    ctx.strokeStyle = palette.islandHighlight;
    ctx.lineWidth = 1.5;

    // 不规则礁石形状
    ctx.beginPath();
    const points = 7;
    for (let i = 0; i < points; i++) {
      const angle = (i / points) * Math.PI * 2;
      const r = half * (0.6 + Math.random() * 0.1);
      const px = Math.cos(angle) * r;
      const py = Math.sin(angle) * r;
      if (i === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    }
    ctx.closePath();
    ctx.fill();
    ctx.stroke();
  }

  function drawCrystal(ctx, cx, cy, cellSize, isLit, palette) {
    const half = cellSize * 0.3;

    // 晶石形状：菱形
    ctx.save();
    ctx.translate(cx, cy);

    if (isLit) {
      // 点亮光晕
      const glow = ctx.createRadialGradient(0, 0, 0, 0, 0, half * 1.5);
      glow.addColorStop(0, palette.crystalGlow);
      glow.addColorStop(1, 'transparent');
      ctx.fillStyle = glow;
      ctx.beginPath();
      ctx.arc(0, 0, half * 1.5, 0, Math.PI * 2);
      ctx.fill();
    }

    // 晶石本体
    ctx.fillStyle = isLit ? palette.crystalGlow : palette.crystal;
    ctx.strokeStyle = isLit ? '#ffffff' : palette.crystal;
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(0, -half);
    ctx.lineTo(half * 0.6, 0);
    ctx.lineTo(0, half);
    ctx.lineTo(-half * 0.6, 0);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();

    ctx.restore();
  }

  function drawLighthouse(ctx, cx, cy, cellSize, isLit, palette) {
    const half = cellSize * 0.35;

    ctx.save();
    ctx.translate(cx, cy);

    if (isLit) {
      // 点亮光晕
      const glow = ctx.createRadialGradient(0, -half * 0.3, 0, 0, -half * 0.3, half * 1.8);
      glow.addColorStop(0, palette.lighthouseGlow);
      glow.addColorStop(0.5, 'rgba(255,255,200,0.2)');
      glow.addColorStop(1, 'transparent');
      ctx.fillStyle = glow;
      ctx.beginPath();
      ctx.arc(0, -half * 0.3, half * 1.8, 0, Math.PI * 2);
      ctx.fill();
    }

    // 灯塔塔身
    ctx.fillStyle = palette.lighthouse;
    ctx.strokeStyle = palette.mirrorFrame;
    ctx.lineWidth = 1.5;

    // 塔基
    ctx.fillRect(-half * 0.5, half * 0.1, half, half * 0.3);

    // 塔身（梯形）
    ctx.beginPath();
    ctx.moveTo(-half * 0.3, half * 0.1);
    ctx.lineTo(-half * 0.15, -half * 0.5);
    ctx.lineTo(half * 0.15, -half * 0.5);
    ctx.lineTo(half * 0.3, half * 0.1);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();

    // 塔顶灯室
    ctx.fillStyle = isLit ? palette.lighthouseGlow : palette.lighthouse;
    ctx.beginPath();
    ctx.arc(0, -half * 0.5, half * 0.15, 0, Math.PI * 2);
    ctx.fill();

    ctx.restore();
  }

  // ── 光束绘制 ──
  function drawBeams(ctx, w, h, palette) {
    if (!currentState || !currentState.segments || currentState.segments.length === 0) return;

    const cellSize = getCellSize(w, h);
    const offsetX = getBoardOffsetX(w, cellSize);
    const offsetY = getBoardOffsetY(h, cellSize);

    // 按顺序绘制光束段
    for (let i = 0; i < currentState.segments.length; i++) {
      const seg = currentState.segments[i];
      const cx = offsetX + (seg.col - 1) * cellSize + cellSize / 2;
      const cy = offsetY + (seg.row - 1) * cellSize + cellSize / 2;

      // 光束外晕
      const haloGrad = ctx.createRadialGradient(cx, cy, 0, cx, cy, cellSize * 0.25);
      haloGrad.addColorStop(0, palette.beamHalo);
      haloGrad.addColorStop(1, 'transparent');
      ctx.fillStyle = haloGrad;
      ctx.beginPath();
      ctx.arc(cx, cy, cellSize * 0.25, 0, Math.PI * 2);
      ctx.fill();

      // 细白芯
      ctx.fillStyle = palette.beamCore;
      ctx.beginPath();
      ctx.arc(cx, cy, cellSize * 0.06, 0, Math.PI * 2);
      ctx.fill();

      // 光束方向线
      if (i < currentState.segments.length - 1) {
        const nextSeg = currentState.segments[i + 1];
        const nx = offsetX + (nextSeg.col - 1) * cellSize + cellSize / 2;
        const ny = offsetY + (nextSeg.row - 1) * cellSize + cellSize / 2;

        // 判断是否相邻
        const dr = nextSeg.row - seg.row;
        const dc = nextSeg.col - seg.col;
        if (Math.abs(dr) <= 1 && Math.abs(dc) <= 1 && !(dr === 0 && dc === 0)) {
          ctx.strokeStyle = palette.beamCore;
          ctx.lineWidth = 2;
          ctx.globalAlpha = 0.8;
          ctx.beginPath();
          ctx.moveTo(cx, cy);
          ctx.lineTo(nx, ny);
          ctx.stroke();

          // 外晕线
          ctx.strokeStyle = palette.beamHalo;
          ctx.lineWidth = 6;
          ctx.globalAlpha = 0.3;
          ctx.beginPath();
          ctx.moveTo(cx, cy);
          ctx.lineTo(nx, ny);
          ctx.stroke();
          ctx.globalAlpha = 1;
        }
      }

      // 光脉冲（NF1）
      if (!reducedMotion && i === currentState.segments.length - 1) {
        const pulseR = cellSize * 0.08 * (1 + 0.5 * Math.sin(beamPulsePhase * 3));
        ctx.fillStyle = palette.beamCore;
        ctx.globalAlpha = 0.6 + 0.4 * Math.sin(beamPulsePhase * 3);
        ctx.beginPath();
        ctx.arc(cx, cy, pulseR, 0, Math.PI * 2);
        ctx.fill();
        ctx.globalAlpha = 1;

        // 粒子生成
        if (Math.sin(beamPulsePhase * 3) > 0.9) {
          spawnParticles(cx, cy, 2, palette);
        }
      }
    }
  }

  // ── 提示环 ──
  function drawHintRing(ctx, w, h, palette) {
    if (!currentState || !currentState.hintPiece) return;

    const cellSize = getCellSize(w, h);
    const offsetX = getBoardOffsetX(w, cellSize);
    const offsetY = getBoardOffsetY(h, cellSize);
    const hp = currentState.hintPiece;
    const cx = offsetX + (hp.col - 1) * cellSize + cellSize / 2;
    const cy = offsetY + (hp.row - 1) * cellSize + cellSize / 2;

    const pulseR = cellSize * 0.4 + Math.sin(beamPulsePhase * 2) * cellSize * 0.05;

    ctx.strokeStyle = '#ffd700';
    ctx.lineWidth = 3;
    ctx.globalAlpha = 0.6 + 0.4 * Math.sin(beamPulsePhase * 2);
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.arc(cx, cy, pulseR, 0, Math.PI * 2);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.globalAlpha = 1;
  }

  // ── 焦点指示器 ──
  function drawFocusIndicator(ctx, w, h, palette) {
    if (!focusPiece || !currentLevel) return;

    const cellSize = getCellSize(w, h);
    const offsetX = getBoardOffsetX(w, cellSize);
    const offsetY = getBoardOffsetY(h, cellSize);
    const cx = offsetX + (focusPiece.col - 1) * cellSize + cellSize / 2;
    const cy = offsetY + (focusPiece.row - 1) * cellSize + cellSize / 2;

    // 焦点环：金色双线
    const pulseR = cellSize * 0.42 + Math.sin(beamPulsePhase * 2) * cellSize * 0.03;

    ctx.strokeStyle = '#ffd700';
    ctx.lineWidth = 2.5;
    ctx.globalAlpha = 0.7 + 0.3 * Math.sin(beamPulsePhase * 2);
    ctx.setLineDash([6, 3]);
    ctx.beginPath();
    ctx.arc(cx, cy, pulseR, 0, Math.PI * 2);
    ctx.stroke();
    ctx.setLineDash([]);

    // 外环
    ctx.strokeStyle = 'rgba(255,215,0,0.3)';
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.arc(cx, cy, pulseR + 3, 0, Math.PI * 2);
    ctx.stroke();

    ctx.globalAlpha = 1;
  }

  // ── 结局全景绘制 ──
  function drawEndingPanorama(ctx, w, h) {
    if (!endingData) return;

    // 深色背景
    const bgGrad = ctx.createRadialGradient(w / 2, h / 2, 0, w / 2, h / 2, Math.max(w, h) * 0.7);
    bgGrad.addColorStop(0, '#1a2a4a');
    bgGrad.addColorStop(1, '#050510');
    ctx.fillStyle = bgGrad;
    ctx.fillRect(0, 0, w, h);

    // 绘制群岛全景：三海域各一个代表岛屿
    const seas = endingData.completedSeas || [];
    const allSeas = ['海洋', '珊瑚海', '深海'];
    const seaColors = {
      '海洋': { island: '#3d6b4f', highlight: '#5a9a6a', glow: '#ffe8a0', water: '#1e3d4f' },
      '珊瑚海': { island: '#4f3d2a', highlight: '#7a5a3a', glow: '#ffcc80', water: '#3d2020' },
      '深海': { island: '#1a2a2a', highlight: '#2a4a3a', glow: '#a0c0ff', water: '#0f0f2a' }
    };

    const islandCount = allSeas.length;
    const spacing = w / (islandCount + 1);

    for (let i = 0; i < allSeas.length; i++) {
      const sea = allSeas[i];
      const colors = seaColors[sea];
      const isCompleted = seas.indexOf(sea) !== -1;
      const ix = spacing * (i + 1);
      const iy = h * 0.5 + Math.sin(endingPhase + i) * 15;

      // 水面倒影
      ctx.fillStyle = colors.water;
      ctx.globalAlpha = 0.3;
      ctx.beginPath();
      ctx.ellipse(ix, iy + 60, 50, 15, 0, 0, Math.PI * 2);
      ctx.fill();
      ctx.globalAlpha = 1;

      // 岛屿主体
      ctx.fillStyle = colors.island;
      ctx.strokeStyle = colors.highlight;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(ix - 35, iy + 20);
      ctx.lineTo(ix - 25, iy - 30);
      ctx.lineTo(ix, iy - 45);
      ctx.lineTo(ix + 25, iy - 30);
      ctx.lineTo(ix + 35, iy + 20);
      ctx.closePath();
      ctx.fill();
      ctx.stroke();

      // 灯塔
      if (isCompleted) {
        // 点亮灯塔光晕
        const glowGrad = ctx.createRadialGradient(ix, iy - 40, 0, ix, iy - 40, 40);
        glowGrad.addColorStop(0, colors.glow);
        glowGrad.addColorStop(0.5, 'rgba(255,255,200,0.15)');
        glowGrad.addColorStop(1, 'transparent');
        ctx.fillStyle = glowGrad;
        ctx.beginPath();
        ctx.arc(ix, iy - 40, 40, 0, Math.PI * 2);
        ctx.fill();

        // 灯塔塔身
        ctx.fillStyle = '#f5e6d3';
        ctx.fillRect(ix - 4, iy - 40, 8, 20);
        ctx.fillStyle = colors.glow;
        ctx.beginPath();
        ctx.arc(ix, iy - 42, 5, 0, Math.PI * 2);
        ctx.fill();
      } else {
        // 未点亮灯塔
        ctx.fillStyle = '#555';
        ctx.fillRect(ix - 4, iy - 40, 8, 20);
        ctx.fillStyle = '#333';
        ctx.beginPath();
        ctx.arc(ix, iy - 42, 5, 0, Math.PI * 2);
        ctx.fill();
      }

      // 海域名称
      ctx.fillStyle = '#c8d6e5';
      ctx.font = '14px sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText(sea, ix, iy + 50);

      // 完成状态
      if (isCompleted) {
        ctx.fillStyle = colors.glow;
        ctx.font = '12px sans-serif';
        ctx.fillText('✓ 已点亮', ix, iy + 68);
      }
    }

    // 累计星数
    const totalStars = endingData.totalStars || 0;
    ctx.fillStyle = '#ffd700';
    ctx.font = 'bold 24px sans-serif';
    ctx.textAlign = 'center';
    ctx.fillText('累计 ' + totalStars + ' 颗星', w / 2, h * 0.85);

    // 标题
    ctx.fillStyle = '#ffffff';
    ctx.font = 'bold 20px sans-serif';
    ctx.fillText('群岛已全部点亮！', w / 2, h * 0.12);

    // 粒子效果
    if (!reducedMotion && Math.sin(endingPhase * 3) > 0.8) {
      for (let i = 0; i < allSeas.length; i++) {
        const sea = allSeas[i];
        const colors = seaColors[sea];
        if (seas.indexOf(sea) !== -1) {
          const ix = spacing * (i + 1);
          spawnParticles(ix, h * 0.5 - 40, 2, { particle: colors.glow });
        }
      }
    }
  }

  // ── 通关镜头拉远 ──
  function playVictoryAnimation() {
    if (reducedMotion) return;
    // 简单实现：生成大量粒子
    const palette = getPalette();
    const w = canvas.width / (window.devicePixelRatio || 1);
    const h = canvas.height / (window.devicePixelRatio || 1);
    for (let i = 0; i < 30; i++) {
      spawnParticles(w / 2, h / 2, 3, palette);
    }
  }

  // ── 公开 API ──
  return {
    init: init,
    setLevel: setLevel,
    setState: setState,
    setFocus: setFocus,
    showEnding: showEnding,
    startLoop: startLoop,
    stopLoop: stopLoop,
    requestRedraw: requestRedraw,
    playVictoryAnimation: playVictoryAnimation,
    isReducedMotion: function() { return reducedMotion; }
  };
})();

// 导出到全局
if (typeof window !== 'undefined') {
  window.Renderer = Renderer;
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = Renderer;
}
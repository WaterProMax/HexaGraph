'use strict';

// ── 应用逻辑 M6：页面交互、状态管理与服务端通信 ──

(function() {
  // ── DOM 引用 ──
  const $ = function(id) { return document.getElementById(id); };

  const levelEl = $('level');
  const movesEl = $('moves');
  const bestEl = $('best');
  const starsEl = $('stars');
  const resultEl = $('result');
  const savedEl = $('saved');
  const saveRetryBtn = $('save-retry');
  const pausedEl = $('paused');
  const mapModal = $('map-modal');
  const boardCanvas = $('board-canvas');
  const pieceLayer = $('piece-layer');
  const boardWrap = $('board-wrap');
  let hintRing = null;

  const pauseBtn = $('pause');
  const resumeBtn = $('resume');
  const undoBtn = $('undo');
  const resetBtn = $('reset');
  const hintBtn = $('hint');
  const replayBtn = $('replay');
  const nextBtn = $('next');
  const mapBtn = $('map');

  // ── 应用状态 ──
  let currentLevelId = 1;
  let moves = 0;
  let actionHistory = [];
  let orientations = {};
  let paused = false;
  let solved = false;
  let levelData = null;
  let bestMoves = {};
  let stars = {};
  let unlocked = [1];
  let hintPiece = null;
  let saveTimer = null;
  let pieceButtons = {};
  // 新增保存状态
  let saveInFlight = false;
  let saveQueued = false;
  let saveFailed = false;
  // 键盘焦点状态
  let focusRow = 1;
  let focusCol = 1;
  // 结局展示状态
  let showingEnding = false;

  // ── 初始化 ──
  function init() {
    // 延迟查询 .hint-ring（确保 DOM 就绪）
    hintRing = document.querySelector('.hint-ring');

    // 初始化渲染器
    Renderer.init(boardCanvas);
    Renderer.startLoop();

    // 加载存档
    loadSave().then(function() {
      // 加载关卡数据
      return loadLevel(currentLevelId);
    }).then(function() {
      // 重放历史
      replaySavedHistory(actionHistory);
      // 绑定事件
      bindEvents();
      // 初始渲染
      updateDisplay();
      runEngine();
      // 创建器件按钮
      createPieceButtons();
      // 初始化焦点
      initFocus();
    }).catch(function(err) {
      console.error('初始化失败:', err);
    });
  }

  // ── 初始化焦点 ──
  function initFocus() {
    if (!levelData) return;
    // 找到第一个可旋转器件作为初始焦点
    var rotatableTypes = ['slimirror', 'reverse-slimirror', 'splitter', 'filter'];
    for (var i = 0; i < levelData.pieces.length; i++) {
      var piece = levelData.pieces[i];
      if (rotatableTypes.indexOf(piece.type) !== -1) {
        focusRow = piece.row;
        focusCol = piece.col;
        break;
      }
    }
    updateFocusVisual();
  }

  // ── 更新焦点视觉 ──
  function updateFocusVisual() {
    // 清除所有焦点样式
    for (var key in pieceButtons) {
      if (pieceButtons[key]) {
        pieceButtons[key].classList.remove('focused');
      }
    }
    // 设置当前焦点
    var focusKey = focusRow + '-' + focusCol;
    var btn = pieceButtons[focusKey];
    if (btn) {
      btn.classList.add('focused');
      btn.focus();
    }
    // 通知渲染器
    Renderer.setFocus({ row: focusRow, col: focusCol });
    Renderer.requestRedraw();
  }

  // ── 移动焦点 ──
  function moveFocus(dRow, dCol) {
    if (!levelData) return;
    var rotatableTypes = ['slimirror', 'reverse-slimirror', 'splitter', 'filter'];
    var maxRow = levelData.size[0];
    var maxCol = levelData.size[1];

    var newRow = focusRow + dRow;
    var newCol = focusCol + dCol;

    // 边界检查
    if (newRow < 1 || newRow > maxRow || newCol < 1 || newCol > maxCol) return;

    // 检查目标格是否有可旋转器件
    var piece = levelData.pieces.find(function(p) { return p.row === newRow && p.col === newCol; });
    if (piece && rotatableTypes.indexOf(piece.type) !== -1) {
      focusRow = newRow;
      focusCol = newCol;
      updateFocusVisual();
      return;
    }

    // 如果目标格没有可旋转器件，继续向同一方向搜索
    var searchRow = newRow;
    var searchCol = newCol;
    while (searchRow >= 1 && searchRow <= maxRow && searchCol >= 1 && searchCol <= maxCol) {
      var sp = levelData.pieces.find(function(p) { return p.row === searchRow && p.col === searchCol; });
      if (sp && rotatableTypes.indexOf(sp.type) !== -1) {
        focusRow = searchRow;
        focusCol = searchCol;
        updateFocusVisual();
        return;
      }
      searchRow += dRow;
      searchCol += dCol;
    }
  }

  // ── 重放存档历史 ──
  function replaySavedHistory(history) {
    // 重置状态
    moves = 0;
    actionHistory = [];
    orientations = {};
    solved = false;
    hintPiece = null;
    resultEl.textContent = '';

    // 遍历历史
    for (let i = 0; i < history.length; i++) {
      const { row, col } = history[i];
      actionHistory.push({ row, col });
      moves++;

      // 更新朝向
      const key = row + '-' + col;
      const piece = levelData.pieces.find(function(p) { return p.row === row && p.col === col; });
      if (piece) {
        if (piece.type === 'filter') {
          const order = ['up', 'right', 'down', 'left'];
          const cur = orientations[key] || piece.orientation;
          const idx = order.indexOf(cur);
          orientations[key] = order[(idx + 1) % 4];
        } else {
          orientations[key] = (orientations[key] || piece.orientation) === '/' ? '\\' : '/';
        }
      }
    }

    // 运行引擎计算结果
    const result = runEngine();
    if (result.solved) {
      solved = true;
    }

    // 更新显示
    updateDisplay();
  }

  // ── 加载存档 ──
  async function loadSave() {
    try {
      const res = await fetch('/api/save');
      if (res.ok) {
        const save = await res.json();
        currentLevelId = save.currentLevel || 1;
        actionHistory = Array.isArray(save.history) ? save.history.slice() : [];
        bestMoves = save.bestMoves || {};
        stars = save.stars || {};
        unlocked = save.unlocked || [1];
      }
    } catch (err) {
      console.error('加载存档失败:', err);
    }
  }

  // ── 加载关卡数据 ──
  async function loadLevel(levelId) {
    try {
      const res = await fetch('/api/levels');
      if (res.ok) {
        const levels = await res.json();
        const levelMeta = levels.find(function(l) { return l.id === levelId; });
        if (levelMeta && !levelMeta.unlocked) {
          // 关卡未解锁，回到第一关
          currentLevelId = 1;
        }
      }
    } catch (err) {
      console.error('加载关卡列表失败:', err);
    }

    // 从内嵌关卡数据获取
    try {
      const res = await fetch('/api/levels');
      if (res.ok) {
        // 关卡数据在服务端，这里通过 session 方式获取
        // 使用内嵌的关卡数据
        await loadLevelDataFromServer(levelId);
      }
    } catch (err) {
      console.error('加载关卡数据失败:', err);
    }
  }

  async function loadLevelDataFromServer(levelId) {
    // 通过 GET /api/save 获取当前状态，关卡数据内嵌在 levels.js
    // 这里我们通过 fetch 获取关卡元数据
    try {
      const res = await fetch('/api/levels');
      if (res.ok) {
        const levels = await res.json();
        // 关卡详细数据通过内嵌方式获取
        // 我们使用已知的关卡结构
        levelData = getBuiltinLevel(levelId);
      }
    } catch (err) {
      levelData = getBuiltinLevel(levelId);
    }
  }

  // ── 内嵌关卡数据（与 src/levels.js 同步） ──
  function getBuiltinLevel(id) {
    // 精简版关卡数据，用于渲染
    var levels = {
      1: { id:1, sea:'海洋', size:[5,5], source:{row:3,col:1,direction:'right'}, pieces:[{row:3,col:2,type:'reverse-slimirror',orientation:'\\'},{row:1,col:2,type:'reverse-slimirror',orientation:'\\'}], crystals:[{row:1,col:4}], lighthouses:[{row:1,col:5}], optimal:2 },
      2: { id:2, sea:'海洋', size:[5,5], source:{row:1,col:1,direction:'right'}, pieces:[{row:1,col:2,type:'slimirror',orientation:'/'},{row:2,col:2,type:'slimirror',orientation:'/'},{row:2,col:4,type:'slimirror',orientation:'/'}], crystals:[{row:4,col:4}], lighthouses:[{row:5,col:4}], optimal:3 },
      3: { id:3, sea:'海洋', size:[6,6], source:{row:1,col:1,direction:'right'}, pieces:[{row:1,col:2,type:'slimirror',orientation:'/'},{row:2,col:2,type:'slimirror',orientation:'/'},{row:2,col:4,type:'slimirror',orientation:'/'},{row:4,col:4,type:'slimirror',orientation:'/'}], crystals:[{row:4,col:5}], lighthouses:[{row:4,col:6}], optimal:4 },
      4: { id:4, sea:'海洋', size:[6,6], source:{row:1,col:1,direction:'right'}, pieces:[{row:1,col:2,type:'slimirror',orientation:'/'},{row:3,col:2,type:'slimirror',orientation:'/'},{row:3,col:4,type:'slimirror',orientation:'/'},{row:5,col:4,type:'slimirror',orientation:'/'}], crystals:[{row:5,col:5}], lighthouses:[{row:5,col:6}], optimal:4 },
      5: { id:5, sea:'珊瑚海', size:[6,6], source:{row:1,col:1,direction:'right'}, pieces:[{row:1,col:2,type:'slimirror',orientation:'/'},{row:3,col:2,type:'splitter',orientation:'/'}], crystals:[{row:4,col:2}], lighthouses:[{row:3,col:1},{row:5,col:2}], optimal:1 },
      6: { id:6, sea:'珊瑚海', size:[7,7], source:{row:1,col:1,direction:'right'}, pieces:[{row:1,col:2,type:'slimirror',orientation:'/'},{row:2,col:2,type:'slimirror',orientation:'/'},{row:2,col:4,type:'slimirror',orientation:'/'},{row:4,col:4,type:'slimirror',orientation:'/'}], crystals:[{row:4,col:6}], lighthouses:[{row:4,col:7}], optimal:4 },
      7: { id:7, sea:'珊瑚海', size:[7,7], source:{row:1,col:1,direction:'right'}, pieces:[{row:1,col:2,type:'slimirror',orientation:'/'},{row:3,col:2,type:'slimirror',orientation:'/'},{row:3,col:4,type:'slimirror',orientation:'/'},{row:5,col:4,type:'slimirror',orientation:'/'}], crystals:[{row:5,col:6}], lighthouses:[{row:5,col:7}], optimal:4 },
      8: { id:8, sea:'珊瑚海', size:[8,8], source:{row:1,col:1,direction:'right'}, pieces:[{row:1,col:2,type:'slimirror',orientation:'/'},{row:2,col:2,type:'slimirror',orientation:'/'},{row:2,col:4,type:'slimirror',orientation:'/'},{row:4,col:4,type:'slimirror',orientation:'/'}], crystals:[{row:4,col:7}], lighthouses:[{row:4,col:8}], optimal:4 },
      9: { id:9, sea:'深海', size:[6,6], source:{row:1,col:1,direction:'right'}, pieces:[{row:1,col:2,type:'slimirror',orientation:'/'},{row:2,col:2,type:'slimirror',orientation:'/'},{row:2,col:4,type:'filter',orientation:'up'},{row:2,col:5,type:'slimirror',orientation:'/'}], crystals:[{row:5,col:5}], lighthouses:[{row:6,col:5}], optimal:4 },
      10: { id:10, sea:'深海', size:[7,7], source:{row:1,col:1,direction:'right'}, pieces:[{row:1,col:2,type:'slimirror',orientation:'/'},{row:2,col:2,type:'slimirror',orientation:'/'},{row:2,col:4,type:'filter',orientation:'up'},{row:2,col:5,type:'slimirror',orientation:'/'}], crystals:[{row:6,col:5}], lighthouses:[{row:7,col:5}], optimal:4 },
      11: { id:11, sea:'深海', size:[7,7], source:{row:1,col:1,direction:'right'}, pieces:[{row:1,col:3,type:'slimirror',orientation:'/'},{row:3,col:3,type:'slimirror',orientation:'/'},{row:3,col:5,type:'slimirror',orientation:'/'},{row:5,col:5,type:'slimirror',orientation:'/'}], crystals:[{row:5,col:6}], lighthouses:[{row:5,col:7}], optimal:4 },
      12: { id:12, sea:'深海', size:[8,8], source:{row:1,col:1,direction:'right'}, pieces:[{row:1,col:3,type:'slimirror',orientation:'/'},{row:3,col:3,type:'slimirror',orientation:'/'},{row:3,col:5,type:'filter',orientation:'up'},{row:3,col:6,type:'slimirror',orientation:'/'}], crystals:[{row:5,col:6}], lighthouses:[{row:6,col:6}], optimal:4 }
    };
    return levels[id] || levels[1];
  }

  // ── 运行光路引擎（客户端模拟） ──
  function runEngine() {
    if (!levelData) return;

    // 客户端光路计算
    var segments = [];
    var lit = {};

    // 初始化 lit
    if (levelData.crystals) {
      levelData.crystals.forEach(function(c) {
        lit['crystal-' + c.row + '-' + c.col] = false;
      });
    }
    if (levelData.lighthouses) {
      levelData.lighthouses.forEach(function(lh) {
        lit['lighthouse-' + lh.row + '-' + lh.col] = false;
      });
    }

    var maxRow = levelData.size[0];
    var maxCol = levelData.size[1];
    var visited = {};

    function getOrientation(row, col) {
      var key = row + '-' + col;
      if (orientations.hasOwnProperty(key)) return orientations[key];
      var piece = levelData.pieces.find(function(p) { return p.row === row && p.col === col; });
      return piece ? piece.orientation : null;
    }

    function reflect(dir, ori) {
      if (ori === '/') {
        if (dir === 'right') return ['up', -1, 0];
        if (dir === 'left') return ['down', 1, 0];
        if (dir === 'up') return ['right', 0, 1];
        if (dir === 'down') return ['left', 0, -1];
      } else if (ori === '\\') {
        if (dir === 'right') return ['down', 1, 0];
        if (dir === 'left') return ['up', -1, 0];
        if (dir === 'up') return ['left', 0, -1];
        if (dir === 'down') return ['right', 0, 1];
      }
      return [dir, 0, 0];
    }

    function traverse(row, col, dir) {
      if (row < 1 || row > maxRow || col < 1 || col > maxCol) return;

      var key = row + '-' + col + '-' + dir;
      if (visited[key]) return;
      visited[key] = true;

      segments.push({ row: row, col: col, direction: dir });

      // 晶石
      var crystal = levelData.crystals && levelData.crystals.find(function(c) { return c.row === row && c.col === col; });
      if (crystal) {
        lit['crystal-' + row + '-' + col] = true;
        var nr = row + (dir === 'down' ? 1 : dir === 'up' ? -1 : 0);
        var nc = col + (dir === 'right' ? 1 : dir === 'left' ? -1 : 0);
        traverse(nr, nc, dir);
        return;
      }

      // 灯塔
      var lighthouse = levelData.lighthouses && levelData.lighthouses.find(function(lh) { return lh.row === row && lh.col === col; });
      if (lighthouse) {
        lit['lighthouse-' + row + '-' + col] = true;
        return;
      }

      // 器件
      var piece = levelData.pieces && levelData.pieces.find(function(p) { return p.row === row && p.col === col; });
      if (piece) {
        if (piece.type === 'rock' || piece.type === 'reef') return;

        if (piece.type === 'slimirror' || piece.type === 'reverse-slimirror') {
          var ori = getOrientation(row, col);
          if (ori) {
            var ref = reflect(dir, ori);
            traverse(row + ref[1], col + ref[2], ref[0]);
          }
          return;
        }

        if (piece.type === 'splitter') {
          // 直行
          var nr = row + (dir === 'down' ? 1 : dir === 'up' ? -1 : 0);
          var nc = col + (dir === 'right' ? 1 : dir === 'left' ? -1 : 0);
          traverse(nr, nc, dir);
          // 反射
          var ref2 = reflect(dir, '/');
          traverse(row + ref2[1], col + ref2[2], ref2[0]);
          return;
        }

        if (piece.type === 'filter') {
          var ori2 = getOrientation(row, col);
          if (ori2 && dir === ori2) {
            var nr2 = row + (dir === 'down' ? 1 : dir === 'up' ? -1 : 0);
            var nc2 = col + (dir === 'right' ? 1 : dir === 'left' ? -1 : 0);
            traverse(nr2, nc2, dir);
          }
          return;
        }
        return;
      }

      // 空格继续
      var nr3 = row + (dir === 'down' ? 1 : dir === 'up' ? -1 : 0);
      var nc3 = col + (dir === 'right' ? 1 : dir === 'left' ? -1 : 0);
      traverse(nr3, nc3, dir);
    }

    // 从光源开始
    traverse(levelData.source.row, levelData.source.col, levelData.source.direction);

    var litValues = Object.values(lit);
    var allLit = litValues.length > 0 && litValues.every(function(v) { return v; });

    // 更新渲染器
    Renderer.setLevel(levelData);
    Renderer.setState({
      segments: segments,
      lit: lit,
      solved: allLit,
      orientations: orientations,
      hintPiece: hintPiece
    });
    Renderer.requestRedraw();

    return { segments: segments, lit: lit, solved: allLit };
  }

  // ── 创建器件按钮 ──
  function createPieceButtons() {
    if (!levelData || !pieceLayer) return;
    
    // 清除现有按钮
    pieceLayer.innerHTML = '';
    pieceButtons = {};
    
    // 创建每个可转器件的按钮
    levelData.pieces.forEach(function(piece) {
      // 只为可旋转器件创建按钮
      var rotatableTypes = ['slimirror', 'reverse-slimirror', 'splitter', 'filter'];
      if (rotatableTypes.indexOf(piece.type) === -1) return;
      
      var button = document.createElement('button');
      button.id = 'piece-' + piece.row + '-' + piece.col;
      button.className = 'piece-btn';
      button.type = 'button';
      button.setAttribute('tabindex', '0');
      
      // 设置 aria-label
      var orientationDesc = piece.orientation;
      if (piece.type === 'filter') {
        orientationDesc = {'up': '上', 'right': '右', 'down': '下', 'left': '左'}[piece.orientation] || piece.orientation;
      } else if (piece.type === 'slimirror' || piece.type === 'reverse-slimirror') {
        orientationDesc = {'/': '正斜镜', '\\': '反斜镜'}[piece.orientation] || piece.orientation;
      } else if (piece.type === 'splitter') {
        orientationDesc = '分光器';
      }
      button.setAttribute('aria-label', '第 ' + piece.row + ' 行第 ' + piece.col + ' 列器件，' + orientationDesc);
      
      // 计算位置
      var rect = boardCanvas.getBoundingClientRect();
      var cellSize = Math.floor(Math.min(
        (rect.width * 0.85) / levelData.size[1],
        (rect.height * 0.85) / levelData.size[0],
        100
      ));
      var offsetX = (rect.width - cellSize * levelData.size[1]) / 2;
      var offsetY = (rect.height - cellSize * levelData.size[0]) / 2;
      
      var left = offsetX + (piece.col - 1) * cellSize + (cellSize - 44) / 2;
      var top = offsetY + (piece.row - 1) * cellSize + (cellSize - 44) / 2;
      
      button.style.left = left + 'px';
      button.style.top = top + 'px';
      button.style.width = '44px';
      button.style.height = '44px';
      
      // 添加点击事件
      button.addEventListener('click', function(e) {
        e.stopPropagation();
        handlePieceClick(piece.row, piece.col);
      });
      
      // 添加到图层
      pieceLayer.appendChild(button);
      
      // 保存引用
      pieceButtons[piece.row + '-' + piece.col] = button;
    });
  }

  // ── 重新渲染器件按钮（用于 resize、换关等） ──
  function renderPieceButtons() {
    if (!levelData || !pieceLayer) return;
    
    // 更新现有按钮的位置
    for (var key in pieceButtons) {
      var button = pieceButtons[key];
      if (!button) continue;
      
      var row = parseInt(key.split('-')[0]);
      var col = parseInt(key.split('-')[1]);
      
      var rect = boardCanvas.getBoundingClientRect();
      var cellSize = Math.floor(Math.min(
        (rect.width * 0.85) / levelData.size[1],
        (rect.height * 0.85) / levelData.size[0],
        100
      ));
      var offsetX = (rect.width - cellSize * levelData.size[1]) / 2;
      var offsetY = (rect.height - cellSize * levelData.size[0]) / 2;
      
      var left = offsetX + (col - 1) * cellSize + (cellSize - 44) / 2;
      var top = offsetY + (row - 1) * cellSize + (cellSize - 44) / 2;
      
      button.style.left = left + 'px';
      button.style.top = top + 'px';
      button.style.width = '44px';
      button.style.height = '44px';
    }
  }

  // ── 点击器件 ──
  function handlePieceClick(row, col) {
    if (paused || solved) return;

    if (!levelData) return;

    var piece = levelData.pieces.find(function(p) { return p.row === row && p.col === col; });
    if (!piece) return;

    var rotatableTypes = ['slimirror', 'reverse-slimirror', 'splitter', 'filter'];
    if (rotatableTypes.indexOf(piece.type) === -1) return;

    // 更新焦点
    focusRow = row;
    focusCol = col;

    // 记录操作
    actionHistory.push({ row: row, col: col });
    moves++;

    // 更新朝向
    var key = row + '-' + col;
    if (piece.type === 'filter') {
      var order = ['up', 'right', 'down', 'left'];
      var cur = orientations[key] || piece.orientation;
      var idx = order.indexOf(cur);
      orientations[key] = order[(idx + 1) % 4];
    } else {
      orientations[key] = (orientations[key] || piece.orientation) === '/' ? '\\' : '/';
    }

    // 清除提示
    hintPiece = null;

    // 运行引擎
    var result = runEngine();

    // 更新显示
    updateDisplay();
    updateFocusVisual();

    // 检查通关
    if (result.solved) {
      solved = true;
      onSolved();
    }

    // 自动保存
    scheduleSave();
  }

  // ── 计算当前尝试星级 ──
  function computeAttemptStars() {
    if (!levelData || !levelData.optimal) return 0;
    var opt = levelData.optimal;
    var attempts = moves;
    if (attempts <= opt) return 3;
    if (attempts <= opt + 2) return 2;
    return 1;
  }

  // ── 通关处理 ──
  async function onSolved() {
    resultEl.textContent = '灯塔已点亮';
    Renderer.playVictoryAnimation();

    // 计算当前尝试星级（本地），立即显示
    var attemptStars = computeAttemptStars();
    starsEl.textContent = String(attemptStars);

    // 显示重玩和下一关按钮（第12关只显示重玩）
    if (replayBtn) replayBtn.classList.remove('hidden');
    if (currentLevelId < 12 && nextBtn) {
      nextBtn.classList.remove('hidden');
    } else if (nextBtn) {
      nextBtn.classList.add('hidden');
    }

    // 提交到服务端
    try {
      var res = await fetch('/api/complete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          levelId: currentLevelId,
          history: actionHistory
        })
      });

      if (res.ok) {
        var data = await res.json();

        // 更新地图星级（使用服务端返回的历史最佳星级）
        var mapStarEl = document.getElementById('stars-' + currentLevelId);
        if (mapStarEl) {
          mapStarEl.textContent = String(data.stars);
        }

        // 更新最佳
        if (data.moves !== undefined) {
          bestMoves[String(currentLevelId)] = data.moves;
          bestEl.textContent = String(data.moves);
        }

        // 更新解锁
        if (currentLevelId < 12) {
          var nextId = currentLevelId + 1;
          if (unlocked.indexOf(nextId) === -1) {
            unlocked.push(nextId);
          }
          var nextLevelEl = document.getElementById('level-' + nextId);
          if (nextLevelEl) {
            nextLevelEl.removeAttribute('data-locked');
          }
        }

        // 更新星级记录（保持历史最佳，不覆盖当前显示）
        stars[String(currentLevelId)] = data.stars;
      }
    } catch (err) {
      console.error('提交通关失败:', err);
    }

    // 保存存档
    await saveToServer();

    // 第12关结局展示
    if (currentLevelId === 12) {
      showEnding();
    }
  }

  // ── 第12关结局展示 ──
  function showEnding() {
    showingEnding = true;

    // 计算累计星数
    var totalStars = 0;
    for (var key in stars) {
      totalStars += (typeof stars[key] === 'number' ? stars[key] : 0);
    }

    // 收集所有已解锁关卡的海域信息
    var completedSeas = [];
    for (var i = 1; i <= 12; i++) {
      if (unlocked.indexOf(i) !== -1 || stars[String(i)] !== undefined) {
        var lvl = getBuiltinLevel(i);
        if (lvl && completedSeas.indexOf(lvl.sea) === -1) {
          completedSeas.push(lvl.sea);
        }
      }
    }

    // 通知渲染器展示结局全景
    Renderer.showEnding({
      totalStars: totalStars,
      completedSeas: completedSeas,
      stars: stars,
      unlocked: unlocked
    });

    // 更新结果文案
    resultEl.textContent = '群岛已全部点亮！累计 ' + totalStars + ' 颗星';

    // 显示重玩按钮，隐藏下一关
    if (replayBtn) replayBtn.classList.remove('hidden');
    if (nextBtn) nextBtn.classList.add('hidden');
  }

  // ── 保存到服务端 ──
  async function saveToServer() {
    try {
      var payload = {
        currentLevel: currentLevelId,
        history: actionHistory,
        unlocked: unlocked
      };

      // 只发送服务端已有的 bestMoves 和 stars
      if (Object.keys(bestMoves).length > 0) {
        payload.bestMoves = bestMoves;
      }
      if (Object.keys(stars).length > 0) {
        payload.stars = stars;
      }

      var res = await fetch('/api/save', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });

      if (res.ok) {
        savedEl.textContent = '第 ' + currentLevelId + ' 关 · ' + moves + ' 步已保存';
        saveFailed = false;
        if (saveTimer) clearTimeout(saveTimer);
        saveTimer = null;
        saveRetryBtn.classList.add('hidden');
      } else {
        saveFailed = true;
        saveRetryBtn.classList.remove('hidden');
      }
    } catch (err) {
      console.error('保存失败:', err);
      saveFailed = true;
      saveRetryBtn.classList.remove('hidden');
    } finally {
      saveInFlight = false;
      if (saveQueued) {
        saveQueued = false;
        await saveToServer();
      }
    }
  }

  function scheduleSave() {
    if (saveInFlight) {
      saveQueued = true;
      return;
    }
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = setTimeout(saveToServer, 500);
  }

  // ── 同步提示环 ──
  function syncHintRing() {
    // 延迟查询确保 DOM 就绪
    if (!hintRing) {
      hintRing = document.querySelector('.hint-ring');
    }
    if (!hintRing) return;
    if (!hintPiece || paused || solved || !levelData) {
      hintRing.classList.add('hidden');
      return;
    }

    var targetBtn = document.getElementById('piece-' + hintPiece.row + '-' + hintPiece.col);
    if (!targetBtn) {
      hintRing.classList.add('hidden');
      return;
    }

    // 使用 #board-wrap 作为定位参考
    var bw = boardWrap || boardCanvas.parentElement;
    if (!bw) {
      hintRing.classList.add('hidden');
      return;
    }

    var boardRect = bw.getBoundingClientRect();
    var btnRect = targetBtn.getBoundingClientRect();

    var size = Math.max(btnRect.width, btnRect.height, 32);
    var left = btnRect.left - boardRect.left + (btnRect.width - size) / 2;
    var top = btnRect.top - boardRect.top + (btnRect.height - size) / 2;

    hintRing.style.left = left + 'px';
    hintRing.style.top = top + 'px';
    hintRing.style.width = size + 'px';
    hintRing.style.height = size + 'px';
    hintRing.classList.remove('hidden');
  }

  // ── 更新显示 ──
  function updateDisplay() {
    levelEl.textContent = String(currentLevelId);
    movesEl.textContent = String(moves);

    var bestKey = String(currentLevelId);
    if (bestMoves[bestKey] !== undefined) {
      bestEl.textContent = String(bestMoves[bestKey]);
    } else {
      bestEl.textContent = '-';
    }

    // 星级显示：通关后显示当前尝试星级，否则显示历史最佳
    if (solved) {
      starsEl.textContent = String(computeAttemptStars());
    } else if (stars[bestKey] !== undefined) {
      starsEl.textContent = String(stars[bestKey]);
    }

    // 更新地图：确保节点存在并同步状态
    var mapGrid = document.getElementById('map-grid');
    if (mapGrid && mapGrid.children.length === 0) {
      for (var lvl = 1; lvl <= 12; lvl++) {
        var node = document.createElement('button');
        node.id = 'level-' + lvl;
        node.className = 'map-node';
        node.setAttribute('data-level', String(lvl));
        node.type = 'button';
        node.style.display = 'flex';
        node.style.flexDirection = 'column';
        node.style.alignItems = 'center';
        node.style.gap = '2px';
        var numLine = document.createElement('div');
        numLine.textContent = String(lvl);
        numLine.style.fontWeight = 'bold';
        numLine.style.fontSize = '1.1em';
        node.appendChild(numLine);
        var starSpan = document.createElement('span');
        starSpan.id = 'stars-' + lvl;
        starSpan.className = 'node-stars';
        starSpan.style.display = 'block';
        starSpan.style.fontSize = '0.85em';
        starSpan.style.color = '#f0d060';
        node.appendChild(starSpan);
        mapGrid.appendChild(node);
      }
    }
    for (var i = 1; i <= 12; i++) {
      var levelDiv = document.getElementById('level-' + i);
      if (levelDiv) {
        if (unlocked.indexOf(i) !== -1) {
          levelDiv.removeAttribute('data-locked');
          levelDiv.style.opacity = '1';
          levelDiv.style.color = '#e8e0d0';
        } else {
          levelDiv.setAttribute('data-locked', 'true');
          levelDiv.style.opacity = '0.55';
          levelDiv.style.color = '#c0b8a8';
        }
      }
      var starSpan = document.getElementById('stars-' + i);
      if (starSpan && stars[String(i)] !== undefined) {
        var s = Number(stars[String(i)]);
        starSpan.textContent = String(s);
      }
    }

    // 同步提示环
    syncHintRing();
  }

  // ── 键盘事件处理 ──
  function handleKeydown(e) {
    // 忽略输入框中的按键
    if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA' || e.target.tagName === 'SELECT') return;

    var key = e.key;

    // Esc 暂停/恢复
    if (key === 'Escape') {
      e.preventDefault();
      if (paused) {
        paused = false;
        pausedEl.classList.add('hidden');
      } else {
        paused = true;
        pausedEl.classList.remove('hidden');
      }
      return;
    }

    // 暂停时阻止其他键盘操作
    if (paused) return;

    // 结算时阻止操作（但允许 Esc）
    if (solved) return;

    // 方向键移动焦点
    if (key === 'ArrowUp') {
      e.preventDefault();
      moveFocus(-1, 0);
      return;
    }
    if (key === 'ArrowDown') {
      e.preventDefault();
      moveFocus(1, 0);
      return;
    }
    if (key === 'ArrowLeft') {
      e.preventDefault();
      moveFocus(0, -1);
      return;
    }
    if (key === 'ArrowRight') {
      e.preventDefault();
      moveFocus(0, 1);
      return;
    }

    // 空格旋转当前焦点器件
    if (key === ' ') {
      e.preventDefault();
      handlePieceClick(focusRow, focusCol);
      return;
    }

    // Z 撤销
    if (key === 'z' || key === 'Z') {
      e.preventDefault();
      if (actionHistory.length === 0) {
        moves = 0;
        actionHistory = [];
        orientations = {};
        solved = false;
        resultEl.textContent = '';
        starsEl.textContent = '0';
        hintPiece = null;
        updateDisplay();
        runEngine();
        return;
      }

      var last = actionHistory.pop();
      moves--;

      // 恢复朝向
      var undoKey = last.row + '-' + last.col;
      var undoPiece = levelData.pieces.find(function(p) { return p.row === last.row && p.col === last.col; });
      if (undoPiece) {
        if (undoPiece.type === 'filter') {
          var order = ['up', 'right', 'down', 'left'];
          var idx = order.indexOf(orientations[undoKey]);
          if (idx !== -1) {
            orientations[undoKey] = order[(idx + 3) % 4];
          } else {
            delete orientations[undoKey];
          }
        } else {
          orientations[undoKey] = (orientations[undoKey] || undoPiece.orientation) === '/' ? '\\' : '/';
        }
      }

      // 更新焦点到撤销的器件
      focusRow = last.row;
      focusCol = last.col;

      solved = false;
      resultEl.textContent = '';
      hintPiece = null;
      updateDisplay();
      runEngine();
      updateFocusVisual();
      scheduleSave();
      return;
    }

    // R 重开
    if (key === 'r' || key === 'R') {
      e.preventDefault();
      moves = 0;
      actionHistory = [];
      orientations = {};
      solved = false;
      resultEl.textContent = '';
      starsEl.textContent = '0';
      hintPiece = null;
      showingEnding = false;
      if (replayBtn) replayBtn.classList.add('hidden');
      if (nextBtn) nextBtn.classList.add('hidden');
      updateDisplay();
      runEngine();
      initFocus();
      return;
    }
  }

  // ── 事件绑定 ──
  function bindEvents() {
    // 键盘事件
    document.addEventListener('keydown', handleKeydown);

    // Canvas 点击事件
    boardCanvas.addEventListener('click', function(e) {
      if (paused || solved) return;

      var rect = boardCanvas.getBoundingClientRect();
      var x = e.clientX - rect.left;
      var y = e.clientY - rect.top;

      // 计算点击的格子
      if (!levelData) return;

      var cellSize = Math.floor(Math.min(
        (rect.width * 0.85) / levelData.size[1],
        (rect.height * 0.85) / levelData.size[0],
        100
      ));
      var offsetX = (rect.width - cellSize * levelData.size[1]) / 2;
      var offsetY = (rect.height - cellSize * levelData.size[0]) / 2;

      var col = Math.floor((x - offsetX) / cellSize) + 1;
      var row = Math.floor((y - offsetY) / cellSize) + 1;

      if (row >= 1 && row <= levelData.size[0] && col >= 1 && col <= levelData.size[1]) {
        handlePieceClick(row, col);
      }
    });

    // 暂停
    pauseBtn.addEventListener('click', function() {
      paused = true;
      pausedEl.classList.remove('hidden');
      syncHintRing();
    });

    // 恢复
    resumeBtn.addEventListener('click', function() {
      paused = false;
      pausedEl.classList.add('hidden');
      syncHintRing();
    });

    // 撤销
    undoBtn.addEventListener('click', function() {
      if (paused) return;
      if (actionHistory.length === 0) {
        moves = 0;
        actionHistory = [];
        orientations = {};
        solved = false;
        resultEl.textContent = '';
        starsEl.textContent = '0';
        hintPiece = null;
        updateDisplay();
        runEngine();
        return;
      }

      var last = actionHistory.pop();
      moves--;

      // 恢复朝向
      var key = last.row + '-' + last.col;
      var piece = levelData.pieces.find(function(p) { return p.row === last.row && p.col === last.col; });
      if (piece) {
        if (piece.type === 'filter') {
          var order = ['up', 'right', 'down', 'left'];
          var idx = order.indexOf(orientations[key]);
          if (idx !== -1) {
            orientations[key] = order[(idx + 3) % 4];
          } else {
            delete orientations[key];
          }
        } else {
          orientations[key] = (orientations[key] || piece.orientation) === '/' ? '\\' : '/';
        }
      }

      solved = false;
      resultEl.textContent = '';
      hintPiece = null;
      updateDisplay();
      runEngine();
      scheduleSave();
    });

    // 重开
    resetBtn.addEventListener('click', function() {
      if (paused) return;
      moves = 0;
      actionHistory = [];
      orientations = {};
      solved = false;
      resultEl.textContent = '';
      starsEl.textContent = '0';
      hintPiece = null;
      showingEnding = false;
      if (replayBtn) replayBtn.classList.add('hidden');
      if (nextBtn) nextBtn.classList.add('hidden');
      updateDisplay();
      runEngine();
      initFocus();
    });

    // 提示
    hintBtn.addEventListener('click', function() {
      if (paused || solved) return;

      // 找一个可旋转器件作为提示
      var rotatablePieces = levelData.pieces.filter(function(p) {
        return ['slimirror', 'reverse-slimirror', 'splitter', 'filter'].indexOf(p.type) !== -1;
      });

      if (rotatablePieces.length > 0) {
        // 尝试找到能帮助通关的器件
        var found = false;
        for (var i = 0; i < rotatablePieces.length; i++) {
          var piece = rotatablePieces[i];
          var key = piece.row + '-' + piece.col;
          var orig = orientations[key] || piece.orientation;
          var newOri;

          if (piece.type === 'filter') {
            var order = ['up', 'right', 'down', 'left'];
            var idx = order.indexOf(orig);
            newOri = order[(idx + 1) % 4];
          } else {
            newOri = orig === '/' ? '\\' : '/';
          }

          orientations[key] = newOri;
          var result = runEngine();
          orientations[key] = orig;

          if (result.solved) {
            hintPiece = { row: piece.row, col: piece.col };
            found = true;
            break;
          }
        }

        if (!found) {
          hintPiece = { row: rotatablePieces[0].row, col: rotatablePieces[0].col };
        }
      }

      // 不增加步数
      runEngine();
      // 更新显示并同步提示环
      updateDisplay();
    });

    // 重玩
    replayBtn.addEventListener('click', function() {
      moves = 0;
      actionHistory = [];
      orientations = {};
      solved = false;
      resultEl.textContent = '';
      starsEl.textContent = '0';
      hintPiece = null;
      showingEnding = false;
      if (replayBtn) replayBtn.classList.add('hidden');
      if (nextBtn) nextBtn.classList.add('hidden');
      updateDisplay();
      runEngine();
      initFocus();
    });

    // 下一关
    nextBtn.addEventListener('click', function() {
      if (!solved) return;
      if (currentLevelId >= 12) return;

      currentLevelId++;
      moves = 0;
      actionHistory = [];
      orientations = {};
      solved = false;
      resultEl.textContent = '';
      starsEl.textContent = '0';
      hintPiece = null;
      showingEnding = false;
      if (replayBtn) replayBtn.classList.add('hidden');
      if (nextBtn) nextBtn.classList.add('hidden');

      levelData = getBuiltinLevel(currentLevelId);
      updateDisplay();
      runEngine();
      createPieceButtons();
      initFocus();
      scheduleSave();
    });

    // 地图
    mapBtn.addEventListener('click', function() {
      mapModal.classList.remove('hidden');
    });

    // 关闭地图
    var closeBtn = mapModal.querySelector('.close');
    if (closeBtn) {
      closeBtn.addEventListener('click', function() {
        mapModal.classList.add('hidden');
      });
    }

    // 点击地图关卡
    var mapGrid = document.getElementById('map-grid');
    if (mapGrid) {
      mapGrid.addEventListener('click', function(e) {
        var target = e.target;
        while (target && target !== mapGrid) {
          if (target.hasAttribute('data-level')) {
            var lvlId = parseInt(target.getAttribute('data-level'), 10);
            if (unlocked.indexOf(lvlId) !== -1) {
              currentLevelId = lvlId;
              moves = 0;
              actionHistory = [];
              orientations = {};
              solved = false;
              resultEl.textContent = '';
              starsEl.textContent = '0';
              hintPiece = null;
              showingEnding = false;
              if (replayBtn) replayBtn.classList.add('hidden');
              if (nextBtn) nextBtn.classList.add('hidden');
              levelData = getBuiltinLevel(currentLevelId);
              updateDisplay();
              runEngine();
              createPieceButtons();
              initFocus();
              mapModal.classList.add('hidden');
              scheduleSave();
            }
            return;
          }
          target = target.parentElement;
        }
      });
    }

    // 保存失败重试按钮
    if (saveRetryBtn) {
      saveRetryBtn.addEventListener('click', function() {
        saveQueued = false;
        saveFailed = false;
        if (saveTimer) clearTimeout(saveTimer);
        saveTimer = null;
        saveToServer();
      });
    }
  }

  // ── 启动 ──
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
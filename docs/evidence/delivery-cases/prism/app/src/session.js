'use strict';

const { calculateLightPath } = require('./engine.js');

// Session state machine
class Session {
  constructor() {
    this.levelId = 1;
    this.moves = 0;
    this.orientations = {};
    this.paused = false;
    this.result = null;
    this.hintPiece = null;
    this.actionHistory = [];
  }

  // Apply a click or rotate action
  click(row, col) {
    if (this.paused) return this.getState();

    const level = this.getCurrentLevel();
    if (!level) return this.getState();

    const piece = level.pieces.find(p => p.row === row && p.col === col);
    if (!piece) return this.getState();

    const rotatableTypes = ['slimirror', 'reverse-slimirror', 'splitter', 'filter'];
    if (!rotatableTypes.includes(piece.type)) return this.getState();

    // Record action
    this.actionHistory.push({ row, col });
    this.moves++;

    // Update orientation
    const key = `${row}-${col}`;
    if (piece.type === 'filter') {
      // Rotate 90° clockwise: up->right->down->left->up
      const order = ['up', 'right', 'down', 'left'];
      const idx = order.indexOf(this.orientations[key] || piece.orientation);
      if (idx === -1) this.orientations[key] = 'up';
      else this.orientations[key] = order[(idx + 1) % 4];
    } else {
      // mirror, reverse-slimirror, splitter: toggle between '/' and '\'
      this.orientations[key] = (this.orientations[key] || piece.orientation) === '/' ? '\\' : '/';
    }

    // Check if solved
    const result = calculateLightPath(level, this.orientations);
    if (result.solved) {
      this.result = 'solved';
    }

    return this.getState();
  }

  // Undo last action
  undo() {
    if (this.paused) return this.getState();

    if (this.actionHistory.length === 0) return this.getState();

    const lastAction = this.actionHistory.pop();
    this.moves--;

    // Revert orientation
    const key = `${lastAction.row}-${lastAction.col}`;
    const piece = this.getCurrentLevel().pieces.find(p => p.row === lastAction.row && p.col === lastAction.col);
    if (piece) {
      if (piece.type === 'filter') {
        // Reverse rotation
        const order = ['up', 'right', 'down', 'left'];
        const idx = order.indexOf(this.orientations[key]);
        if (idx !== -1) {
          this.orientations[key] = order[(idx + 3) % 4]; // Reverse 90°
        } else {
          delete this.orientations[key];
        }
      } else {
        // Toggle back
        this.orientations[key] = (this.orientations[key] || piece.orientation) === '/' ? '\\' : '/';
      }
    }

    // Reset result if needed
    if (this.result === 'solved') {
      this.result = null;
    }

    return this.getState();
  }

  // Reset moves without deleting history
  reset() {
    if (this.paused) return this.getState();

    this.moves = 0;
    this.actionHistory = [];
    this.result = null;
    this.hintPiece = null;
    this.orientations = {};

    return this.getState();
  }

  // Pause the game
  pause() {
    this.paused = true;
    return this.getState();
  }

  // Resume the game
  resume() {
    this.paused = false;
    return this.getState();
  }

  // Get a hint for one piece
  hint() {
    if (this.paused) return this.getState();

    const level = this.getCurrentLevel();
    if (!level) return this.getState();

    // Find a rotatable piece that isn't already solved
    const rotatablePieces = level.pieces.filter(p =>
      ['slimirror', 'reverse-slimirror', 'splitter', 'filter'].includes(p.type)
    );

    // Try to find a piece that would help solve the level
    for (const piece of rotatablePieces) {
      const key = `${piece.row}-${piece.col}`;
      const originalOrientation = this.orientations[key] || piece.orientation;
      
      // Try toggling the orientation
      let newOrientation;
      if (piece.type === 'filter') {
        const order = ['up', 'right', 'down', 'left'];
        const idx = order.indexOf(originalOrientation);
        if (idx === -1) newOrientation = 'up';
        else newOrientation = order[(idx + 1) % 4];
      } else {
        newOrientation = originalOrientation === '/' ? '\\' : '/';
      }

      // Temporarily set orientation to test
      this.orientations[key] = newOrientation;
      const result = calculateLightPath(level, this.orientations);
      this.orientations[key] = originalOrientation; // revert

      if (result.solved) {
        this.hintPiece = { row: piece.row, col: piece.col };
        return this.getState();
      }
    }

    // No helpful piece found - set hintPiece to first rotatable piece
    this.hintPiece = { row: rotatablePieces[0].row, col: rotatablePieces[0].col };
    return this.getState();
  }

  // Go to next level
  next() {
    if (this.result !== 'solved') return this.getState();

    // For level 12, don't advance further
    if (this.levelId === 12) {
      return this.getState();
    }

    this.levelId++;
    this.moves = 0;
    this.actionHistory = [];
    this.result = null;
    this.hintPiece = null;
    this.orientations = {};

    return this.getState();
  }

  // Replay current level
  replay() {
    this.moves = 0;
    this.actionHistory = [];
    this.result = null;
    this.hintPiece = null;
    this.orientations = {};

    return this.getState();
  }

  // Get current level data
  getCurrentLevel() {
    const levelsModule = require('./levels.js');
    const levelMap = {};
    if (Array.isArray(levelsModule)) {
      for (const l of levelsModule) {
        levelMap[l.id] = l;
      }
    } else if (levelsModule && typeof levelsModule === 'object') {
      for (const key of Object.keys(levelsModule)) {
        const val = levelsModule[key];
        if (val && typeof val === 'object' && val.id !== undefined) {
          levelMap[val.id] = val;
        }
      }
    }
    return levelMap[this.levelId];
  }

  // Get session state
  getState() {
    return {
      levelId: this.levelId,
      moves: this.moves,
      orientations: this.orientations,
      paused: this.paused,
      result: this.result,
      hintPiece: this.hintPiece,
      actionHistory: this.actionHistory
    };
  }
}

module.exports = Session;
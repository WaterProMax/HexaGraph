'use strict';

const fs = require('fs');
const path = require('path');
const { starsFor } = require('./stars.js');

function getDataDir() {
  return process.env.HEXAGRAPH_DATA_DIR || path.join(__dirname, '..', 'data');
}

function getSaveFile() {
  return path.join(getDataDir(), 'save.json');
}

// Module-level Promise write queue for serializing save operations
let writeQueue = Promise.resolve();

function ensureDataDir() {
  const dir = getDataDir();
  if (!fs.existsSync(dir)) {
    fs.mkdirSync(dir, { recursive: true });
  }
}

function defaultSave() {
  return {
    currentLevel: 1,
    history: [],
    bestMoves: {},
    stars: {},
    unlocked: [1]
  };
}

function readSave() {
  ensureDataDir();

  const saveFile = getSaveFile();
  if (!fs.existsSync(saveFile)) {
    return defaultSave();
  }

  let raw;
  try {
    raw = fs.readFileSync(saveFile, 'utf8');
  } catch (err) {
    return defaultSave();
  }

  try {
    return JSON.parse(raw);
  } catch (err) {
    // Backup corrupt file before reinitializing
    const timestamp = Date.now();
    const corruptBackup = saveFile + '.corrupt-' + timestamp;
    try {
      fs.copyFileSync(saveFile, corruptBackup);
    } catch (_) {
      // Ignore backup failure; proceed to init
    }
    return defaultSave();
  }
}

function writeSave(save) {
  ensureDataDir();

  const saveFile = getSaveFile();

  // Serialize writes through the module-level queue
  writeQueue = writeQueue.then(() => {
    return new Promise((resolve, reject) => {
      const tmpFile = saveFile + '.tmp-' + Date.now() + '-' + Math.random().toString(36).slice(2, 8);
      try {
        fs.writeFileSync(tmpFile, JSON.stringify(save, null, 2), 'utf8');
        fs.renameSync(tmpFile, saveFile);
        resolve();
      } catch (err) {
        // Cleanup temp file on failure
        try { fs.unlinkSync(tmpFile); } catch (_) {}
        reject(err);
      }
    });
  }).catch((err) => {
    // Reset the queue so subsequent writes can still succeed
    writeQueue = Promise.resolve();
    throw err;
  });

  return writeQueue;
}

function updateBestAndStars(levelId, moves) {
  const save = readSave();

  // Load level data to get optimal for stars calculation
  const levelsModule = require('./levels.js');
  const levelList = Array.isArray(levelsModule)
    ? levelsModule
    : (levelsModule && Array.isArray(levelsModule.LEVELS)
        ? levelsModule.LEVELS
        : Object.values(levelsModule || {}).filter(v => v && typeof v === 'object' && v.id !== undefined));
  const level = levelList.find(l => l && l.id === levelId);
  if (!level) {
    throw new Error(`关卡 ${levelId} 不存在`);
  }

  const stars = starsFor(level, moves);

  // Don't overwrite a better record: bestMoves takes smaller, stars takes higher
  const prevBest = save.bestMoves[String(levelId)];
  if (prevBest === undefined || moves < prevBest) {
    save.bestMoves[String(levelId)] = moves;
  }
  const prevStars = save.stars[String(levelId)];
  if (prevStars === undefined || stars > prevStars) {
    save.stars[String(levelId)] = stars;
  }

  // Unlock next level only if levelId < 12
  if (levelId < 12) {
    const nextLevel = levelId + 1;
    if (!save.unlocked.includes(nextLevel)) {
      save.unlocked.push(nextLevel);
    }
  }

  return writeSave(save);
}

function loadSave() {
  return readSave();
}

module.exports = { readSave, writeSave, updateBestAndStars, loadSave };
'use strict';

const fs = require('node:fs');
const fsp = require('node:fs/promises');
const path = require('node:path');

const DEFAULT_DATA_DIR = path.resolve(__dirname, '..', 'data');
const DEFAULT_FILE = path.join(DEFAULT_DATA_DIR, 'bookmarks.json');

/**
 * File-backed bookmark store.
 *
 * Contract (interface C4):
 *   - read()  -> array of bookmarks (empty array when the file is missing)
 *   - write(bookmarks) -> persists the full collection, returns it
 *
 * Guarantees:
 *   - the data directory is created on demand
 *   - a missing file is treated as an empty collection
 *   - writes are serialized: concurrent write() calls run one after another
 *     in call order, so the last call always wins and no partial state leaks.
 */
class BookmarkStore {
  constructor(options = {}) {
    const filePath = options.filePath || options.file || DEFAULT_FILE;
    this.filePath = path.resolve(filePath);
    this.dataDir = path.dirname(this.filePath);
    // Tail of the write queue; every write chains onto it.
    this._queue = Promise.resolve();
  }

  /** Read the persisted collection. Missing file/dir => empty array. */
  async read() {
    let raw;
    try {
      raw = await fsp.readFile(this.filePath, 'utf8');
    } catch (err) {
      if (err && err.code === 'ENOENT') return [];
      throw err;
    }

    const trimmed = raw.trim();
    if (trimmed === '') return [];

    let parsed;
    try {
      parsed = JSON.parse(trimmed);
    } catch (err) {
      throw new Error(`Corrupt bookmark file at ${this.filePath}: ${err.message}`);
    }

    if (!Array.isArray(parsed)) {
      throw new Error(`Corrupt bookmark file at ${this.filePath}: expected an array`);
    }
    return parsed;
  }

  /** Synchronous read, handy for startup paths. */
  readSync() {
    let raw;
    try {
      raw = fs.readFileSync(this.filePath, 'utf8');
    } catch (err) {
      if (err && err.code === 'ENOENT') return [];
      throw err;
    }
    const trimmed = raw.trim();
    if (trimmed === '') return [];
    const parsed = JSON.parse(trimmed);
    if (!Array.isArray(parsed)) {
      throw new Error(`Corrupt bookmark file at ${this.filePath}: expected an array`);
    }
    return parsed;
  }

  /**
   * Persist the full collection. Calls are serialized through an internal
   * promise chain so overlapping writes never interleave.
   */
  write(bookmarks) {
    if (!Array.isArray(bookmarks)) {
      return Promise.reject(new TypeError('bookmarks must be an array'));
    }
    // Snapshot now so later mutation by the caller cannot affect this write.
    const snapshot = JSON.parse(JSON.stringify(bookmarks));

    const run = async () => {
      await fsp.mkdir(this.dataDir, { recursive: true });
      const payload = `${JSON.stringify(snapshot, null, 2)}\n`;
      const tmpPath = `${this.filePath}.${process.pid}.${Date.now()}.tmp`;
      await fsp.writeFile(tmpPath, payload, 'utf8');
      await fsp.rename(tmpPath, this.filePath);
      return snapshot;
    };

    const result = this._queue.then(run, run);
    // Keep the chain alive even if this write rejects.
    this._queue = result.then(
      () => undefined,
      () => undefined,
    );
    return result;
  }
}

function createStore(options = {}) {
  return new BookmarkStore(options);
}

module.exports = {
  BookmarkStore,
  createStore,
  DEFAULT_DATA_DIR,
  DEFAULT_FILE,
};

'use strict';

/**
 * M5 批次追溯与查询（接口 C8）
 *
 * 职责：
 *  - 按批号搜索（子串、忽略大小写）与状态过滤生产单；
 *  - 为每个生产单提供时间线、配方快照、关联出入库流水与成本；
 *  - 支持库存流水反查生产单（ledger 条目带 batchCode，可回查对应生产单）；
 *  - 汇总本机当天完工产出（todayFinished）与累计成品克数（finishedTotal）。
 *
 * 数据通过 M1 持久化存储（C7）读取，数据目录由 HEXAGRAPH_DATA_DIR 决定。
 * 仅使用 Node.js 标准库。
 */

const store = require('./store.js');

const STATUS_DONE = '已完成';

class TraceError extends Error {
  constructor(message, status, code) {
    super(message);
    this.name = 'TraceError';
    this.status = status || 400;
    this.statusCode = this.status;
    this.code = code || 'BAD_REQUEST';
  }
}

function isPlainObject(value) {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function clone(value) {
  return JSON.parse(JSON.stringify(value));
}

function itemsOf(data) {
  return isPlainObject(data) && Array.isArray(data.items) ? data.items : [];
}

/** 本机当天（本地时区）的日期键 YYYY-MM-DD。 */
function localDateKey(value) {
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, '0');
  const day = String(date.getDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
}

function normalizeQuery(query) {
  const input = isPlainObject(query) ? query : {};
  const result = {};

  if (input.code !== undefined && input.code !== null) {
    if (typeof input.code !== 'string') {
      throw new TraceError('批号搜索必须是字符串', 400);
    }
    const code = input.code.trim();
    if (code.length > 0) result.code = code;
  }

  if (input.status !== undefined && input.status !== null) {
    if (typeof input.status !== 'string') {
      throw new TraceError('状态过滤必须是字符串', 400);
    }
    const status = input.status.trim();
    if (status.length > 0) result.status = status;
  }

  return result;
}

function matchesCode(batch, code) {
  if (!code) return true;
  const target = String(batch.code || '').toLowerCase();
  return target.includes(code.toLowerCase());
}

function matchesStatus(batch, status) {
  if (!status) return true;
  return batch.status === status;
}

/** 关联流水：按 batchCode 反查 Ledger。 */
function ledgerOfBatch(ledger, code) {
  return ledger.filter((entry) => isPlainObject(entry) && entry.batchCode === code);
}

function costOf(batch) {
  return {
    lossRate: typeof batch.lossRate === 'number' ? batch.lossRate : null,
    unitCost: typeof batch.unitCost === 'number' ? batch.unitCost : null,
    yieldGrams: typeof batch.yieldGrams === 'number' ? batch.yieldGrams : null,
  };
}

function decorate(batch, ledger) {
  const entries = ledgerOfBatch(ledger, batch.code);
  return {
    ...clone(batch),
    timeline: Array.isArray(batch.timeline) ? clone(batch.timeline) : [],
    recipeSnapshot: isPlainObject(batch.recipeSnapshot) ? clone(batch.recipeSnapshot) : null,
    priceSnapshot: isPlainObject(batch.priceSnapshot) ? clone(batch.priceSnapshot) : null,
    ledger: clone(entries),
    cost: costOf(batch),
  };
}

/**
 * 查询生产单列表（C8）。
 * @param {{code?: string, status?: string}} query 批号搜索 / 状态过滤
 * @param {{dataDir?: string}} options
 * @returns {Promise<{batches: object[], todayFinished: number, finishedTotal: number}>}
 */
async function listBatches(query, options = {}) {
  const filter = normalizeQuery(query);
  const batchData = await store.readEntity('Batch', options);
  const ledgerData = await store.readEntity('Ledger', options);
  const batches = itemsOf(batchData).filter(isPlainObject);
  const ledger = itemsOf(ledgerData).filter(isPlainObject);

  const selected = batches
    .filter((batch) => matchesCode(batch, filter.code) && matchesStatus(batch, filter.status))
    .map((batch) => decorate(batch, ledger));

  const today = localDateKey(new Date());
  let todayFinished = 0;
  let finishedTotal = 0;
  for (const batch of batches) {
    if (batch.status !== STATUS_DONE) continue;
    const grams = typeof batch.yieldGrams === 'number' ? batch.yieldGrams : 0;
    finishedTotal += grams;
    const finishedAt = batch.finishedAt || batch.updatedAt;
    if (finishedAt && localDateKey(finishedAt) === today) {
      todayFinished += grams;
    }
  }

  return { batches: selected, todayFinished, finishedTotal };
}

/**
 * 库存流水反查生产单：返回流水条目及其对应生产单（含时间线、快照、成本）。
 * @param {{batchCode?: string, type?: string}} query
 */
async function traceLedger(query, options = {}) {
  const input = isPlainObject(query) ? query : {};
  const batchData = await store.readEntity('Batch', options);
  const ledgerData = await store.readEntity('Ledger', options);
  const batches = itemsOf(batchData).filter(isPlainObject);
  const ledger = itemsOf(ledgerData).filter(isPlainObject);

  const code = typeof input.batchCode === 'string' ? input.batchCode.trim() : '';
  const type = typeof input.type === 'string' ? input.type.trim() : '';

  const entries = ledger
    .filter((entry) => (code ? entry.batchCode === code : true))
    .filter((entry) => (type ? entry.type === type : true))
    .map((entry) => {
      const batch = batches.find((item) => item.code === entry.batchCode) || null;
      return {
        ...clone(entry),
        batch: batch ? decorate(batch, ledger) : null,
      };
    });

  return entries;
}

/** 按批号取单个生产单的完整追溯视图；不存在返回 null。 */
async function getBatchTrace(code, options = {}) {
  if (typeof code !== 'string' || code.trim().length === 0) {
    throw new TraceError('批号必须是非空字符串', 400);
  }
  const target = code.trim();
  const batchData = await store.readEntity('Batch', options);
  const ledgerData = await store.readEntity('Ledger', options);
  const batches = itemsOf(batchData).filter(isPlainObject);
  const ledger = itemsOf(ledgerData).filter(isPlainObject);
  const batch = batches.find((item) => item.code === target);
  if (!batch) return null;
  return decorate(batch, ledger);
}

module.exports = {
  TraceError,
  listBatches,
  traceLedger,
  getBatchTrace,
};

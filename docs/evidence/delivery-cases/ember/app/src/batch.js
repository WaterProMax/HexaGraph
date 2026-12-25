'use strict';

/**
 * M4 生产单与状态流转（接口 C4 / C5 / C6）
 *
 * 职责：
 *  - 按唯一批号开单，服务端独立重算配方用量与费用，保存配方与单价快照；
 *  - 开单时原子预留两豆（可用 = 实存 - 预留），任一豆不足或批号重复返回 409，无部分写入；
 *  - 取消仅“待烘焙”可操作，释放全部预留并保留记录；
 *  - 开炉仅“待烘焙”可操作，转“烘焙中”，同步扣减实存与预留并写出库流水（只扣一次）；
 *  - 完工仅“烘焙中”可操作，成品克重为正整数且不大于投料，一次入成品库并计算损耗率与单位成本。
 *
 * 数据通过 M1 持久化存储（C7）读写，数据目录由 HEXAGRAPH_DATA_DIR 决定。
 * 仅使用 Node.js 标准库。
 */

const store = require('./store.js');
const stock = require('./stock.js');
const recipe = require('./recipe.js');

const { BEANS, BEAN_PRICES, round2 } = stock;

/** 生产单状态 */
const STATUS = Object.freeze({
  PENDING: '待烘焙',
  ROASTING: '烘焙中',
  DONE: '已完成',
});

class BatchError extends Error {
  constructor(message, status, code) {
    super(message);
    this.name = 'BatchError';
    this.status = status;
    this.statusCode = status;
    this.code = code || (status === 409 ? 'CONFLICT' : 'BAD_REQUEST');
  }
}

function isPlainObject(value) {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function normalizeCode(code) {
  if (typeof code !== 'string' || code.trim().length === 0) {
    throw new BatchError('批号必须是非空字符串', 400);
  }
  return code.trim();
}

function normalizeId(id) {
  if (typeof id !== 'string' || id.trim().length === 0) {
    throw new BatchError('生产单标识必须是非空字符串', 400);
  }
  return id.trim();
}

function normalizeYieldGrams(yieldGrams, grams) {
  if (typeof yieldGrams !== 'number' || !Number.isInteger(yieldGrams) || yieldGrams <= 0) {
    throw new BatchError('成品重量无效', 400);
  }
  if (yieldGrams > grams) {
    throw new BatchError('成品重量无效', 400);
  }
  return yieldGrams;
}

function normalizeBatchData(data) {
  return isPlainObject(data) && Array.isArray(data.items) ? data.items : [];
}

function normalizeStockData(data) {
  const items = isPlainObject(data) && Array.isArray(data.items) ? data.items : [];
  const byBean = new Map();
  for (const item of items) {
    if (isPlainObject(item) && BEANS.includes(item.bean)) {
      const actual = Number(item.actual) || 0;
      const reserved = Number(item.reserved) || 0;
      byBean.set(item.bean, { bean: item.bean, actual, reserved, available: actual - reserved });
    }
  }
  return BEANS.map((bean) => byBean.get(bean) || { bean, actual: 0, reserved: 0, available: 0 });
}

function normalizeLedgerData(data) {
  return isPlainObject(data) && Array.isArray(data.items) ? data.items : [];
}

function findBatchIndex(batches, id) {
  const index = batches.findIndex(
    (item) => isPlainObject(item) && (item.id === id || item.code === id),
  );
  if (index < 0) {
    throw new BatchError(`生产单不存在：${id}`, 404, 'NOT_FOUND');
  }
  return index;
}

function clone(value) {
  return JSON.parse(JSON.stringify(value));
}

function buildPriceSnapshot() {
  return { W: BEAN_PRICES.W, N: BEAN_PRICES.N };
}

function buildRecipeSnapshot(calc) {
  return {
    code: calc.recipe,
    name: calc.recipeName,
    usage: { W: calc.usage.W, N: calc.usage.N },
    cost: calc.cost,
    expectedYield: calc.expectedYield,
    lossRate: calc.lossRate,
  };
}

function pushTimeline(batch, action, extra) {
  if (!Array.isArray(batch.timeline)) batch.timeline = [];
  batch.timeline.push({ action, status: batch.status, time: new Date().toISOString(), ...(extra || {}) });
}

/**
 * 开单（C4）：唯一批号 + 配方 + 投料，原子预留两豆，状态“待烘焙”。
 */
async function createBatch(input, options = {}) {
  if (!isPlainObject(input)) {
    throw new BatchError('开单参数必须是对象', 400);
  }
  const code = normalizeCode(input.code);
  // 服务端独立重算（配方与投料校验失败抛 400）。
  const calc = recipe.calculate({ recipe: input.recipe, grams: input.grams });

  const queue = options.queue || store.createWriteQueue();
  const runOptions = { ...options, queue };

  return queue(async () => {
    const batchData = await store.readEntity('Batch', runOptions);
    const batches = normalizeBatchData(batchData);
    if (batches.some((item) => isPlainObject(item) && item.code === code)) {
      throw new BatchError(`批号已存在：${code}`, 409);
    }

    const stockData = await store.readEntity('Stock', runOptions);
    const items = normalizeStockData(stockData);
    const shortage = {};
    for (const bean of BEANS) {
      const target = items.find((item) => item.bean === bean);
      const gap = calc.usage[bean] - target.available;
      if (gap > 0) shortage[bean] = gap;
    }
    if (Object.keys(shortage).length > 0) {
      throw new BatchError('原料不足', 409);
    }

    // 原子预留：先全部校验通过，再一次性写入。
    for (const bean of BEANS) {
      const target = items.find((item) => item.bean === bean);
      target.reserved += calc.usage[bean];
      target.available = target.actual - target.reserved;
    }

    const now = new Date().toISOString();
    const batch = {
      id: code,
      code,
      recipe: calc.recipe,
      grams: calc.grams,
      status: STATUS.PENDING,
      recipeSnapshot: buildRecipeSnapshot(calc),
      priceSnapshot: buildPriceSnapshot(),
      yieldGrams: null,
      lossRate: null,
      unitCost: null,
      createdAt: now,
      updatedAt: now,
      timeline: [{ action: 'create', status: STATUS.PENDING, time: now }],
    };

    await store.writeEntity('Stock', { items }, runOptions);
    await store.writeEntity('Batch', { items: [...batches, batch] }, runOptions);

    return clone(batch);
  });
}

/**
 * 取消（C5）：仅“待烘焙”可取消，释放全部预留，保留记录。
 */
async function cancelBatch(id, options = {}) {
  const batchId = normalizeId(id);
  const queue = options.queue || store.createWriteQueue();
  const runOptions = { ...options, queue };

  return queue(async () => {
    const batchData = await store.readEntity('Batch', runOptions);
    const batches = normalizeBatchData(batchData);
    const index = findBatchIndex(batches, batchId);
    const batch = batches[index];
    if (batch.status !== STATUS.PENDING) {
      throw new BatchError(`当前状态不可取消：${batch.status}`, 409);
    }

    const stockData = await store.readEntity('Stock', runOptions);
    const items = normalizeStockData(stockData);
    const usage = batch.recipeSnapshot.usage;
    for (const bean of BEANS) {
      const target = items.find((item) => item.bean === bean);
      target.reserved = Math.max(0, target.reserved - usage[bean]);
      target.available = target.actual - target.reserved;
    }

    batch.status = '已取消';
    batch.updatedAt = new Date().toISOString();
    pushTimeline(batch, 'cancel');
    batches[index] = batch;

    await store.writeEntity('Stock', { items }, runOptions);
    await store.writeEntity('Batch', { items: batches }, runOptions);

    return clone(batch);
  });
}

/**
 * 开炉（C5）：仅“待烘焙”可开炉，转“烘焙中”，同步扣减实存与预留并写出库流水。
 */
async function startBatch(id, options = {}) {
  const batchId = normalizeId(id);
  const queue = options.queue || store.createWriteQueue();
  const runOptions = { ...options, queue };

  return queue(async () => {
    const batchData = await store.readEntity('Batch', runOptions);
    const batches = normalizeBatchData(batchData);
    const index = findBatchIndex(batches, batchId);
    const batch = batches[index];
    if (batch.status !== STATUS.PENDING) {
      throw new BatchError(`当前状态不可开炉：${batch.status}`, 409);
    }

    const stockData = await store.readEntity('Stock', runOptions);
    const items = normalizeStockData(stockData);
    const ledgerData = await store.readEntity('Ledger', runOptions);
    const ledger = normalizeLedgerData(ledgerData);
    const usage = batch.recipeSnapshot.usage;
    const time = new Date().toISOString();
    const entries = [];

    for (const bean of BEANS) {
      const target = items.find((item) => item.bean === bean);
      target.actual = Math.max(0, target.actual - usage[bean]);
      target.reserved = Math.max(0, target.reserved - usage[bean]);
      target.available = target.actual - target.reserved;
      entries.push({ type: 'out', bean, grams: usage[bean], batchCode: batch.code, time });
    }

    batch.status = STATUS.ROASTING;
    batch.startedAt = time;
    batch.updatedAt = time;
    pushTimeline(batch, 'start');
    batches[index] = batch;

    await store.writeEntity('Stock', { items }, runOptions);
    await store.writeEntity('Ledger', { items: [...ledger, ...entries] }, runOptions);
    await store.writeEntity('Batch', { items: batches }, runOptions);

    return clone(batch);
  });
}

/**
 * 完工（C6）：仅“烘焙中”可操作，成品克重为正整数且不大于投料；
 * 一次入成品库（以 Ledger 的 product-in 流水记录），计算损耗率（一位小数）与单位成本（元/kg，两位小数）。
 */
async function finishBatch(id, yieldGrams, options = {}) {
  const batchId = normalizeId(id);
  const queue = options.queue || store.createWriteQueue();
  const runOptions = { ...options, queue };

  return queue(async () => {
    const batchData = await store.readEntity('Batch', runOptions);
    const batches = normalizeBatchData(batchData);
    const index = findBatchIndex(batches, batchId);
    const batch = batches[index];
    if (batch.status !== STATUS.ROASTING) {
      throw new BatchError(`当前状态不可完工：${batch.status}`, 409);
    }
    const grams = normalizeYieldGrams(yieldGrams, batch.grams);

    const cost = batch.recipeSnapshot.cost;
    const lossRate = Math.round(((batch.grams - grams) / batch.grams) * 1000) / 10;
    const unitCost = round2((cost * 1000) / grams);

    const ledgerData = await store.readEntity('Ledger', runOptions);
    const ledger = normalizeLedgerData(ledgerData);
    const time = new Date().toISOString();

    const entry = { type: 'product-in', bean: null, grams, batchCode: batch.code, time };

    batch.status = STATUS.DONE;
    batch.yieldGrams = grams;
    batch.lossRate = lossRate;
    batch.unitCost = unitCost;
    batch.finishedAt = time;
    batch.updatedAt = time;
    pushTimeline(batch, 'finish', { yieldGrams: grams, lossRate, unitCost });
    batches[index] = batch;

    await store.writeEntity('Ledger', { items: [...ledger, entry] }, runOptions);
    await store.writeEntity('Batch', { items: batches }, runOptions);

    return { batch: clone(batch), lossRate, unitCost };
  });
}

/** 查询单个生产单。 */
async function getBatch(id, options = {}) {
  const batchId = normalizeId(id);
  const batchData = await store.readEntity('Batch', options);
  const batches = normalizeBatchData(batchData);
  const index = findBatchIndex(batches, batchId);
  return clone(batches[index]);
}

/** 列出全部生产单。 */
async function listBatches(options = {}) {
  const batchData = await store.readEntity('Batch', options);
  return clone(normalizeBatchData(batchData));
}

module.exports = {
  STATUS,
  BatchError,
  createBatch,
  cancelBatch,
  startBatch,
  finishBatch,
  getBatch,
  listBatches,
};

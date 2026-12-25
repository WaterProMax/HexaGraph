'use strict';

/**
 * M2 库存与补货（接口 C1 / C2）
 *
 * 职责：
 *  - 维护两豆（W 水洗 / N 日晒）实存、预留、可用与流水；
 *  - 提供库存查询（含可用低于 1000g 的预警标记）；
 *  - 按唯一来货单号补货，重复单号拒绝且不重复入账；
 *  - 单价固定：W 每克 8 分（0.08 元），N 每克 12 分（0.12 元）。
 *
 * 数据通过 M1 持久化存储（C7）读写，数据目录由 HEXAGRAPH_DATA_DIR 决定。
 * 仅使用 Node.js 标准库。
 */

const store = require('./store.js');

/** 豆种 -> 单价（元/克） */
const BEAN_PRICES = Object.freeze({ W: 0.08, N: 0.12 });

/** 豆种 -> 中文名 */
const BEAN_NAMES = Object.freeze({ W: '水洗豆', N: '日晒豆' });

const BEANS = Object.freeze(['W', 'N']);

/** 可用低于该克重时预警 */
const WARNING_THRESHOLD = 1000;

/** 业务错误：HTTP 层按 status 映射。 */
class StockError extends Error {
  constructor(message, status, code) {
    super(message);
    this.name = 'StockError';
    this.status = status;
    this.code = code || (status === 409 ? 'CONFLICT' : 'BAD_REQUEST');
  }
}

function isPlainObject(value) {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function normalizeBean(bean) {
  if (typeof bean !== 'string') {
    throw new StockError('豆种必须是 W 或 N', 400);
  }
  const normalized = bean.trim().toUpperCase();
  if (!BEANS.includes(normalized)) {
    throw new StockError('豆种必须是 W 或 N', 400);
  }
  return normalized;
}

function normalizeGrams(grams) {
  if (typeof grams !== 'number' || !Number.isInteger(grams) || grams <= 0) {
    throw new StockError('克重必须是正整数', 400);
  }
  return grams;
}

function normalizeReceiptNo(receiptNo) {
  if (typeof receiptNo !== 'string' || receiptNo.trim().length === 0) {
    throw new StockError('来货单号必须是非空字符串', 400);
  }
  return receiptNo.trim();
}

function round2(value) {
  return Math.round((value + Number.EPSILON) * 100) / 100;
}

function priceOf(bean) {
  return BEAN_PRICES[bean];
}

/** 由实存与预留推导可用，保证 available = actual - reserved。 */
function withAvailable(item) {
  const actual = Number(item.actual) || 0;
  const reserved = Number(item.reserved) || 0;
  return {
    bean: item.bean,
    actual,
    reserved,
    available: actual - reserved,
  };
}

function normalizeStockData(data) {
  const items = isPlainObject(data) && Array.isArray(data.items) ? data.items : [];
  const byBean = new Map();
  for (const item of items) {
    if (isPlainObject(item) && BEANS.includes(item.bean)) {
      byBean.set(item.bean, withAvailable(item));
    }
  }
  // 缺失的豆种按 0 补齐，保证视图始终包含两豆。
  return BEANS.map((bean) => byBean.get(bean) || { bean, actual: 0, reserved: 0, available: 0 });
}

function normalizeLedgerData(data) {
  return isPlainObject(data) && Array.isArray(data.items) ? data.items : [];
}

function buildWarning(items) {
  return items.some((item) => item.available < WARNING_THRESHOLD);
}

/**
 * 库存视图（C1）：两豆实存、预留、可用及流水，附带预警标记。
 */
async function getStock(options = {}) {
  const stockData = await store.readEntity('Stock', options);
  const ledgerData = await store.readEntity('Ledger', options);
  const items = normalizeStockData(stockData);
  const ledger = normalizeLedgerData(ledgerData);
  return {
    items,
    ledger,
    warning: buildWarning(items),
    warningThreshold: WARNING_THRESHOLD,
    prices: { W: BEAN_PRICES.W, N: BEAN_PRICES.N },
  };
}

/**
 * 补货（C2）：按豆种、正整数克重和唯一来货单号入库。
 * 重复单号抛 409，且不重复入账。
 */
async function createReceipt(input, options = {}) {
  if (!isPlainObject(input)) {
    throw new StockError('补货参数必须是对象', 400);
  }
  const bean = normalizeBean(input.bean);
  const grams = normalizeGrams(input.grams);
  const receiptNo = normalizeReceiptNo(input.receiptNo);

  const queue = options.queue || store.createWriteQueue();
  const runOptions = { ...options, queue };

  return queue(async () => {
    const receiptData = await store.readEntity('Receipt', runOptions);
    const receipts = isPlainObject(receiptData) && Array.isArray(receiptData.items) ? receiptData.items : [];
    if (receipts.some((item) => isPlainObject(item) && item.receiptNo === receiptNo)) {
      throw new StockError(`来货单号已存在：${receiptNo}`, 409);
    }

    const stockData = await store.readEntity('Stock', runOptions);
    const items = normalizeStockData(stockData);
    const target = items.find((item) => item.bean === bean);
    target.actual += grams;
    target.available = target.actual - target.reserved;

    const ledgerData = await store.readEntity('Ledger', runOptions);
    const ledger = normalizeLedgerData(ledgerData);
    const time = new Date().toISOString();
    const entry = {
      type: 'in',
      bean,
      grams,
      batchCode: null,
      receiptNo,
      time,
    };

    await store.writeEntity('Receipt', { items: [...receipts, { receiptNo, bean, grams, time }] }, runOptions);
    await store.writeEntity('Stock', { items }, runOptions);
    await store.writeEntity('Ledger', { items: [...ledger, entry] }, runOptions);

    return {
      receipt: { receiptNo, bean, grams, time },
      stock: {
        items,
        ledger: [...ledger, entry],
        warning: buildWarning(items),
        warningThreshold: WARNING_THRESHOLD,
        prices: { W: BEAN_PRICES.W, N: BEAN_PRICES.N },
      },
    };
  });
}

module.exports = {
  BEAN_PRICES,
  BEAN_NAMES,
  BEANS,
  WARNING_THRESHOLD,
  StockError,
  priceOf,
  round2,
  getStock,
  createReceipt,
};

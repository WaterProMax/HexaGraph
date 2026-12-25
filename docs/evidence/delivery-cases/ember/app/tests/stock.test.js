'use strict';

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const { StockError, getStock, createReceipt } = require('../src/stock.js');
const { RecipeError, calculate } = require('../src/recipe.js');

const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'hexagraph-stock-'));

test.after(() => {
  fs.rmSync(dataDir, { recursive: true, force: true });
});

function findItem(stock, bean) {
  const items = Array.isArray(stock.items) ? stock.items : [];
  return items.find((item) => item.bean === bean);
}

test('初始库存 W=6000g N=4000g 且可用=实存-预留', async () => {
  const stock = await getStock({ dataDir });
  const w = findItem(stock, 'W');
  const n = findItem(stock, 'N');
  assert.ok(w, '缺少 W 库存项');
  assert.ok(n, '缺少 N 库存项');
  assert.strictEqual(w.actual, 6000);
  assert.strictEqual(n.actual, 4000);
  assert.strictEqual(w.available, w.actual - w.reserved);
  assert.strictEqual(n.available, n.actual - n.reserved);
  assert.ok(Array.isArray(stock.ledger));
});

test('R01 补货 W 500g 后实存 6500 且流水含 R01 入账', async () => {
  const result = await createReceipt({ bean: 'W', grams: 500, receiptNo: 'R01' }, { dataDir });
  const stock = result && result.stock ? result.stock : result;
  const w = findItem(stock, 'W');
  assert.ok(w, '补货结果缺少 W 库存项');
  assert.strictEqual(w.actual, 6500);
  assert.strictEqual(w.available, w.actual - w.reserved);
  const ledger = Array.isArray(stock.ledger) ? stock.ledger : [];
  const entry = ledger.find((row) => row && row.receiptNo === 'R01');
  assert.ok(entry, '流水缺少 R01 入账记录');
  assert.strictEqual(entry.bean, 'W');
  assert.strictEqual(entry.grams, 500);
});

test('重复单号 R01(bean N) 抛 409 且 N 仍为 4000', async () => {
  await assert.rejects(
    () => createReceipt({ bean: 'N', grams: 500, receiptNo: 'R01' }, { dataDir }),
    (err) => {
      assert.ok(err instanceof StockError);
      assert.strictEqual(err.status, 409);
      return true;
    }
  );
  const stock = await getStock({ dataDir });
  const n = findItem(stock, 'N');
  assert.strictEqual(n.actual, 4000);
});

test('晨雾 2000g 费用 192 产出 1700 缺口 0', async () => {
  const stock = await getStock({ dataDir });
  const result = calculate({ recipe: 'morning-mist', grams: 2000 }, stock);
  assert.deepStrictEqual(result.usage, { W: 1200, N: 800 });
  assert.strictEqual(result.cost, 192);
  assert.strictEqual(result.expectedYield, 1700);
  assert.deepStrictEqual(result.shortage, { W: 0, N: 0 });
});

test('暮色 2000g 费用 216', async () => {
  const stock = await getStock({ dataDir });
  const result = calculate({ recipe: 'dusk', grams: 2000 }, stock);
  assert.deepStrictEqual(result.usage, { W: 600, N: 1400 });
  assert.strictEqual(result.cost, 216);
  assert.strictEqual(result.expectedYield, 1700);
});

test('非法投料 50g 抛 RecipeError 400', async () => {
  const stock = await getStock({ dataDir });
  assert.throws(
    () => calculate({ recipe: 'morning-mist', grams: 50 }, stock),
    (err) => {
      assert.ok(err instanceof RecipeError);
      assert.strictEqual(err.status, 400);
      return true;
    }
  );
});

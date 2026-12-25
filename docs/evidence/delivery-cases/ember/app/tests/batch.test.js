'use strict';

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const batch = require('../src/batch.js');
const stock = require('../src/stock.js');
const store = require('../src/store.js');

function makeDataDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'ember-batch-'));
}

function cleanup(dir) {
  fs.rmSync(dir, { recursive: true, force: true });
}

function availableOf(stockResult, bean) {
  const items = Array.isArray(stockResult) ? stockResult : stockResult.items || stockResult.stock || [];
  const found = items.find((item) => item.bean === bean);
  assert.ok(found, `库存中应存在豆 ${bean}`);
  return found.available;
}

test('生产单开单、取消、开炉、完工全流程', async () => {
  const dataDir = makeDataDir();
  try {
    // ① 初始无生产单
    assert.deepStrictEqual(await batch.listBatches({ dataDir }), []);

    // ② 开单 B01 2000g 晨雾：预留 W1200 / N800
    const b01 = await batch.createBatch(
      { code: 'B01', recipe: 'morning-mist', grams: 2000 },
      { dataDir },
    );
    assert.strictEqual(b01.status, '待烘焙');
    let s = await stock.getStock({ dataDir });
    assert.strictEqual(availableOf(s, 'W'), 4800);
    assert.strictEqual(availableOf(s, 'N'), 3200);

    // ③ B02 9000g 原料不足 409，且无第二单
    await assert.rejects(
      () => batch.createBatch({ code: 'B02', recipe: 'morning-mist', grams: 9000 }, { dataDir }),
      (err) => {
        assert.strictEqual(err.status, 409);
        return true;
      },
    );
    assert.strictEqual((await batch.listBatches({ dataDir })).length, 1);

    // ④ 取消 B01 释放预留
    const cancelled = await batch.cancelBatch('B01', { dataDir });
    assert.strictEqual(cancelled.status, '已取消');
    s = await stock.getStock({ dataDir });
    assert.strictEqual(availableOf(s, 'W'), 6000);
    assert.strictEqual(availableOf(s, 'N'), 4000);

    // ⑤ 开单 B03 并开炉，可用量不再减少；重复开炉 409
    const b03 = await batch.createBatch(
      { code: 'B03', recipe: 'morning-mist', grams: 2000 },
      { dataDir },
    );
    assert.strictEqual(b03.status, '待烘焙');
    const started = await batch.startBatch('B03', { dataDir });
    assert.strictEqual(started.status, '烘焙中');
    s = await stock.getStock({ dataDir });
    assert.strictEqual(availableOf(s, 'W'), 4800);
    await assert.rejects(
      () => batch.startBatch('B03', { dataDir }),
      (err) => {
        assert.strictEqual(err.status, 409);
        return true;
      },
    );

    // ⑥ 成品 2100g 超过投料 400
    await assert.rejects(
      () => batch.finishBatch('B03', 2100, { dataDir }),
      (err) => {
        assert.strictEqual(err.status, 400);
        return true;
      },
    );
    assert.strictEqual((await batch.getBatch('B03', { dataDir })).status, '烘焙中');

    // ⑦ 完工 1600g：损耗 20.0%，成本 120.00/kg
    const res = await batch.finishBatch('B03', 1600, { dataDir });
    const finished = res.batch || res;
    assert.strictEqual(typeof finished.lossRate, 'number');
    assert.strictEqual(finished.lossRate, 20);
    assert.strictEqual(typeof finished.unitCost, 'number');
    assert.strictEqual(finished.unitCost, 120);
    assert.strictEqual(finished.status, '已完成');
    assert.strictEqual(finished.yieldGrams, 1600);

    const fetched = await batch.getBatch('B03', { dataDir });
    assert.strictEqual(fetched.status, '已完成');
    assert.strictEqual(fetched.yieldGrams, 1600);
    assert.strictEqual(fetched.lossRate, 20);
    assert.strictEqual(fetched.unitCost, 120);

    const ledger = await store.readEntity('Ledger', { dataDir });
    const entries = Array.isArray(ledger) ? ledger : ledger.items || [];
    const productIn = entries.find(
      (e) => e.type === 'product-in' && e.batchCode === 'B03' && e.grams === 1600,
    );
    assert.ok(productIn, 'Ledger 应含 product-in 1600g B03 流水');

    // ⑧ 已取消的 B01 不可开炉
    await assert.rejects(
      () => batch.startBatch('B01', { dataDir }),
      (err) => {
        assert.strictEqual(err.status, 409);
        return true;
      },
    );
  } finally {
    cleanup(dataDir);
  }
});

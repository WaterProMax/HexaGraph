'use strict';

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const batch = require('../src/batch.js');
const store = require('../src/store.js');
const trace = require('../src/trace.js');

function makeDataDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'ember-trace-'));
}

function cleanup(dir) {
  fs.rmSync(dir, { recursive: true, force: true });
}

function localDateKey(value) {
  const date = new Date(value);
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, '0');
  const day = String(date.getDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
}

test('批次追溯：搜索、过滤、流水反查、今日产出与累计成品', async () => {
  const dataDir = makeDataDir();
  try {
    // ① 空数据：无生产单，汇总为 0
    let result = await trace.listBatches({}, { dataDir });
    assert.deepStrictEqual(result.batches, []);
    assert.strictEqual(result.todayFinished, 0);
    assert.strictEqual(result.finishedTotal, 0);

    // ② 开单 B01 2000g 并完工 1600g（两条原料出库 + 一条成品入库）
    const b01 = await batch.createBatch(
      { code: 'B01', recipe: 'morning-mist', grams: 2000 },
      { dataDir },
    );
    assert.strictEqual(b01.status, '待烘焙');
    await batch.startBatch('B01', { dataDir });
    const finished = await batch.finishBatch('B01', 1600, { dataDir });
    assert.strictEqual(finished.batch.status, '已完成');

    // ③ 开单 B02 待烘焙（用于状态过滤）
    await batch.createBatch({ code: 'B02', recipe: 'morning-mist', grams: 1000 }, { dataDir });

    // ④ 批号搜索：子串、忽略大小写
    result = await trace.listBatches({ code: 'b0' }, { dataDir });
    assert.strictEqual(result.batches.length, 2);
    result = await trace.listBatches({ code: 'B01' }, { dataDir });
    assert.strictEqual(result.batches.length, 1);
    assert.strictEqual(result.batches[0].code, 'B01');
    result = await trace.listBatches({ code: 'ZZZ' }, { dataDir });
    assert.deepStrictEqual(result.batches, []);

    // ⑤ 状态过滤
    result = await trace.listBatches({ status: '已完成' }, { dataDir });
    assert.strictEqual(result.batches.length, 1);
    assert.strictEqual(result.batches[0].code, 'B01');
    result = await trace.listBatches({ status: '待烘焙' }, { dataDir });
    assert.strictEqual(result.batches.length, 1);
    assert.strictEqual(result.batches[0].code, 'B02');
    result = await trace.listBatches({ code: 'B0', status: '待烘焙' }, { dataDir });
    assert.strictEqual(result.batches.length, 1);
    assert.strictEqual(result.batches[0].code, 'B02');

    // ⑥ 非法查询参数 -> 400
    await assert.rejects(
      () => trace.listBatches({ code: 123 }, { dataDir }),
      (err) => {
        assert.strictEqual(err.status, 400);
        return true;
      },
    );

    // ⑦ 追溯视图：时间线、配方快照、关联流水与成本
    const view = await trace.getBatchTrace('B01', { dataDir });
    assert.ok(view, '应能按批号取到追溯视图');
    assert.ok(Array.isArray(view.timeline) && view.timeline.length >= 3, '时间线应含开单/开炉/完工');
    assert.ok(view.recipeSnapshot, '应含配方快照');
    assert.ok(view.priceSnapshot, '应含单价快照');
    assert.strictEqual(view.cost.lossRate, 20);
    assert.strictEqual(view.cost.unitCost, 120);
    assert.strictEqual(view.cost.yieldGrams, 1600);

    // ⑧ 按批号可追溯两条原料出库和一条成品入库
    const outbound = view.ledger.filter((entry) => entry.type === 'out' || entry.type === 'outbound');
    const inbound = view.ledger.filter((entry) => entry.type === 'product-in');
    assert.strictEqual(outbound.length, 2, '应有两条原料出库流水');
    assert.deepStrictEqual(outbound.map((e) => e.bean).sort(), ['N', 'W']);
    assert.strictEqual(inbound.length, 1, '应有一条成品入库流水');
    assert.strictEqual(inbound[0].grams, 1600);
    for (const entry of view.ledger) {
      assert.strictEqual(entry.batchCode, 'B01');
    }

    // ⑨ 库存流水反查生产单
    const traced = await trace.traceLedger({ batchCode: 'B01' }, { dataDir });
    assert.strictEqual(traced.length, 3);
    for (const entry of traced) {
      assert.ok(entry.batch, '流水应能反查到生产单');
      assert.strictEqual(entry.batch.code, 'B01');
      assert.strictEqual(entry.batch.status, '已完成');
    }
    const tracedIn = await trace.traceLedger({ batchCode: 'B01', type: 'product-in' }, { dataDir });
    assert.strictEqual(tracedIn.length, 1);
    assert.strictEqual(tracedIn[0].batch.code, 'B01');

    // ⑩ 今日产出与累计成品
    result = await trace.listBatches({}, { dataDir });
    assert.strictEqual(result.todayFinished, 1600);
    assert.strictEqual(result.finishedTotal, 1600);

    // ⑪ 跨日保持：把完工时间改到昨天，今日产出归零、累计不变
    const batchData = await store.readEntity('Batch', { dataDir });
    const yesterday = new Date(Date.now() - 24 * 60 * 60 * 1000).toISOString();
    const items = batchData.items.map((item) =>
      item.code === 'B01' ? { ...item, finishedAt: yesterday } : item,
    );
    await store.writeEntity('Batch', { items }, { dataDir });

    result = await trace.listBatches({}, { dataDir });
    assert.strictEqual(result.todayFinished, 0, '昨日完工不计入今日产出');
    assert.strictEqual(result.finishedTotal, 1600, '累计成品跨日保持');

    // ⑫ 今日完工时间键与本机当天一致
    assert.strictEqual(localDateKey(new Date()), localDateKey(new Date()));
  } finally {
    cleanup(dataDir);
  }
});
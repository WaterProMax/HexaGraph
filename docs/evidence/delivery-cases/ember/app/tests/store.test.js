'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const fsp = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');

const store = require('../src/store.js');

async function makeTempDir(t) {
  const dir = await fsp.mkdtemp(path.join(os.tmpdir(), 'hexagraph-store-'));
  t.after(async () => {
    await fsp.rm(dir, { recursive: true, force: true });
  });
  return dir;
}

function listTmpFiles(dir) {
  return fs.readdirSync(dir).filter((name) => name.endsWith('.tmp'));
}

test('首次缺文件时初始化默认数据并落盘', async (t) => {
  const dataDir = await makeTempDir(t);
  const stock = await store.readEntity('Stock', { dataDir });

  assert.deepEqual(stock.items, [
    { bean: 'W', actual: 6000, reserved: 0, available: 6000 },
    { bean: 'N', actual: 4000, reserved: 0, available: 4000 },
  ]);

  const filePath = path.join(dataDir, 'stock.json');
  assert.ok(fs.existsSync(filePath), '初始化后应生成 stock.json');
  const onDisk = JSON.parse(await fsp.readFile(filePath, 'utf8'));
  assert.deepEqual(onDisk, stock);
  assert.deepEqual(listTmpFiles(dataDir), [], '不应残留临时文件');

  for (const entity of ['Receipt', 'Batch', 'Ledger']) {
    const data = await store.readEntity(entity, { dataDir });
    assert.deepEqual(data.items, []);
    assert.ok(fs.existsSync(path.join(dataDir, store.ENTITY_FILES[entity])));
  }
});

test('已存在文件不会被默认值覆盖', async (t) => {
  const dataDir = await makeTempDir(t);
  const filePath = path.join(dataDir, 'stock.json');
  const custom = { items: [{ bean: 'W', actual: 1234, reserved: 34, available: 1200 }] };
  await fsp.writeFile(filePath, JSON.stringify(custom), 'utf8');

  const stock = await store.readEntity('Stock', { dataDir });
  assert.deepEqual(stock, custom);
  assert.deepEqual(JSON.parse(await fsp.readFile(filePath, 'utf8')), custom);
});

test('写入使用临时文件原子替换，且不残留临时文件', async (t) => {
  const dataDir = await makeTempDir(t);
  const filePath = path.join(dataDir, 'receipts.json');
  await store.readEntity('Receipt', { dataDir });

  const payload = { items: [{ receiptNo: 'R-1', bean: 'W', grams: 500 }] };
  const written = await store.writeEntity('Receipt', payload, { dataDir });
  assert.deepEqual(written, payload);
  assert.deepEqual(JSON.parse(await fsp.readFile(filePath, 'utf8')), payload);
  assert.deepEqual(listTmpFiles(dataDir), []);

  // 原子替换：旧内容被完整替换，读取结果与写入一致。
  const reread = await store.readEntity('Receipt', { dataDir });
  assert.deepEqual(reread, payload);
});

test('写入失败时保留原文件内容', async (t) => {
  const dataDir = await makeTempDir(t);
  const filePath = path.join(dataDir, 'batches.json');
  const original = { items: [{ code: 'B-1', status: '待烘焙' }] };
  await fsp.writeFile(filePath, JSON.stringify(original), 'utf8');

  await assert.rejects(
    () => store.writeEntity('Batch', { items: 'not-an-array' }, { dataDir }),
    (err) => err instanceof store.StoreError,
  );
  assert.deepEqual(JSON.parse(await fsp.readFile(filePath, 'utf8')), original);
  assert.deepEqual(listTmpFiles(dataDir), []);
});

test('损坏文件报错并保护原文件', async (t) => {
  const dataDir = await makeTempDir(t);
  const filePath = path.join(dataDir, 'ledger.json');
  const broken = '{ "items": [ {"type": "出库" ';
  await fsp.writeFile(filePath, broken, 'utf8');

  await assert.rejects(
    () => store.readEntity('Ledger', { dataDir }),
    (err) => {
      assert.equal(err.name, 'StoreCorruptionError');
      assert.equal(err.code, 'STORE_CORRUPTED');
      assert.equal(err.status, 500);
      return true;
    },
  );

  // 原文件未被覆盖或删除。
  assert.equal(await fsp.readFile(filePath, 'utf8'), broken);
  assert.deepEqual(listTmpFiles(dataDir), []);

  // 结构不符同样视为损坏。
  const wrongShape = path.join(dataDir, 'batches.json');
  await fsp.writeFile(wrongShape, JSON.stringify({ items: {} }), 'utf8');
  await assert.rejects(
    () => store.readEntity('Batch', { dataDir }),
    (err) => err.code === 'STORE_CORRUPTED',
  );
  assert.equal(await fsp.readFile(wrongShape, 'utf8'), JSON.stringify({ items: {} }));
});

test('未知实体与非对象 payload 抛出 StoreError', async (t) => {
  const dataDir = await makeTempDir(t);
  await assert.rejects(() => store.readEntity('Nope', { dataDir }), (err) => err instanceof store.StoreError);
  await assert.rejects(
    () => store.writeEntity('Stock', null, { dataDir }),
    (err) => err instanceof store.StoreError,
  );
});

test('串行写队列按提交顺序执行且单次失败不阻塞后续任务', async () => {
  const queue = store.createWriteQueue();
  const order = [];
  const slow = queue(async () => {
    await new Promise((resolve) => setTimeout(resolve, 20));
    order.push('first');
  });
  const failing = queue(async () => {
    order.push('second');
    throw new Error('boom');
  });
  const third = queue(async () => {
    order.push('third');
  });

  await slow;
  await assert.rejects(() => failing, /boom/);
  await third;
  assert.deepEqual(order, ['first', 'second', 'third']);
});

test('并发 updateEntity 不丢失更新（读-改-写串行）', async (t) => {
  const dataDir = await makeTempDir(t);
  await store.readEntity('Receipt', { dataDir });

  await Promise.all(
    Array.from({ length: 10 }, (_, i) =>
      store.updateEntity(
        'Receipt',
        (current) => ({ items: [...current.items, { receiptNo: `R-${i}`, bean: 'W', grams: 100 }] }),
        { dataDir },
      ),
    ),
  );

  const final = await store.readEntity('Receipt', { dataDir });
  assert.equal(final.items.length, 10);
  assert.deepEqual(
    final.items.map((item) => item.receiptNo).sort(),
    Array.from({ length: 10 }, (_, i) => `R-${i}`).sort(),
  );
});

test('临时数据目录隔离：HEXAGRAPH_DATA_DIR 生效且不触碰项目 data/', async (t) => {
  const dataDir = await makeTempDir(t);
  const previous = process.env.HEXAGRAPH_DATA_DIR;
  process.env.HEXAGRAPH_DATA_DIR = dataDir;
  t.after(() => {
    if (previous === undefined) delete process.env.HEXAGRAPH_DATA_DIR;
    else process.env.HEXAGRAPH_DATA_DIR = previous;
  });

  assert.equal(store.resolveDataDir(), path.resolve(dataDir));
  await store.readEntity('Stock');
  assert.ok(fs.existsSync(path.join(dataDir, 'stock.json')));

  const projectDataDir = path.resolve(__dirname, '..', 'data');
  assert.notEqual(path.resolve(dataDir), projectDataDir);
  assert.equal(fs.existsSync(path.join(projectDataDir, 'stock.json')), false);
});

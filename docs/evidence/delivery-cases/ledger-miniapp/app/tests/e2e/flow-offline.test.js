'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');

function offline(t) {
  const calls = [], errors = [], storage = new Map();
  function replace(target, key, value) {
    const previous = Object.getOwnPropertyDescriptor(target, key);
    Object.defineProperty(target, key, { configurable: true, writable: true, value });
    t.after(() => {
      if (previous) Object.defineProperty(target, key, previous);
      else delete target[key];
    });
  }
  function deny(name) {
    return function () {
      calls.push(name);
      throw new Error('断网状态下不应调用网络入口 ' + name);
    };
  }
  const wx = {
    getStorageSync: key => storage.has(key) ? structuredClone(storage.get(key)) : '',
    setStorageSync: (key, value) => storage.set(key, structuredClone(value)),
    removeStorageSync: key => storage.delete(key),
    showToast(msg) { if (msg.icon !== 'success') errors.push(msg.title); },
    showModal(msg) { errors.push(msg.content); },
    showLoading(msg) { errors.push(msg.title); },
    hideLoading() {}
  };
  for (const name of ['request', 'uploadFile', 'downloadFile', 'connectSocket']) wx[name] = deny('wx.' + name);
  replace(globalThis, 'wx', wx);
  for (const name of ['fetch', 'XMLHttpRequest', 'WebSocket', 'EventSource']) replace(globalThis, name, deny(name));
  if (globalThis.navigator) replace(globalThis.navigator, 'sendBeacon', deny('sendBeacon'));
  for (const proto of ['node:http', 'node:https']) {
    for (const name of ['get', 'request']) replace(require(proto), name, deny(proto + '.' + name));
  }
  replace(console, 'error', (...args) => errors.push(args.join(' ')));
  return { calls, errors };
}

test('断网桩和错误提示记录器会捕获调用', t => {
  const { calls, errors } = offline(t);
  assert.throws(() => globalThis.wx.request({}), /断网/);
  assert.throws(() => new globalThis.WebSocket('ws://localhost'), /断网/);
  globalThis.wx.showToast({ icon: 'error', title: '保存失败' });
  assert.deepEqual(calls, ['wx.request', 'WebSocket']);
  assert.deepEqual(errors, ['保存失败']);
});

test('断网下真实记账、查看、修改、删除、导出和粘贴恢复，零网络请求和错误提示', async t => {
  const { calls, errors } = offline(t);
  const panel = require('../../src/panel/index.js');
  const store = require('../../src/record-store.js');
  const list = require('../../src/list/query.js');
  const { overviewFromStorage } = require('../../src/summary/from_storage.js');
  const { updateFields } = require('../../src/detail/editor.js');
  const { removeRecord } = require('../../src/detail/remover.js');
  const { exportText } = require('../../src/records/export-text.js');
  const { importText } = require('../../src/records/import-text.js');
  const month = '2024-06';
  const read = () => list.queryRecords({ month });
  for (const amount of ['35', '12', '9']) {
    const page = panel.createPanelPage();
    page._now = new Date(2024, 5, 5, 12);
    page.onLoad();
    for (const key of amount) page.onKeyTap({ currentTarget: { dataset: { key } } });
    page.onCategoryTap({ currentTarget: { dataset: { id: 'expense_food' } } });
    const view = await page.onSaveTap();
    assert.equal(view.feedback, '已保存');
  }
  const rows = await read();
  assert.equal(rows.length, 3);
  assert.equal((await overviewFromStorage(store, month)).expense_total_cents, 5600);
  const entry = rows.find(row => row.amount_cents === 3500);
  assert.ok(entry);
  assert.equal((await updateFields(entry.id, { amount_cents: 3550, note: '午餐' })).success, true);
  assert.equal((await read()).find(row => row.id === entry.id).amount_cents, 3550);
  const deleted = rows.find(row => row.amount_cents === 900);
  assert.equal((await removeRecord(deleted.id)).success, true);
  const before = await read();
  assert.equal(before.length, 2);
  assert.ok(!before.some(row => row.id === deleted.id));
  assert.equal((await overviewFromStorage(store, month)).expense_total_cents, 4750);
  const text = await exportText(store);
  assert.equal(text.split('\n').length, 2);
  assert.ok(text.includes('35.50') && text.includes('午餐'));
  await store.restoreRecords([]);
  assert.deepEqual(await read(), []);
  assert.deepEqual(await importText(store, text), { ok: true, restoredCount: 2 });
  const values = rows => rows.map(r => JSON.stringify([r.date, r.type, r.amount_cents, r.category_id, r.note])).sort();
  const after = await read();
  assert.deepEqual(values(after), values(before));
  assert.equal(new Set(after.map(r => r.id)).size, 2);
  assert.deepEqual(await importText(store, 'invalid'), { ok: false, error: 'invalid_format' });
  assert.deepEqual(await read(), after);
  assert.deepEqual(calls, []);
  assert.deepEqual(errors, []);
});

'use strict';

(function () {
  const $ = (id) => document.getElementById(id);

  const els = {
    notice: $('notice'),
    water: $('water'),
    natural: $('natural'),
    finished: $('finished'),
    cost: $('cost'),
    code: $('code'),
    grams: $('grams'),
    reserve: $('reserve'),
    stock: $('stock'),
    receipt: $('receipt'),
    amount: $('amount'),
    bean: $('bean'),
    receive: $('receive'),
    production: $('production'),
    productionView: $('production-view'),
    inventoryView: $('inventory-view'),
    batchList: $('batch-list'),
    batchEmpty: $('batch-empty'),
    orderForm: $('order-form'),
    receiptForm: $('receipt-form'),
    mobileReserve: $('mobile-reserve'),
    mobileStock: $('mobile-stock'),
  };

  const state = {
    items: [],
    batches: [],
    finishedTotal: 0,
    busy: false,
  };

  function money(value) {
    const n = Number(value);
    return '¥' + (Number.isFinite(n) ? n : 0).toFixed(2);
  }

  function setNotice(message, kind) {
    if (!els.notice) return;
    els.notice.textContent = message || '';
    els.notice.className = 'notice' + (message ? ' notice-' + (kind || 'info') : '');
  }

  function clearNotice() {
    setNotice('', 'info');
  }

  function setBusy(flag) {
    state.busy = flag;
    [els.reserve, els.receive, els.mobileReserve].forEach((btn) => {
      if (btn) btn.disabled = flag;
    });
  }

  async function api(method, url, body) {
    const options = { method, headers: {} };
    if (body !== undefined) {
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(body);
    }
    const res = await fetch(url, options);
    let data = null;
    try {
      data = await res.json();
    } catch (err) {
      data = null;
    }
    if (!res.ok) {
      const message = (data && (data.error || data.message)) || '请求失败（' + res.status + '）';
      const error = new Error(message);
      error.status = res.status;
      throw error;
    }
    return data;
  }

  function beanOf(bean) {
    return state.items.find((item) => item.bean === bean) || { actual: 0, reserved: 0, available: 0 };
  }

  function renderStock() {
    const w = beanOf('W');
    const n = beanOf('N');
    if (els.water) els.water.textContent = String(Math.round(w.available || 0));
    if (els.natural) els.natural.textContent = String(Math.round(n.available || 0));
    if (els.finished) els.finished.textContent = String(Math.round(state.finishedTotal || 0));
    const wa = $('water-actual');
    const wr = $('water-reserved');
    const na = $('natural-actual');
    const nr = $('natural-reserved');
    if (wa) wa.textContent = Math.round(w.actual || 0) + ' g';
    if (wr) wr.textContent = Math.round(w.reserved || 0) + ' g';
    if (na) na.textContent = Math.round(n.actual || 0) + ' g';
    if (nr) nr.textContent = Math.round(n.reserved || 0) + ' g';
  }

  function makeButton(label, className, onClick) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn ' + className;
    btn.textContent = label;
    btn.addEventListener('click', onClick);
    return btn;
  }

  function renderBatches() {
    if (!els.batchList) return;
    els.batchList.textContent = '';
    const batches = state.batches || [];
    if (els.batchEmpty) els.batchEmpty.hidden = batches.length > 0;

    batches.forEach((batch) => {
      const card = document.createElement('article');
      card.className = 'batch';
      card.dataset.code = batch.code;

      const head = document.createElement('div');
      head.className = 'batch-head';
      const codeEl = document.createElement('span');
      codeEl.className = 'batch-code';
      codeEl.textContent = batch.code;
      const statusEl = document.createElement('span');
      statusEl.className = 'status status-' + statusClass(batch.status);
      statusEl.textContent = batch.status;
      head.appendChild(codeEl);
      head.appendChild(statusEl);
      card.appendChild(head);

      const meta = document.createElement('dl');
      meta.className = 'batch-meta';
      meta.appendChild(metaRow('投料', Math.round(batch.grams || 0) + ' g'));
      if (batch.yieldGrams) meta.appendChild(metaRow('成品', Math.round(batch.yieldGrams) + ' g'));
      card.appendChild(meta);

      if (batch.status === '已完成') {
        const stats = document.createElement('div');
        stats.className = 'batch-stats';
        const loss = document.createElement('span');
        loss.className = 'loss';
        loss.textContent = Number(batch.lossRate || 0).toFixed(1) + '%';
        const unit = document.createElement('span');
        unit.className = 'unit-cost';
        unit.textContent = money(batch.unitCost) + '/kg';
        stats.appendChild(loss);
        stats.appendChild(unit);
        card.appendChild(stats);
      }

      const actions = document.createElement('div');
      actions.className = 'batch-actions';

      if (batch.status === '待烘焙') {
        actions.appendChild(
          makeButton('取消', 'btn-ghost cancel', () => runAction('/api/batches/' + encodeURIComponent(batch.code) + '/cancel'))
        );
        actions.appendChild(
          makeButton('开炉', 'btn-primary start', () => runAction('/api/batches/' + encodeURIComponent(batch.code) + '/start'))
        );
      } else if (batch.status === '烘焙中') {
        const input = document.createElement('input');
        input.type = 'number';
        input.className = 'yield';
        input.min = '1';
        input.step = '1';
        input.placeholder = '成品克重';
        input.setAttribute('aria-label', '成品克重');
        actions.appendChild(input);
        actions.appendChild(
          makeButton('完工', 'btn-primary finish', () => {
            const value = Number(input.value);
            if (!Number.isInteger(value) || value <= 0) {
              setNotice('成品重量无效', 'error');
              return;
            }
            runAction('/api/batches/' + encodeURIComponent(batch.code) + '/finish', { yieldGrams: value });
          })
        );
      }

      if (actions.childNodes.length) card.appendChild(actions);
      els.batchList.appendChild(card);
    });
  }

  function metaRow(label, value) {
    const wrap = document.createElement('div');
    const dt = document.createElement('dt');
    dt.textContent = label;
    const dd = document.createElement('dd');
    dd.textContent = value;
    wrap.appendChild(dt);
    wrap.appendChild(dd);
    return wrap;
  }

  function statusClass(status) {
    if (status === '待烘焙') return 'pending';
    if (status === '烘焙中') return 'roasting';
    if (status === '已完成') return 'done';
    return 'cancelled';
  }

  async function refresh() {
    try {
      const data = await api('GET', '/api/state');
      state.items = (data.stock && data.stock.items) || [];
      state.batches = data.batches || [];
      state.finishedTotal = data.finishedTotal || 0;
      renderStock();
      renderBatches();
    } catch (err) {
      setNotice(err.message, 'error');
    }
  }

  async function runAction(url, body) {
    if (state.busy) return;
    setBusy(true);
    try {
      await api('POST', url, body);
      clearNotice();
      await refresh();
    } catch (err) {
      setNotice(err.message, 'error');
    } finally {
      setBusy(false);
    }
  }

  let quoteTimer = null;
  let quoteSeq = 0;

  async function updateQuote() {
    const grams = Number(els.grams && els.grams.value);
    if (!Number.isInteger(grams) || grams <= 0) {
      if (els.cost) els.cost.textContent = money(0);
      return;
    }
    const seq = ++quoteSeq;
    try {
      const data = await api('POST', '/api/quote', { grams, recipe: 'morning-mist' });
      if (seq !== quoteSeq) return;
      if (els.cost) els.cost.textContent = money(data.cost);
    } catch (err) {
      if (seq !== quoteSeq) return;
      if (els.cost) els.cost.textContent = money(0);
    }
  }

  function scheduleQuote() {
    if (quoteTimer) clearTimeout(quoteTimer);
    quoteTimer = setTimeout(updateQuote, 120);
  }

  async function reserve() {
    if (state.busy) return;
    const code = (els.code && els.code.value || '').trim();
    const grams = Number(els.grams && els.grams.value);
    if (!code) {
      setNotice('请填写批号', 'error');
      return;
    }
    if (!Number.isInteger(grams) || grams <= 0) {
      setNotice('投料克重无效', 'error');
      return;
    }
    setBusy(true);
    try {
      await api('POST', '/api/batches', { code, grams, recipe: 'morning-mist' });
      if (els.code) els.code.value = '';
      setNotice('已开单 ' + code, 'success');
      await refresh();
    } catch (err) {
      setNotice(err.message, 'error');
    } finally {
      setBusy(false);
    }
  }

  async function receive() {
    if (state.busy) return;
    const receiptNo = (els.receipt && els.receipt.value || '').trim();
    const grams = Number(els.amount && els.amount.value);
    const bean = (els.bean && els.bean.value) || 'W';
    if (!receiptNo) {
      setNotice('请填写来货单号', 'error');
      return;
    }
    if (!Number.isInteger(grams) || grams <= 0) {
      setNotice('克重必须是正整数', 'error');
      return;
    }
    setBusy(true);
    try {
      await api('POST', '/api/receipts', { receiptNo, grams, bean });
      if (els.receipt) els.receipt.value = '';
      setNotice('已入库 ' + receiptNo, 'success');
      await refresh();
    } catch (err) {
      setNotice(err.message, 'error');
    } finally {
      setBusy(false);
    }
  }

  function showProduction() {
    if (els.productionView) els.productionView.hidden = false;
    if (els.inventoryView) els.inventoryView.hidden = true;
    clearNotice();
    refresh();
  }

  function showInventory() {
    if (els.productionView) els.productionView.hidden = true;
    if (els.inventoryView) els.inventoryView.hidden = false;
    clearNotice();
    refresh();
  }

  function bind() {
    if (els.orderForm) {
      els.orderForm.addEventListener('submit', (event) => {
        event.preventDefault();
        reserve();
      });
    }
    if (els.receiptForm) {
      els.receiptForm.addEventListener('submit', (event) => {
        event.preventDefault();
        receive();
      });
    }
    if (els.reserve) els.reserve.addEventListener('click', (event) => { event.preventDefault(); reserve(); });
    if (els.receive) els.receive.addEventListener('click', (event) => { event.preventDefault(); receive(); });
    if (els.grams) els.grams.addEventListener('input', scheduleQuote);
    if (els.stock) els.stock.addEventListener('click', showInventory);
    if (els.mobileStock) els.mobileStock.addEventListener('click', showInventory);
    if (els.production) els.production.addEventListener('click', showProduction);
    if (els.mobileReserve) {
      els.mobileReserve.addEventListener('click', () => {
        showProduction();
        if (els.code) els.code.focus();
      });
    }
  }

  bind();
  refresh();
  updateQuote();
})();

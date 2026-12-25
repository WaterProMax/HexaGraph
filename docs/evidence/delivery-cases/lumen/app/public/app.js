/* LUMEN 光幕剧场 · 前端交互（原生 ES6 IIFE，无外部依赖） */
(function () {
  'use strict';

  var STORAGE_KEY = 'lumen-hold';
  var MAX_SEATS = 4;
  var POLL_MS = 5000;

  var state = {
    shows: [],
    currentShowId: null,
    seats: [],
    selected: [],
    hold: null,
    busy: false,
    pollTimer: null,
    countdownTimer: null,
    pendingRefundId: null
  };

  var el = {};

  /* ---------------- 工具 ---------------- */
  function $(id) {
    return document.getElementById(id);
  }

  function money(n) {
    return '¥' + (Number(n) || 0);
  }

  function setNotice(msg) {
    if (el.notice) el.notice.textContent = msg || '';
  }

  function request(url, options) {
    var opts = options || {};
    var init = { method: opts.method || 'GET', headers: {} };
    if (opts.body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.body);
    }
    return fetch(url, init).then(function (res) {
      return res.json().catch(function () {
        return {};
      }).then(function (data) {
        if (!res.ok) {
          var err = new Error((data && data.error) || '请求失败，请稍后重试');
          err.status = res.status;
          err.data = data;
          throw err;
        }
        return data;
      });
    }, function () {
      throw new Error('网络异常，请检查连接后重试');
    });
  }

  /* ---------------- 存储 ---------------- */
  function saveHold(hold) {
    try {
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify(hold));
    } catch (e) {
      /* 忽略存储异常 */
    }
  }

  function readHold() {
    try {
      var raw = sessionStorage.getItem(STORAGE_KEY);
      if (!raw) return null;
      var parsed = JSON.parse(raw);
      if (!parsed || !parsed.holdId || !parsed.showId) return null;
      return parsed;
    } catch (e) {
      return null;
    }
  }

  function clearHold() {
    state.hold = null;
    try {
      sessionStorage.removeItem(STORAGE_KEY);
    } catch (e) {
      /* 忽略 */
    }
    stopCountdown();
    if (el.buy) {
      el.buy.style.display = 'none';
      el.buy.disabled = true;
    }
  }

  /* ---------------- 忙碌态 ---------------- */
  function setBusy(busy) {
    state.busy = !!busy;
    var controls = [el.hold, el.buy, el.find, el.confirmRefund];
    controls.forEach(function (node) {
      if (!node) return;
      if (busy) {
        node.disabled = true;
      } else {
        node.disabled = false;
      }
    });
    if (!busy && el.buy) {
      el.buy.disabled = !state.hold;
    }
    var refunds = document.querySelectorAll('.refund');
    Array.prototype.forEach.call(refunds, function (node) {
      node.disabled = !!busy;
    });
    var seats = document.querySelectorAll('.seat');
    Array.prototype.forEach.call(seats, function (node) {
      var st = node.getAttribute('data-state');
      if (st === 'free' || st === 'selected') {
        node.disabled = !!busy;
      }
    });
  }

  /* ---------------- 场次 ---------------- */
  function renderShows() {
    if (!el.showList) return;
    el.showList.innerHTML = '';
    state.shows.forEach(function (show) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'show-btn';
      btn.setAttribute('data-show-id', show.id);
      btn.textContent = show.title + ' · ' + show.dayLabel + ' ' + show.time;
      btn.addEventListener('click', function () {
        onSelectShow(show.id);
      });
      el.showList.appendChild(btn);
    });
    highlightShows();
  }

  function highlightShows() {
    var all = document.querySelectorAll('.show-btn');
    Array.prototype.forEach.call(all, function (node) {
      var id = node.getAttribute('data-show-id');
      if (id === state.currentShowId) {
        node.classList.add('active');
      } else {
        node.classList.remove('active');
      }
    });
  }

  function findShow(id) {
    for (var i = 0; i < state.shows.length; i += 1) {
      if (state.shows[i].id === id) return state.shows[i];
    }
    return null;
  }

  function updateFilmInfo(show) {
    if (!show) return;
    if (el.filmTitle) el.filmTitle.textContent = show.title;
    if (el.filmMeta) el.filmMeta.textContent = show.dayLabel + ' · ' + show.time;
  }

  function onSelectShow(showId) {
    if (state.busy) return;
    if (state.hold) {
      setNotice('已锁座，请先完成购票或等待锁座过期');
      return;
    }
    if (showId === state.currentShowId) return;
    state.currentShowId = showId;
    state.selected = [];
    updateFilmInfo(findShow(showId));
    highlightShows();
    setNotice('');
    loadSeats(showId);
  }

  /* ---------------- 座位 ---------------- */
  function loadSeats(showId) {
    return request('/api/shows/' + encodeURIComponent(showId) + '/seats').then(function (data) {
      state.seats = data.seats || [];
      renderSeats(data);
      updateTotal();
      return data;
    }).catch(function (err) {
      setNotice(err.message);
    });
  }

  function renderSeats(data) {
    if (!el.seatMap) return;
    el.seatMap.innerHTML = '';
    var seats = (data && data.seats) || [];
    var perRow = (data && data.seatsPerRow) || 8;
    var aisleAfter = (data && data.aisleAfter) || 4;
    var count = 0;
    seats.forEach(function (seat) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'seat';
      btn.id = 'seat-' + seat.label;
      btn.setAttribute('data-label', seat.label);
      btn.setAttribute('data-state', seat.status);
      btn.textContent = seat.label;
      if (seat.status === 'sold' || seat.status === 'held') {
        btn.setAttribute('aria-disabled', 'true');
      }
      btn.addEventListener('click', function () {
        onSeatClick(seat.label);
      });
      el.seatMap.appendChild(btn);
      count += 1;
      if (count % perRow === aisleAfter) {
        var gap = document.createElement('span');
        gap.className = 'seat aisle-gap';
        gap.setAttribute('aria-hidden', 'true');
        el.seatMap.appendChild(gap);
      }
    });
  }

  function seatNode(label) {
    return $('seat-' + label);
  }

  function seatInfo(label) {
    for (var i = 0; i < state.seats.length; i += 1) {
      if (state.seats[i].label === label) return state.seats[i];
    }
    return null;
  }

  function onSeatClick(label) {
    if (state.busy) return;
    var info = seatInfo(label);
    var node = seatNode(label);
    if (!info || !node) return;
    if (info.status === 'sold') {
      setNotice('该座位已售出');
      return;
    }
    if (info.status === 'held') {
      setNotice('该座位已被锁定');
      return;
    }
    if (state.hold) {
      setNotice('已锁座，请先完成购票或等待锁座过期');
      return;
    }
    var idx = state.selected.indexOf(label);
    if (idx >= 0) {
      state.selected.splice(idx, 1);
      node.setAttribute('data-state', 'free');
    } else {
      if (state.selected.length >= MAX_SEATS) {
        setNotice('一次最多选择 ' + MAX_SEATS + ' 个座位');
        return;
      }
      state.selected.push(label);
      node.setAttribute('data-state', 'selected');
    }
    setNotice('');
    updateTotal();
  }

  function updateTotal() {
    var total = 0;
    state.selected.forEach(function (label) {
      var info = seatInfo(label);
      if (info) total += Number(info.price) || 0;
    });
    if (el.total) el.total.textContent = money(total);
    return total;
  }

  /* ---------------- 锁座 ---------------- */
  function onHold() {
    if (state.busy) return;
    var name = el.name ? String(el.name.value || '').trim() : '';
    if (!name) {
      setNotice('请输入昵称');
      if (el.name) el.name.focus();
      return;
    }
    if (!state.selected.length) {
      setNotice('请先选择座位');
      return;
    }
    setBusy(true);
    setNotice('正在锁定座位…');
    request('/api/holds', {
      method: 'POST',
      body: { showId: state.currentShowId, name: name, seats: state.selected.slice() }
    }).then(function (data) {
      state.hold = {
        holdId: data.holdId,
        showId: data.showId || state.currentShowId,
        name: data.name || name,
        seats: (data.seats || state.selected).slice(),
        expiresAt: data.expiresAt
      };
      saveHold(state.hold);
      if (el.buy) {
        el.buy.style.display = '';
        el.buy.disabled = false;
      }
      setNotice('已锁定座位，请在倒计时内完成购票');
      startCountdown();
      return loadSeats(state.currentShowId);
    }).catch(function (err) {
      setNotice(err.message);
      if (err.status === 409) {
        state.selected = [];
        loadSeats(state.currentShowId);
      }
    }).then(function () {
      setBusy(false);
    });
  }

  /* ---------------- 倒计时 ---------------- */
  function stopCountdown() {
    if (state.countdownTimer) {
      clearInterval(state.countdownTimer);
      state.countdownTimer = null;
    }
  }

  function startCountdown() {
    stopCountdown();
    if (!state.hold) return;
    var expires = new Date(state.hold.expiresAt).getTime();
    state.countdownTimer = setInterval(function () {
      var left = expires - Date.now();
      if (left <= 0) {
        stopCountdown();
        onHoldExpired();
        return;
      }
      var sec = Math.ceil(left / 1000);
      var mm = Math.floor(sec / 60);
      var ss = sec % 60;
      setNotice('已锁定座位，剩余 ' + mm + ':' + (ss < 10 ? '0' + ss : ss));
    }, 1000);
  }

  function onHoldExpired() {
    var showId = state.currentShowId;
    clearHold();
    state.selected = [];
    updateTotal();
    setNotice('锁座已过期，请重新选座');
    if (showId) loadSeats(showId);
  }

  /* ---------------- 购票 ---------------- */
  function onBuy() {
    if (state.busy) return;
    if (!state.hold) {
      setNotice('请先锁定座位');
      return;
    }
    var holdId = state.hold.holdId;
    setBusy(true);
    setNotice('正在出票…');
    request('/api/orders', { method: 'POST', body: { holdId: holdId } }).then(function (ticket) {
      renderTicket(ticket);
      clearHold();
      state.selected = [];
      updateTotal();
      setNotice('出票成功，可在票夹中查看');
      return loadSeats(state.currentShowId);
    }).catch(function (err) {
      setNotice(err.message);
      loadSeats(state.currentShowId);
    }).then(function () {
      setBusy(false);
    });
  }

  function renderTicket(ticket) {
    if (!el.ticket) return;
    var labels = ticket.seatLabels || ticket.seats || [];
    if (el.ticketTitle) el.ticketTitle.textContent = ticket.title || '';
    if (el.ticketTime) el.ticketTime.textContent = ticket.time || '';
    if (el.ticketSeats) el.ticketSeats.textContent = labels.join(' · ');
    if (el.ticketTotal) el.ticketTotal.textContent = '合计 ' + money(ticket.amount);
    if (el.ticketNo) el.ticketNo.textContent = '票号 ' + (ticket.id || ticket.orderId || '');
    el.ticket.style.display = '';
  }

  /* ---------------- 票夹 ---------------- */
  function openWallet() {
    if (el.walletSection) el.walletSection.style.display = '';
    if (el.layout) el.layout.style.display = 'none';
    if (el.lookup) el.lookup.focus();
  }

  function closeWallet() {
    if (el.walletSection) el.walletSection.style.display = 'none';
    if (el.layout) el.layout.style.display = '';
  }

  function renderOrders(data) {
    if (!el.ordersList) return;
    el.ordersList.innerHTML = '';
    var orders = (data && data.orders) || [];
    if (!orders.length) {
      var empty = document.createElement('p');
      empty.className = 'empty-state';
      empty.textContent = '暂无订单，输入昵称查询，或返回选座购票。';
      el.ordersList.appendChild(empty);
      return;
    }
    orders.forEach(function (order) {
      var card = document.createElement('article');
      card.className = 'order';
      card.setAttribute('data-order-id', order.id);

      var title = document.createElement('h3');
      title.className = 'order-title';
      title.textContent = order.title || '';
      card.appendChild(title);

      var status = document.createElement('span');
      status.className = 'status';
      status.textContent = order.statusLabel || (order.status === 'refunded' ? '已退票' : '已出票');
      if (order.status === 'refunded') status.classList.add('refunded');
      card.appendChild(status);

      var line1 = document.createElement('p');
      line1.className = 'order-line';
      line1.textContent = (order.time || '') + ' · 座位 ' + ((order.seats || []).join(' · '));
      card.appendChild(line1);

      var line2 = document.createElement('p');
      line2.className = 'order-line';
      line2.textContent = '金额 ' + money(order.amount) + ' · ' + (order.createdAt || '');
      card.appendChild(line2);

      if (order.status !== 'refunded') {
        var refund = document.createElement('button');
        refund.type = 'button';
        refund.className = 'refund';
        refund.setAttribute('data-order-id', order.id);
        refund.textContent = '申请退票';
        refund.addEventListener('click', function () {
          onRefundRequest(order.id);
        });
        card.appendChild(refund);
      }

      el.ordersList.appendChild(card);
    });
  }

  function onFind() {
    if (state.busy) return;
    var name = el.lookup ? String(el.lookup.value || '').trim() : '';
    if (!name) {
      setNotice('请输入昵称');
      if (el.lookup) el.lookup.focus();
      return;
    }
    setBusy(true);
    request('/api/orders?name=' + encodeURIComponent(name)).then(function (data) {
      renderOrders(data);
      setNotice('');
    }).catch(function (err) {
      setNotice(err.message);
    }).then(function () {
      setBusy(false);
    });
  }

  function onRefundRequest(orderId) {
    if (state.busy) return;
    state.pendingRefundId = orderId;
    if (el.confirmRefund) {
      el.confirmRefund.style.display = '';
      el.confirmRefund.disabled = false;
    }
    setNotice('确认退票订单 ' + orderId + '？点击“确认退票”完成操作');
  }

  function onConfirmRefund() {
    if (state.busy) return;
    var orderId = state.pendingRefundId;
    if (!orderId) {
      setNotice('请先选择要退票的订单');
      return;
    }
    var name = el.lookup ? String(el.lookup.value || '').trim() : '';
    if (!name) {
      setNotice('请输入昵称');
      return;
    }
    setBusy(true);
    request('/api/orders/' + encodeURIComponent(orderId) + '/refund', {
      method: 'POST',
      body: { name: name }
    }).then(function () {
      setNotice('退票成功，座位已释放');
      state.pendingRefundId = null;
      if (el.confirmRefund) el.confirmRefund.style.display = 'none';
      return request('/api/orders?name=' + encodeURIComponent(name)).then(function (data) {
        renderOrders(data);
      });
    }).then(function () {
      return loadSeats(state.currentShowId);
    }).catch(function (err) {
      setNotice(err.message);
    }).then(function () {
      setBusy(false);
    });
  }

  /* ---------------- 轮询 ---------------- */
  function startPolling() {
    stopPolling();
    state.pollTimer = setInterval(function () {
      if (document.hidden) return;
      if (state.busy || state.hold) return;
      if (!state.currentShowId) return;
      request('/api/shows/' + encodeURIComponent(state.currentShowId) + '/seats').then(function (data) {
        state.seats = data.seats || [];
        var keep = state.selected.filter(function (label) {
          var info = seatInfo(label);
          return info && info.status === 'free';
        });
        state.selected = keep;
        renderSeats(data);
        keep.forEach(function (label) {
          var node = seatNode(label);
          if (node) node.setAttribute('data-state', 'selected');
        });
        updateTotal();
      }).catch(function () {
        /* 轮询失败静默 */
      });
    }, POLL_MS);
  }

  function stopPolling() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  /* ---------------- 初始化 ---------------- */
  function bindEvents() {
    if (el.hold) el.hold.addEventListener('click', onHold);
    if (el.buy) el.buy.addEventListener('click', onBuy);
    if (el.wallet) el.wallet.addEventListener('click', openWallet);
    if (el.back) el.back.addEventListener('click', closeWallet);
    if (el.find) el.find.addEventListener('click', onFind);
    if (el.confirmRefund) el.confirmRefund.addEventListener('click', onConfirmRefund);
    if (el.lookup) {
      el.lookup.addEventListener('keydown', function (event) {
        if (event.key === 'Enter') onFind();
      });
    }
    if (el.matinee) {
      el.matinee.setAttribute('data-show-id', 'm1-d1-t1');
      el.matinee.addEventListener('click', function () {
        onSelectShow('m1-d1-t1');
      });
    }
    if (el.evening) {
      el.evening.setAttribute('data-show-id', 'm1-d1-t2');
      el.evening.addEventListener('click', function () {
        onSelectShow('m1-d1-t2');
      });
    }
    document.addEventListener('visibilitychange', function () {
      if (document.hidden) {
        stopPolling();
      } else {
        startPolling();
      }
    });
  }

  function restoreHold(saved) {
    if (!saved) return false;
    var expires = new Date(saved.expiresAt).getTime();
    if (!expires || expires <= Date.now()) {
      clearHold();
      return false;
    }
    state.hold = saved;
    state.currentShowId = saved.showId;
    state.selected = (saved.seats || []).slice();
    if (el.name) el.name.value = saved.name || '';
    if (el.buy) {
      el.buy.style.display = '';
      el.buy.disabled = false;
    }
    updateFilmInfo(findShow(saved.showId));
    highlightShows();
    return true;
  }

  function applySelection() {
    state.selected.forEach(function (label) {
      var node = seatNode(label);
      if (node) node.setAttribute('data-state', 'selected');
    });
    updateTotal();
  }

  function init() {
    el = {
      showList: $('show-list'),
      matinee: $('matinee'),
      evening: $('evening'),
      seatMap: $('seat-map'),
      notice: $('notice'),
      total: $('total'),
      name: $('name'),
      hold: $('hold'),
      buy: $('buy'),
      ticket: $('ticket'),
      ticketTitle: $('ticket-title'),
      ticketTime: $('ticket-time'),
      ticketSeats: $('ticket-seats'),
      ticketTotal: $('ticket-total'),
      ticketNo: $('ticket-no'),
      wallet: $('wallet'),
      walletSection: $('wallet-section'),
      back: $('back'),
      lookup: $('lookup'),
      find: $('find'),
      ordersList: $('orders-list'),
      confirmRefund: $('confirm-refund'),
      filmTitle: $('film-title'),
      filmMeta: $('film-meta'),
      filmNote: $('film-note'),
      layout: document.querySelector('.layout')
    };

    bindEvents();
    if (el.buy) {
      el.buy.style.display = 'none';
      el.buy.disabled = true;
    }

    var saved = readHold();
    var restored = restoreHold(saved);

    request('/api/shows').then(function (shows) {
      state.shows = Array.isArray(shows) ? shows : [];
      renderShows();
      var target = state.currentShowId;
      if (!target) {
        var def = null;
        for (var i = 0; i < state.shows.length; i += 1) {
          if (state.shows[i].isDefault) {
            def = state.shows[i];
            break;
          }
        }
        target = def ? def.id : (state.shows[0] && state.shows[0].id) || 'm1-d1-t1';
        state.currentShowId = target;
      }
      updateFilmInfo(findShow(target));
      highlightShows();
      return loadSeats(target).then(function () {
        if (restored) {
          applySelection();
          startCountdown();
        }
      });
    }).catch(function (err) {
      setNotice(err.message);
    }).then(function () {
      startPolling();
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }

  window.__lumenTest = {
    state: state,
    init: init,
    stopPolling: stopPolling,
    stopCountdown: stopCountdown,
    setBusy: setBusy,
    onHold: onHold,
    onBuy: onBuy,
    onFind: onFind,
    onConfirmRefund: onConfirmRefund,
    onSeatClick: onSeatClick,
    onSelectShow: onSelectShow
  };
})();

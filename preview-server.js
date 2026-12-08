'use strict';

/**
 * Local HTTP preview that reuses the generated page controllers.
 * Listen address comes from HOST/PORT injected by HexaGraph.
 */

const http = require('http');
const { URL } = require('url');

const boardPage = require('./src/pages/board.js');
const myReportsPage = require('./src/pages/my-reports.js');

const HOST = process.env.HOST || '127.0.0.1';
const PORT = Number(process.env.PORT || 4173);
const DEFAULT_USER = 'demo-student';

const board = boardPage.createBoardPage();
const mine = myReportsPage.createMyReportsPage({ board });

function escapeHtml(value) {
  return String(value == null ? '' : value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function parseCookies(header) {
  const out = {};
  String(header || '').split(';').forEach((part) => {
    const index = part.indexOf('=');
    if (index > 0) out[part.slice(0, index).trim()] = decodeURIComponent(part.slice(index + 1).trim());
  });
  return out;
}

function parseBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    req.on('data', (chunk) => chunks.push(chunk));
    req.on('end', () => {
      const raw = Buffer.concat(chunks).toString('utf8');
      resolve(Object.fromEntries(new URLSearchParams(raw)));
    });
    req.on('error', reject);
  });
}

function currentUser(req, url) {
  const fromQuery = url.searchParams.get('user');
  if (fromQuery && fromQuery.trim()) return fromQuery.trim();
  return parseCookies(req.headers.cookie).openid || DEFAULT_USER;
}

function setUserCookie(res, openid) {
  res.setHeader('Set-Cookie', `openid=${encodeURIComponent(openid)}; Path=/; HttpOnly; SameSite=Lax`);
}

function layout(title, user, body) {
  return `<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>${escapeHtml(title)}</title>
  <style>
    :root { color-scheme: light; }
    body { font-family: ui-sans-serif, system-ui, sans-serif; margin: 0; background: #f4f7fb; color: #122033; }
    header, main { max-width: 880px; margin: 0 auto; }
    header { padding: 20px 16px 8px; }
    nav { display: flex; gap: 12px; margin: 8px 0 16px; }
    a { color: #1b5fbf; }
    .chip { display: inline-block; padding: 4px 10px; border-radius: 999px; background: #e7eef8; font-size: 13px; }
    .card { background: #fff; border-radius: 16px; padding: 16px; margin: 0 16px 16px; box-shadow: 0 1px 2px rgba(16,24,40,.06); }
    .floors { display: grid; gap: 10px; }
    .floor { display: flex; justify-content: space-between; gap: 12px; align-items: center; padding: 12px; border: 1px solid #e5edf6; border-radius: 12px; }
    .muted { color: #5b6b80; font-size: 13px; }
    .warn { color: #9a4d00; }
    form, .row { display: flex; flex-wrap: wrap; gap: 8px; align-items: end; }
    label { display: flex; flex-direction: column; gap: 4px; font-size: 13px; }
    input, select, button { font: inherit; padding: 8px 10px; border-radius: 10px; border: 1px solid #c9d6e5; }
    button, .primary { background: #1b5fbf; color: #fff; border: 0; cursor: pointer; }
    .flash { margin: 0 16px 12px; padding: 10px 12px; border-radius: 10px; background: #fff4e5; }
    .ok { background: #e8f7ee; }
  </style>
</head>
<body>
  <header>
    <p class="chip">本地预览 · 不接门禁</p>
    <h1>期末周自习室空位看板</h1>
    <p class="muted">当前身份 ${escapeHtml(user)}（换账号可测防刷冷却）</p>
    <nav>
      <a href="/">看板 / 上报</a>
      <a href="/mine">我的上报</a>
    </nav>
  </header>
  ${body}
</body>
</html>`;
}

function buildingForm(state) {
  const options = state.buildings.map((item) => (
    `<option value="${escapeHtml(item.building_id)}"${item.building_id === state.building_id ? ' selected' : ''}>${escapeHtml(item.name)}</option>`
  )).join('');
  return `<form method="post" action="/building">
    <label>楼栋<select name="building_id">${options}</select></label>
    <button type="submit">切换</button>
  </form>`;
}

function renderBoard(user, flash) {
  mine.setOpenid(user);
  const state = board.getState();
  const levels = board.getLevelOptions();
  const floorOptions = state.floors.map((item) => (
    `<option value="${escapeHtml(item.floor_id)}">${escapeHtml(item.name)}</option>`
  )).join('');
  const levelOptions = levels.map((item) => (
    `<option value="${escapeHtml(item.level)}">${escapeHtml(item.label)}</option>`
  )).join('');
  const groups = (state.groups || []).map((group) => {
    const floors = (group.floors || []).map((floor) => `
      <div class="floor">
        <div>
          <strong>${escapeHtml(floor.floor_name)}</strong>
          <div>${escapeHtml(floor.status_label)}</div>
          ${floor.time_text ? `<div class="muted">${escapeHtml(floor.time_text)}</div>` : ''}
          ${floor.stale_text ? `<div class="warn">${escapeHtml(floor.stale_text)}</div>` : ''}
        </div>
      </div>`).join('');
    return `<section class="card"><h2>${escapeHtml(group.building_name)}</h2><div class="floors">${floors || '<p class="muted">该楼栋暂无楼层</p>'}</div></section>`;
  }).join('');
  const users = ['demo-student', 'demo-other'].map((name) => (
    `<a class="chip" href="/?user=${encodeURIComponent(name)}">${escapeHtml(name)}</a>`
  )).join(' ');
  return layout('自习室看板', user, `
    ${flash || ''}
    <section class="card">
      ${buildingForm(state)}
      <p class="muted">时效 ${escapeHtml(state.stale_threshold_minutes)} 分钟 · 冷却 ${escapeHtml(state.cooldown_minutes)} 分钟</p>
      <p>${users}</p>
    </section>
    ${groups}
    <section class="card">
      <h2>到场上报</h2>
      <form method="post" action="/report">
        <label>楼层<select name="floor_id">${floorOptions}</select></label>
        <label>空位档位<select name="level">${levelOptions}</select></label>
        <label>备注（可选）<input name="note" maxlength="80" placeholder="例如靠窗较空"></label>
        <button type="submit">提交上报</button>
      </form>
    </section>`);
}

function renderMine(user, flash) {
  mine.setOpenid(user);
  mine.refresh();
  const state = mine.getState();
  const levels = mine.getLevelOptions().map((item) => (
    `<option value="${escapeHtml(item.level)}">${escapeHtml(item.label)}</option>`
  )).join('');
  const rows = (state.reports || []).map((item) => `
    <div class="floor">
      <div>
        <strong>${escapeHtml(item.building_name)} ${escapeHtml(item.floor_name)}</strong>
        <div>${escapeHtml(item.level_label)}</div>
        <div class="muted">${escapeHtml(item.text)}</div>
      </div>
      ${item.can_correct ? `<form method="post" action="/correct">
        <input type="hidden" name="report_id" value="${escapeHtml(item.report_id)}">
        <label>改成<select name="level">${levels}</select></label>
        <label>备注<input name="note" value="${escapeHtml(item.note)}"></label>
        <button type="submit">修正一次</button>
      </form>` : `<span class="chip">已修正</span>`}
    </div>`).join('');
  return layout('我的上报', user, `
    ${flash || ''}
    <section class="card">
      <h2>当天记录</h2>
      <div class="floors">${rows || '<p class="muted">今天还没有上报</p>'}</div>
    </section>`);
}

function flash(kind, text) {
  if (!text) return '';
  return `<p class="flash${kind === 'ok' ? ' ok' : ''}">${escapeHtml(text)}</p>`;
}

function errorText(code) {
  return ({
    cooldown_active: '同一楼层冷却中，请稍后再报或换账号试试。',
    invalid_input: '上报参数不完整。',
    invalid_floor: '楼层不在清单内。',
    building_not_found: '楼栋不在清单内。',
    already_corrected: '这条上报已经修正过了。',
    not_owner: '只能修正自己的上报。',
    not_logged_in: '请先选择身份。',
  }[code] || code);
}

function send(res, html, user) {
  setUserCookie(res, user);
  res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
  res.end(html);
}

function redirect(res, location) {
  res.writeHead(303, { Location: location });
  res.end();
}

const server = http.createServer(async (req, res) => {
  try {
    const url = new URL(req.url, `http://${HOST}:${PORT}`);
    const user = currentUser(req, url);
    mine.setOpenid(user);

    if (req.method === 'GET' && url.pathname === '/') {
      return send(res, renderBoard(user), user);
    }
    if (req.method === 'GET' && url.pathname === '/mine') {
      return send(res, renderMine(user), user);
    }
    if (req.method === 'POST' && url.pathname === '/building') {
      const body = await parseBody(req);
      board.switchBuilding(body.building_id);
      return redirect(res, '/');
    }
    if (req.method === 'POST' && url.pathname === '/report') {
      const body = await parseBody(req);
      const result = board.submitReport({
        openid: user,
        floor_id: body.floor_id,
        level: body.level,
        note: body.note,
      });
      const html = renderBoard(user, flash(result.ok ? 'ok' : 'err', result.ok ? '上报成功，看板已更新。' : errorText(result.error)));
      return send(res, html, user);
    }
    if (req.method === 'POST' && url.pathname === '/correct') {
      const body = await parseBody(req);
      const result = mine.correctReport({
        openid: user,
        report_id: body.report_id,
        level: body.level,
        note: body.note,
      });
      const html = renderMine(user, flash(result.ok ? 'ok' : 'err', result.ok ? '已修正，看板会一起更新。' : errorText(result.error)));
      return send(res, html, user);
    }
    res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
    res.end('not found');
  } catch (err) {
    res.writeHead(500, { 'Content-Type': 'text/plain; charset=utf-8' });
    res.end(String(err && err.message ? err.message : err));
  }
});

server.listen(PORT, HOST, () => {
  process.stdout.write(`preview listening on http://${HOST}:${PORT}\n`);
});

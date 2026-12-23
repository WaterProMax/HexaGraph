"""Real filesystem + real browser product verification (no mocked assertions)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import asyncio

import httpx
from httpx import ASGITransport, AsyncClient

from app.agents.runtime import RoleRegistry
from app.bots.registry import BotRegistry
from app.execution.baseline import hash_artifact
from app.llm.gateway import Gateway
from app.main import create_app
from app.projects.membership import MembershipCreate, MembershipService
from app.schemas.bot import BotCreate
from app.schemas.design_input import DesignSource
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.workflow.product_verification import verify_product
from app.workflow.browser_verification import BrowserEvidenceError, read_round
from tests.e2e.test_design_input import finish_design_import
from tests.e2e.test_project_automation import RecordingProvider

SERVER = r'''
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const file = path.join(__dirname, 'data', 'todos.json');
function load() { try { return JSON.parse(fs.readFileSync(file, 'utf8')); } catch (_) { return []; } }
function save(items) { fs.mkdirSync(path.dirname(file), { recursive: true }); fs.writeFileSync(file, JSON.stringify(items)); }
let seq = Date.now();
const html = `<!doctype html><html><body>
<input id="title"><button id="add">添加</button>
<nav><button onclick="filter('all')">全部</button><button onclick="filter('open')">未完成</button><button onclick="filter('done')">已完成</button></nav>
<ul id="items"></ul>
<script>
let items = [], view = 'all';
async function refresh() { items = await (await fetch('/api/todos')).json(); render(); }
function render() {
 const list = document.querySelector('#items'); list.innerHTML = '';
 const shown = items.filter(x => view === 'all' || (view === 'done') === !!x.done);
 for (const item of shown) {
   const li = document.createElement('li'); li.className = 'item'; li.dataset.id = item.id;
   const span = document.createElement('span'); span.className = 'title'; span.textContent = item.title;
   const edit = document.createElement('button'); edit.className = 'edit'; edit.textContent = '编辑';
   edit.onclick = () => {
     const inp = document.createElement('input'); inp.className = 'edit-input'; inp.value = item.title;
     const save = document.createElement('button'); save.className = 'save-edit'; save.textContent = '保存';
     save.onclick = async () => { const v = inp.value.trim(); if (v) await fetch('/api/todos/' + item.id, {method:'PUT', headers:{'Content-Type':'application/json'}, body:JSON.stringify({title:v})}); await refresh(); };
     span.replaceWith(inp); edit.replaceWith(save);
   };
   const toggle = document.createElement('button'); toggle.className = 'toggle'; toggle.textContent = '切换';
   toggle.onclick = async () => { await fetch('/api/todos/' + item.id, {method:'PUT', headers:{'Content-Type':'application/json'}, body:JSON.stringify({done:!item.done})}); await refresh(); };
   const del = document.createElement('button'); del.className = 'delete'; del.textContent = '删除';
   del.onclick = async () => { await fetch('/api/todos/' + item.id, {method:'DELETE'}); await refresh(); };
   const state = document.createElement('span'); state.className = 'state'; state.textContent = item.done ? 'done' : 'open';
   li.append(span, state, edit, toggle, del); list.append(li);
 }
}
function filter(v) { view = v; render(); }
document.querySelector('#add').onclick = async () => {
 const input = document.querySelector('#title'); const title = input.value.trim(); if (!title) return;
 const r = await fetch('/api/todos', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({title})});
 if (r.ok) { input.value = ''; await refresh(); }
};
refresh();
</script></body></html>`;
const server = http.createServer((req, res) => {
 const url = new URL(req.url, 'http://127.0.0.1');
 const id = url.pathname.startsWith('/api/todos/') ? url.pathname.split('/').pop() : '';
 if (req.method === 'GET' && url.pathname === '/') { res.setHeader('content-type','text/html; charset=utf-8'); return res.end(html); }
 if (!url.pathname.startsWith('/api/todos')) { res.statusCode = 404; return res.end('not found'); }
 let body = ''; req.on('data', c => body += c); req.on('end', () => {
  let items = load();
  if (req.method === 'GET') { res.setHeader('content-type','application/json'); return res.end(JSON.stringify(items)); }
  const data = body ? JSON.parse(body) : {};
  if (req.method === 'POST') { const title = String(data.title || '').trim(); if (!title) { res.statusCode = 400; return res.end('blank'); } items.push({ id: 'id' + (++seq), title, done: false }); save(items); res.setHeader('content-type','application/json'); return res.end(JSON.stringify(items[items.length-1])); }
  if (req.method === 'PUT') { const item = items.find(x => x.id === id); if (!item) { res.statusCode = 404; return res.end('missing'); } if (data.title !== undefined) { const t = String(data.title).trim(); if (!t) { res.statusCode = 400; return res.end('blank'); } item.title = t; } if (data.done !== undefined) item.done = !!data.done; save(items); res.setHeader('content-type','application/json'); return res.end(JSON.stringify(item)); }
  if (req.method === 'DELETE') { items = items.filter(x => x.id !== id); save(items); return res.end(JSON.stringify({ ok: true })); }
  res.statusCode = 405; res.end('no');
 });
});
server.listen(Number(process.env.PORT), process.env.HOST, () => console.log('todo-ready'));
'''


def todo_app(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "package.json").write_text(json.dumps({"name": "todo-verify", "version": "1.0.0", "scripts": {"dev": "node server.js"}}))
    (root / "server.js").write_text(SERVER)


def spec_digest() -> str:
    return hashlib.sha256("todo-browser-spec-v1".encode()).hexdigest()


def todo_suite() -> dict:
    return {
        "spec_hash": spec_digest(),
        "before_restart": [
            {"id": "blank", "actions": [{"op": "click", "selector": "#add"}], "expected": {"op": "count", "selector": ".item", "value": 0}},
            {"id": "add-first", "actions": [
                {"op": "fill", "selector": "#title", "value": "甲"},
                {"op": "click", "selector": "#add"},
            ], "expected": {"op": "count", "selector": ".item", "value": 1}},
            {"id": "add-second", "actions": [
                {"op": "fill", "selector": "#title", "value": "乙"},
                {"op": "click", "selector": "#add"},
            ], "expected": {"op": "count", "selector": ".item", "value": 2}},
            {"id": "edit", "actions": [
                {"op": "click", "selector": ".item:first-child .edit"},
                {"op": "fill", "selector": ".edit-input", "value": "甲改"},
                {"op": "click", "selector": ".save-edit"},
            ], "expected": {"op": "text", "selector": ".item:first-child .title", "value": "甲改"}},
            {"id": "reload-edit", "actions": [{"op": "reload"}], "expected": {"op": "count", "selector": ".item", "value": 2}},
            {"id": "old-title-absent", "actions": [], "expected": {"op": "absent", "selector": ".title:text-is('甲')"}},
            {"id": "other-unchanged", "actions": [], "expected": {"op": "text", "selector": ".item:last-child .title", "value": "乙"}},
            {"id": "toggle", "actions": [{"op": "click", "selector": ".item:first-child .toggle"}], "expected": {"op": "text", "selector": ".item:first-child .state", "value": "done"}},
            {"id": "filter-all", "actions": [{"op": "click", "selector": "nav button:nth-child(1)"}], "expected": {"op": "count", "selector": ".item", "value": 2}},
            {"id": "filter-open", "actions": [{"op": "click", "selector": "nav button:nth-child(2)"}], "expected": {"op": "count", "selector": ".item", "value": 1}},
            {"id": "filter-open-content", "actions": [], "expected": {"op": "text", "selector": ".item:first-child .title", "value": "乙"}},
            {"id": "filter-done", "actions": [{"op": "click", "selector": "nav button:nth-child(3)"}], "expected": {"op": "count", "selector": ".item", "value": 1}},
            {"id": "filter-done-content", "actions": [], "expected": {"op": "text", "selector": ".item:first-child .title", "value": "甲改"}},
            {"id": "reload-state", "actions": [{"op": "reload"}], "expected": {"op": "count", "selector": ".item", "value": 2}},
            {"id": "delete-yi", "actions": [{"op": "click", "selector": ".item:has(.title:text-is('乙')) .delete"}], "expected": {"op": "count", "selector": ".item", "value": 1}},
            {"id": "yi-absent", "actions": [], "expected": {"op": "absent", "selector": ".title:text-is('乙')"}},
        ],
        "after_restart": [
            {"id": "persisted", "actions": [{"op": "reload"}], "expected": {"op": "count", "selector": ".item", "value": 1}},
            {"id": "persisted-title", "actions": [], "expected": {"op": "text", "selector": ".item:first-child .title", "value": "甲改"}},
            {"id": "persisted-done", "actions": [], "expected": {"op": "text", "selector": ".item:first-child .state", "value": "done"}},
            {"id": "deleted-absent", "actions": [], "expected": {"op": "absent", "selector": ".title:text-is('乙')"}},
        ],
    }


@pytest.mark.asyncio
async def test_real_browser_persistent_todo_survives_restart_and_archives(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("NODE_PATH", str(Path(__file__).resolve().parents[3] / "frontend" / "node_modules"))
    workspace = tmp_path / "dev-workspace"
    candidate = tmp_path / "candidate"
    todo_app(candidate)
    workspace.mkdir()
    suite = tmp_path / "todo.browser.json"
    suite.write_text(json.dumps(todo_suite(), ensure_ascii=False), "utf-8")
    report = await verify_product(
        candidate=candidate, workspace=workspace, suite_path=suite,
        output_root=tmp_path / "verification", run_id="run-todo", spec_hash=spec_digest(),
        plan_version=1, receipt_path=tmp_path / "receipt.json",
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    assert report["status"] == "passed", report
    assert report["checks"] == {
        "build": "passed", "start": "passed", "probe": "passed", "business": "passed",
        "persistence": "passed", "evidence": "passed", "cleanup": "passed",
    }
    manifest = read_round(Path(report["round_dir"]))
    assert manifest["evidence"]["conclusion"] == "passed"
    rounds_before = list((tmp_path / "verification" / "rounds").iterdir())
    reused = await verify_product(
        candidate=candidate, workspace=workspace, suite_path=suite,
        output_root=tmp_path / "verification", run_id="run-todo", spec_hash=spec_digest(),
        plan_version=1, receipt_path=tmp_path / "receipt.json",
    )
    assert reused["status"] == "passed" and reused["round_dir"] == report["round_dir"]
    assert list((tmp_path / "verification" / "rounds").iterdir()) == rounds_before
    # Tampered archive must be rejected on read.
    target = Path(report["round_dir"]) / "screenshots" / "before_restart"
    shot = next(target.glob("*.png"))
    shot.write_bytes(b"tampered")
    with pytest.raises(BrowserEvidenceError):
        read_round(Path(report["round_dir"]))


@pytest.mark.asyncio
async def test_http_200_false_save_is_not_business_pass(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("NODE_PATH", str(Path(__file__).resolve().parents[3] / "frontend" / "node_modules"))
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "package.json").write_text(json.dumps({
        "name": "false-save", "version": "1.0.0", "scripts": {"dev": "node server.js"}
    }))
    # The POST endpoint answers 200 with a JSON object but never stores or
    # returns the record.  A frontend that ignored the refresh would pass a
    # naive check; the real page must fail the visible business assertion.
    broken = SERVER.replace(
        "items.push({ id: 'id' + (++seq), title, done: false }); save(items); res.setHeader('content-type','application/json'); return res.end(JSON.stringify(items[items.length-1]));",
        "res.setHeader('content-type','application/json'); return res.end(JSON.stringify({ok:true}));",
    )
    assert broken != SERVER
    (candidate / "server.js").write_text(broken)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    suite = tmp_path / "todo.browser.json"
    suite.write_text(json.dumps(todo_suite(), ensure_ascii=False), "utf-8")
    report = await verify_product(
        candidate=candidate, workspace=workspace, suite_path=suite,
        output_root=tmp_path / "verification", run_id="run-false-save",
        spec_hash=spec_digest(), plan_version=1,
    )
    assert report["checks"]["business"] == "failed"
    assert report["checks"]["persistence"] in {"unrun", "failed"}
    assert report["status"] != "passed"


BOOKMARK_SERVER = r'''
const http = require('node:http'); const fs = require('node:fs'); const path = require('node:path');
const file = path.join(__dirname, 'data', 'bookmarks.json');
const load = () => { try { return JSON.parse(fs.readFileSync(file,'utf8')); } catch (_) { return []; } };
const save = v => { fs.mkdirSync(path.dirname(file), {recursive:true}); fs.writeFileSync(file, JSON.stringify(v)); };
let seq = 1;
const html = `<!doctype html><html><body>
<input id="title"><input id="url"><button id="add">添加</button><input id="search">
<ul id="list"></ul><script>
let items = [];
async function refresh(){ items = await (await fetch('/api/bookmarks')).json(); render(); }
function render(){ const q=document.querySelector('#search').value.trim().toLowerCase(); const ul=document.querySelector('#list'); ul.innerHTML='';
 for(const b of items.filter(x=>!q||x.title.toLowerCase().includes(q))){ const li=document.createElement('li'); li.className='bookmark';
  const t=document.createElement('span'); t.className='title'; t.textContent=b.title;
  const a=document.createElement('a'); a.href=b.url; a.textContent=b.url;
  const d=document.createElement('button'); d.className='delete'; d.textContent='删除';
  d.onclick=async()=>{await fetch('/api/bookmarks/'+b.id,{method:'DELETE'});await refresh();};
  li.append(t,a,d); ul.append(li); } }
document.querySelector('#search').oninput=render;
document.querySelector('#add').onclick=async()=>{ const title=document.querySelector('#title').value.trim(); const url=document.querySelector('#url').value.trim();
 if(!title||!/^https?:\\/\\//.test(url)) return; const r=await fetch('/api/bookmarks',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({title,url})});
 if(r.ok){document.querySelector('#title').value=''; document.querySelector('#url').value=''; await refresh();} };
refresh();</script></body></html>`;
http.createServer((req,res)=>{ const u=new URL(req.url,'http://127.0.0.1'); const id=u.pathname.split('/').pop();
 if(req.method==='GET'&&u.pathname==='/'){res.setHeader('content-type','text/html; charset=utf-8');return res.end(html);}
 if(!u.pathname.startsWith('/api/bookmarks')){res.statusCode=404;return res.end();}
 let body=''; req.on('data',c=>body+=c); req.on('end',()=>{ let items=load(); res.setHeader('content-type','application/json');
  if(req.method==='GET')return res.end(JSON.stringify(items));
  const d=body?JSON.parse(body):{}; const title=String(d.title||'').trim(); const url=String(d.url||'').trim();
  if(req.method==='POST'){ if(!title||!/^https?:\/\//.test(url)){res.statusCode=400;return res.end('{}');} const item={id:'b'+(++seq),title,url}; items.push(item); save(items); return res.end(JSON.stringify(item)); }
  if(req.method==='DELETE'){ items=items.filter(x=>x.id!==id); save(items); return res.end('{}'); }
  res.statusCode=405; res.end('{}'); }); }).listen(Number(process.env.PORT),process.env.HOST);
'''


@pytest.mark.asyncio
async def test_second_bookmark_spec_real_browser_restart_persistence(tmp_path) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "package.json").write_text(json.dumps({
        "name": "bookmarks", "version": "1.0.0", "scripts": {"dev": "node server.js"}
    }))
    (candidate / "server.js").write_text(BOOKMARK_SERVER)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    suite_doc = Path(__file__).resolve().parents[3] / "docs" / "examples" / "design-to-delivery" / "bookmarks.browser.json"
    report = await verify_product(
        candidate=candidate, workspace=workspace, suite_path=suite_doc,
        output_root=tmp_path / "verification", run_id="run-bookmarks",
        spec_hash=__import__("hashlib").sha256((Path(__file__).resolve().parents[3] / "docs" / "examples" / "design-to-delivery" / "bookmarks-spec.md").read_bytes()).hexdigest(),
        plan_version=1,
    )
    assert report["status"] == "passed", json.dumps(report, ensure_ascii=False, default=str)
    assert report["checks"]["business"] == "passed" and report["checks"]["persistence"] == "passed"


@pytest.mark.asyncio
async def test_design_import_approval_real_bot_browser_delivery_chain(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("NODE_PATH", str(Path(__file__).resolve().parents[3] / "frontend" / "node_modules"))
    spec = {
        "chapters": ["用户与场景", "功能", "非功能需求", "还没定的问题", "附录"],
        "users": [{"name": "单用户"}], "scenarios": [{"code": "S1", "title": "管理待办"}], "out_of_scope": [], "nonfunc": [],
        "open_questions": [], "review_followup": [],
        "features": [{
            "code": "F1", "kind": "功能", "title": "本机持久化待办",
            "story": "单用户添加编辑切换删除待办并重启保留", "scenario": "S1", "priority": "P0", "impact": "核心价值",
            "acceptance": ["空白不能保存", "刷新和重启后数据保留"], "manual": [False], "sources": ["§1"], "out_of_scope": False,
        }],
    }
    design = {
        "chapters": ["概述", "模块", "接口", "数据", "决策", "预案", "附录"],
        "data": [], "decisions": [], "contingencies": [], "appendix": "",
        "modules": [{"code": "M1", "name": "Todo", "responsibility": "持久化待办服务与页面", "sources": ["F1"], "provides": ["C1"], "depends_on": [], "data": []}],
        "interfaces": [{"code": "C1", "provider": "M1", "consumers": ["M1"], "inputs": [], "outputs": [], "errors": []}],
    }
    plan = {"tasks": [
        {"code": "T-01", "title": "实现待办服务", "kind": "impl", "module": "M1", "sources": ["F1"],
         "description": "实现持久化 Todo Web 服务", "inputs": [], "write_set": ["package.json", "server.js"],
         "outputs": ["package.json", "server.js"], "depends_on": [], "points": 3, "priority": "P0", "role": "coder",
         "acceptance": [{"cmd": ["node", "--check", "server.js"], "pass_criteria": "语法和无服务健康", "from_criterion": "F1"}]},
        {"code": "T-02", "title": "待办契约测试", "kind": "test", "module": "M1", "sources": ["F1"],
         "description": "验证页面控件和持久化路径存在", "inputs": ["server.js"], "write_set": ["tests/todo.test.js"],
         "outputs": ["tests/todo.test.js"], "depends_on": ["T-01"], "points": 1, "priority": "P0", "role": "tester",
         "acceptance": [{"cmd": ["node", "--test", "tests/todo.test.js"], "pass_criteria": "契约测试全部通过", "from_criterion": "F1"}]},
    ], "notes": "", "capacity": 40}
    test_file = ("const {test}=require('node:test'); const assert=require('node:assert/strict');"
                 "const fs=require('node:fs'); const s=fs.readFileSync('server.js','utf8');"
                 "test('todo endpoints and stable fields',()=>{assert.match(s,/\\/api\\/todos/);"
                 "assert.match(s,/todos\\.json/); assert.match(s,/id.*title.*done/s);});\n")
    provider = RecordingProvider([
        {"spec": spec, "missing": [], "notes": "ok"},
        {"design": design, "missing": [], "notes": "ok"},
        plan,
        {"tool_calls": [{"name": "write_file", "arguments": {"path": path, "content": content}}
                         for path, content in (("package.json", json.dumps({
                             "name": "todo-delivery", "version": "1.0.0", "scripts": {"dev": "node server.js"}
                         })), ("server.js", SERVER))]},
        {"done": True, "summary": "Todo service", "files": ["package.json", "server.js"]},
        {"verdict": "pass", "issues": []},
        {"tool_calls": [{"name": "write_file", "arguments": {"path": "tests/todo.test.js", "content": test_file}}]},
        {"done": True, "summary": "Todo contract test", "files": ["tests/todo.test.js"]},
        {"verdict": "pass", "issues": []},
        {"languages": ["JavaScript"], "summary": "Node HTTP", "blockers": [],
         "config": {"services": [{"name": "web", "runtime": "node", "script": "dev"}]}},
    ])
    data = tmp_path / "data"
    bench = Workbench(
        Gateway(load_models(), provider, data_dir=data), RoleRegistry(load_roles()), data,
        projects_root=tmp_path / "projects", project_auto_push=False,
    )
    project = bench.create_project("Delivery Todo")
    async with bench.db_session() as session:
        for role, template, slot in (("coder", "developer", "coder"), ("tester", "tester", "tester")):
            bot = await BotRegistry(session).create(BotCreate(
                display_name=f"Delivery {role}", role_template=template, provider_ref="dashscope",
                model=f"delivery-{role}", slot=slot, secret_ref="DASHSCOPE_API_KEY",
            ))
            await MembershipService(session).add(project["id"], MembershipCreate(
                bot_id=bot.bot_id, role_in_project=role, is_leader=role == "coder",
            ))
        await session.commit()
    app = create_app()
    app.state.workbench = bench
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            created = await finish_design_import(
                bench, await bench.create_design_run(project["id"], "持久化 Todo：添加编辑切换筛选删除，重启保留", DesignSource())
            )
            assert created["status"] == "awaiting_confirmation", json.dumps(created, ensure_ascii=False, default=str)
            run = bench.runs[created["run_id"]]
            assert run.gates[-1]["kind"] == "DESIGN基线确认"
            await bench.resolve_gate(run, run.gates[-1]["id"], "approve", {}, expected_revision=run.revision)
            assert run.gates[-1]["kind"] == "PLAN基线确认" and run.gates[-1]["status"] == "pending"
            gate = run.gates[-1]
            suite_path = tmp_path / "outside" / "todo.browser.json"
            suite_path.parent.mkdir()
            suite = todo_suite()
            suite["spec_hash"] = run.artifacts["design_input"]["sha256"]
            suite_path.write_text(json.dumps(suite, ensure_ascii=False), "utf-8")
            run.artifacts["browser_suite_path"] = str(suite_path)
            # Approval does not dispatch tasks; execution authorization is separate.
            approved = await client.post(f"/api/gates/{gate['id']}/resolve", json={
                "decision": "approve", "payload": {}, "expected_revision": run.revision,
            })
            assert approved.status_code == 200, approved.text
            assert set(run.tasks) == {"T-01", "T-02"}
            assert all(task["state"] in {"pending", "ready"} for task in run.tasks.values())
            assert not any(task["state"] in {"running", "done"} for task in run.tasks.values())
            assert not any(e["kind"] == "task.state_changed" and e["payload"].get("to") == "running" for e in run.events)
            body = {
                "gate_id": gate["id"], "plan_hash": hash_artifact(run.artifacts["plan"]),
                "expected_revision": run.revision, "confirm_local_execution": True,
            }
            started = await client.post(f"/api/runs/{run.id}/automation/start", json=body)
            assert started.status_code == 200, started.text
            await asyncio.wait_for(asyncio.shield(bench.automation.tasks[run.id]), timeout=120)
            state = bench.automation.state(run)
            assert state["status"] == "completed", (state, run.tasks, run.artifacts.get("product_verification"))
            assert run.status == "done"
            product = run.artifacts["product_verification"]
            assert product["status"] == "passed", product
            assert product["checks"]["business"] == "passed" and product["checks"]["persistence"] == "passed"
            assert read_round(Path(product["round_dir"]))["evidence"]["conclusion"] == "passed"
            acceptance_gate = next(g for g in reversed(run.gates) if g["kind"] == "验收确认")
            assert acceptance_gate["payload"]["binding"] == {
                "plan_version": product["plan_version"], "spec_hash": product["spec_hash"],
            }
            view = bench.product_verification_view(run)
            assert view["signoff"]["state"] == "signed" and view["signoff"]["automatic"] is True
            assert view["signoff"]["source"] == "automation" and view["signoff"]["linked"] is True
            assert view["freshness"] == "current"
            assert view["history"] and view["history"][0]["round"] == Path(product["round_dir"]).name
            assert all(task["state"] == "done" for task in run.tasks.values())
            assert state["services"] and state["services"][0]["url"].startswith("http://127.0.0.1:")
            async with httpx.AsyncClient(trust_env=False) as http:
                page = await http.get(state["services"][0]["url"])
            assert page.status_code == 200 and "添加" in page.text
    finally:
        await bench.close()

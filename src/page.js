'use strict';

/**
 * M1 页面服务与前端交互
 *
 * 契约 C1：GET / 返回包含稳定 DOM 选择器契约的完整 HTML 页面。
 *
 * 稳定选择器契约（前端与测试共同依赖，不得随意改名）：
 *   #title            新建标题输入框
 *   #add              新建按钮
 *   nav 内 3 个筛选按钮（data-filter = all / active / done）
 *   .item             单条记录容器（data-id 为记录 id）
 *   .title            记录标题文本
 *   .state            记录完成状态文本（已完成时为 done，未完成时为 active）
 *   .toggle           切换完成状态按钮
 *   .edit             进入编辑按钮
 *   .delete           删除按钮
 *   .edit-input       编辑态标题输入框
 *   .save-edit        保存编辑按钮
 *
 * 行为约束：
 *  - 页面加载默认显示「全部」筛选
 *  - 所有数据读取与写入都通过服务端 API（/api/todos），
 *    不使用 localStorage / sessionStorage / IndexedDB 作为数据源
 *  - 健康检查（/health）未通过时页面不呈现可操作状态；
 *    健康检查通过后若数据加载失败，同样回退为不可操作状态
 *  - 单次操作失败（如空白标题被服务端拒绝）只提示错误，
 *    不改变页面就绪状态，页面保持可继续操作
 */

/**
 * 页面内联脚本。
 * 以字符串形式内联，避免额外静态资源路由；脚本只通过 fetch 访问服务端 API。
 */
const PAGE_SCRIPT = `
(function () {
  'use strict';

  var API_BASE = '/api/todos';
  var FILTERS = ['all', 'active', 'done'];

  var state = {
    todos: [],
    filter: 'all',
    editingId: null,
    ready: false,
  };

  function byId(id) {
    return document.getElementById(id);
  }

  function setStatus(text, isError) {
    var el = byId('status');
    if (!el) {
      return;
    }
    el.textContent = text || '';
    el.setAttribute('data-state', isError ? 'error' : 'ok');
  }

  function setReady(ready) {
    state.ready = ready;
    var root = byId('app');
    if (root) {
      root.setAttribute('data-ready', ready ? 'true' : 'false');
    }
    var controls = document.querySelectorAll('[data-action]');
    for (var i = 0; i < controls.length; i += 1) {
      controls[i].disabled = !ready;
    }
  }

  function request(method, url, body) {
    var options = { method: method, headers: { Accept: 'application/json' } };
    if (body !== undefined) {
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(body);
    }
    return fetch(url, options).then(function (res) {
      return res.text().then(function (text) {
        var payload = null;
        if (text) {
          try {
            payload = JSON.parse(text);
          } catch (err) {
            payload = null;
          }
        }
        if (!res.ok) {
          var message = payload && payload.error ? payload.error : '请求失败（' + res.status + '）';
          var error = new Error(message);
          error.status = res.status;
          throw error;
        }
        return payload;
      });
    });
  }

  function loadTodos() {
    return request('GET', API_BASE).then(function (payload) {
      state.todos = payload && Array.isArray(payload.todos) ? payload.todos : [];
      render();
    });
  }

  function visibleTodos() {
    if (state.filter === 'active') {
      return state.todos.filter(function (todo) { return !todo.done; });
    }
    if (state.filter === 'done') {
      return state.todos.filter(function (todo) { return todo.done; });
    }
    return state.todos.slice();
  }

  function applyFilter(filter) {
    state.filter = FILTERS.indexOf(filter) === -1 ? 'all' : filter;
    var buttons = document.querySelectorAll('[data-filter]');
    for (var i = 0; i < buttons.length; i += 1) {
      var active = buttons[i].getAttribute('data-filter') === state.filter;
      buttons[i].setAttribute('aria-pressed', active ? 'true' : 'false');
      buttons[i].classList.toggle('active', active);
    }
    render();
  }

  function makeButton(className, label, action, handler) {
    var button = document.createElement('button');
    button.type = 'button';
    button.className = className;
    button.textContent = label;
    button.setAttribute('data-action', action);
    // 动态创建的控件同样遵守就绪状态：未就绪时保持禁用。
    button.disabled = !state.ready;
    button.addEventListener('click', handler);
    return button;
  }

  function buildItem(todo) {
    var item = document.createElement('li');
    item.className = 'item';
    item.setAttribute('data-id', todo.id);
    item.setAttribute('data-done', todo.done ? 'true' : 'false');

    if (state.editingId === todo.id) {
      var input = document.createElement('input');
      input.className = 'edit-input';
      input.type = 'text';
      input.value = todo.title;
      input.setAttribute('data-action', 'edit-input');
      input.disabled = !state.ready;
      input.addEventListener('keydown', function (event) {
        if (event.key === 'Enter') {
          saveEdit(todo.id, input.value);
        }
      });

      var save = makeButton('save-edit', '保存', 'save-edit', function () {
        saveEdit(todo.id, input.value);
      });

      item.appendChild(input);
      item.appendChild(save);
      return item;
    }

    var title = document.createElement('span');
    title.className = 'title';
    title.textContent = todo.title;

    var stateText = document.createElement('span');
    stateText.className = 'state';
    // 规格要求：已完成记录 .state 文本为 done，未完成记录为 active。
    stateText.textContent = todo.done ? 'done' : 'active';

    var toggle = makeButton('toggle', todo.done ? '标记未完成' : '标记完成', 'toggle', function () {
      toggleTodo(todo.id);
    });

    var edit = makeButton('edit', '编辑', 'edit', function () {
      state.editingId = todo.id;
      render();
    });

    var remove = makeButton('delete', '删除', 'delete', function () {
      removeTodo(todo.id);
    });

    item.appendChild(title);
    item.appendChild(stateText);
    item.appendChild(toggle);
    item.appendChild(edit);
    item.appendChild(remove);
    return item;
  }

  function render() {
    var list = byId('list');
    if (!list) {
      return;
    }
    list.textContent = '';
    var todos = visibleTodos();
    for (var i = 0; i < todos.length; i += 1) {
      list.appendChild(buildItem(todos[i]));
    }
    var empty = byId('empty');
    if (empty) {
      empty.hidden = todos.length !== 0;
    }
  }

  function fail(err) {
    // 单次操作失败（如空白标题被服务端拒绝）只提示错误，
    // 不改变就绪状态，页面保持可继续操作。
    setStatus(err && err.message ? err.message : '操作失败', true);
  }

  function addTodo() {
    var input = byId('title');
    if (!input) {
      return Promise.resolve();
    }
    var title = input.value;
    // 客户端先行拒绝空白标题，避免无意义的请求；页面保持可操作。
    if (typeof title !== 'string' || title.trim() === '') {
      setStatus('标题不能为空', true);
      return Promise.resolve();
    }
    return request('POST', API_BASE, { title: title }).then(function () {
      input.value = '';
      setStatus('已添加', false);
      return loadTodos();
    }).catch(fail);
  }

  function saveEdit(id, title) {
    if (typeof title !== 'string' || title.trim() === '') {
      setStatus('标题不能为空', true);
      return Promise.resolve();
    }
    return request('PATCH', API_BASE + '/' + encodeURIComponent(id), { title: title }).then(function () {
      state.editingId = null;
      setStatus('已保存', false);
      return loadTodos();
    }).catch(fail);
  }

  function toggleTodo(id) {
    return request('POST', API_BASE + '/' + encodeURIComponent(id) + '/toggle').then(function () {
      setStatus('已更新状态', false);
      return loadTodos();
    }).catch(fail);
  }

  function removeTodo(id) {
    return request('DELETE', API_BASE + '/' + encodeURIComponent(id)).then(function () {
      if (state.editingId === id) {
        state.editingId = null;
      }
      setStatus('已删除', false);
      return loadTodos();
    }).catch(fail);
  }

  function bind() {
    var addButton = byId('add');
    if (addButton) {
      addButton.addEventListener('click', function () {
        addTodo();
      });
    }
    var titleInput = byId('title');
    if (titleInput) {
      titleInput.addEventListener('keydown', function (event) {
        if (event.key === 'Enter') {
          addTodo();
        }
      });
    }
    var buttons = document.querySelectorAll('[data-filter]');
    for (var i = 0; i < buttons.length; i += 1) {
      (function (button) {
        button.addEventListener('click', function () {
          applyFilter(button.getAttribute('data-filter'));
        });
      })(buttons[i]);
    }
  }

  function boot() {
    bind();
    applyFilter('all');
    setReady(false);
    setStatus('正在检查服务状态…', false);

    request('GET', '/health').then(function (payload) {
      if (!payload || payload.status !== 'ok') {
        throw new Error('健康检查未通过');
      }
      setReady(true);
      setStatus('', false);
      return loadTodos();
    }).catch(function (err) {
      // 只有健康检查失败（或首次数据加载失败）才回退为不可操作状态。
      setReady(false);
      setStatus('服务不可用：' + (err && err.message ? err.message : '未知错误'), true);
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
`;

/**
 * 渲染页面 HTML。
 * @returns {string}
 */
function renderPage() {
  return [
    '<!DOCTYPE html>',
    '<html lang="zh-CN">',
    '<head>',
    '<meta charset="utf-8">',
    '<meta name="viewport" content="width=device-width, initial-scale=1">',
    '<title>待办清单</title>',
    '<style>',
    'body{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;margin:0;padding:24px;background:#f7f7f8;color:#1f2328}',
    'main{max-width:640px;margin:0 auto;background:#fff;border-radius:12px;padding:24px;box-shadow:0 1px 3px rgba(0,0,0,.08)}',
    'h1{font-size:20px;margin:0 0 16px}',
    '.new-todo{display:flex;gap:8px;margin-bottom:12px}',
    '#title{flex:1;padding:8px 10px;border:1px solid #d0d7de;border-radius:8px;font-size:14px}',
    'button{padding:6px 12px;border:1px solid #d0d7de;border-radius:8px;background:#f6f8fa;cursor:pointer;font-size:13px}',
    'button:disabled{cursor:not-allowed;opacity:.5}',
    'nav{display:flex;gap:8px;margin-bottom:12px}',
    'nav button.active{background:#0969da;border-color:#0969da;color:#fff}',
    '#list{list-style:none;margin:0;padding:0}',
    '.item{display:flex;align-items:center;gap:8px;padding:8px 0;border-bottom:1px solid #eaeef2}',
    '.item .title{flex:1;word-break:break-word}',
    '.item[data-done="true"] .title{text-decoration:line-through;color:#6e7781}',
    '.state{font-size:12px;color:#6e7781}',
    '.edit-input{flex:1;padding:6px 8px;border:1px solid #d0d7de;border-radius:8px;font-size:14px}',
    '#status{min-height:20px;font-size:13px;color:#6e7781}',
    '#status[data-state="error"]{color:#cf222e}',
    '#empty{font-size:13px;color:#6e7781}',
    '</style>',
    '</head>',
    '<body>',
    '<main id="app" data-ready="false">',
    '<h1>待办清单</h1>',
    '<div class="new-todo">',
    '<input id="title" type="text" placeholder="要做什么？" autocomplete="off" data-action="title" disabled>',
    '<button id="add" type="button" data-action="add" disabled>添加</button>',
    '</div>',
    '<nav>',
    '<button type="button" data-filter="all" aria-pressed="true" class="active" data-action="filter-all" disabled>全部</button>',
    '<button type="button" data-filter="active" aria-pressed="false" data-action="filter-active" disabled>未完成</button>',
    '<button type="button" data-filter="done" aria-pressed="false" data-action="filter-done" disabled>已完成</button>',
    '</nav>',
    '<ul id="list"></ul>',
    '<p id="empty" hidden>暂无记录</p>',
    '<p id="status" data-state="ok"></p>',
    '</main>',
    // 记录模板：声明 .item / .title / .state / .toggle / .edit / .delete 选择器契约，
    // 运行时由脚本克隆填充；模板本身不渲染。
    '<template id="item-template">',
    '<li class="item" data-id="" data-done="false">',
    '<span class="title"></span>',
    '<span class="state"></span>',
    '<button type="button" class="toggle" data-action="toggle">标记完成</button>',
    '<button type="button" class="edit" data-action="edit">编辑</button>',
    '<button type="button" class="delete" data-action="delete">删除</button>',
    '</li>',
    '</template>',
    // 编辑态模板：声明 .edit-input / .save-edit 选择器契约。
    '<template id="edit-template">',
    '<li class="item" data-id="" data-done="false">',
    '<input class="edit-input" type="text" data-action="edit-input">',
    '<button type="button" class="save-edit" data-action="save-edit">保存</button>',
    '</li>',
    '</template>',
    '<script>',
    PAGE_SCRIPT,
    '</script>',
    '</body>',
    '</html>',
  ].join('\n');
}

module.exports = {
  renderPage,
  PAGE_SCRIPT,
};

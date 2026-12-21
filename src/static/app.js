/*
 * 待办页面交互（M3）。
 *
 * 页面加载时先调用健康检查（C7），通过后才启用交互并从服务端（C6）恢复记录；
 * 健康检查不通过时保持所有控件禁用并提示启动失败。
 *
 * 所有业务操作都通过服务端接口完成，页面只渲染服务端返回的 todos 与 counts，
 * 保证刷新后计数与状态仍正确。
 *
 * 渲染约定（与真实浏览器行为一致）：
 * - 复选框的完成状态同时写入 DOM 属性（attribute）与属性（property）。
 *   真实浏览器中 ``input[type=checkbox]`` 首次插入文档后以 attribute 为准，
 *   只设置 ``checked`` property 会导致视觉状态与 ``data-done`` 不一致。
 * - 切换完成状态后按当前筛选重新拉取列表；若当前筛选会隐藏该记录
 *   （例如在“未完成”里勾选完成），则回退到“全部”，避免记录从列表消失。
 */
(function (global) {
  "use strict";

  var FILTERS = ["all", "undone", "done"];

  function createPage(doc, options) {
    options = options || {};
    var fetchImpl = options.fetch || (global && global.fetch);
    var baseUrl = options.baseUrl || "";

    var state = {
      filter: "all",
      todos: [],
      counts: { all: 0, undone: 0, done: 0 },
      healthy: false,
      editingId: null,
      error: ""
    };

    function $(selector) {
      return doc.querySelector(selector);
    }

    function el(tag, attrs, text) {
      var node = doc.createElement(tag);
      if (attrs) {
        Object.keys(attrs).forEach(function (key) {
          node.setAttribute(key, attrs[key]);
        });
      }
      if (text !== undefined && text !== null) {
        node.textContent = String(text);
      }
      return node;
    }

    /**
     * 同步设置复选框的完成状态：attribute 与 property 同时写入，
     * 保证真实浏览器渲染出的视觉状态与 data-done 一致。
     */
    function setChecked(checkbox, done) {
      var value = !!done;
      checkbox.checked = value;
      if (value) {
        checkbox.setAttribute("checked", "checked");
      } else if (typeof checkbox.removeAttribute === "function") {
        checkbox.removeAttribute("checked");
      } else {
        checkbox.setAttribute("checked", "false");
      }
    }

    function request(method, path, body) {
      var init = { method: method, headers: {} };
      if (body !== undefined) {
        init.headers["Content-Type"] = "application/json";
        init.body = JSON.stringify(body);
      }
      return Promise.resolve(fetchImpl(baseUrl + path, init)).then(function (res) {
        return Promise.resolve(res.json()).then(function (payload) {
          return { status: res.status, payload: payload || {} };
        });
      });
    }

    function setError(message) {
      state.error = message || "";
      var status = $("#status");
      if (status) {
        status.textContent = state.error;
      }
    }

    function setInteractive(enabled) {
      state.healthy = !!enabled;
      var controls = doc.querySelectorAll(
        "#new-title, #add-button, [data-filter]"
      );
      Array.prototype.forEach.call(controls, function (node) {
        node.disabled = !enabled;
      });
      if (!enabled) {
        Array.prototype.forEach.call(
          doc.querySelectorAll("[data-testid^='toggle-'], [data-testid^='delete-'], [data-testid^='edit-']"),
          function (node) {
            node.disabled = true;
          }
        );
      }
    }

    function renderCounts() {
      var counts = state.counts || {};
      var map = {
        "count-all": counts.all || 0,
        "count-undone": counts.undone || 0,
        "count-done": counts.done || 0
      };
      Object.keys(map).forEach(function (testId) {
        var node = doc.querySelector("[data-testid='" + testId + "']");
        if (node) {
          node.textContent = String(map[testId]);
        }
      });
    }

    function renderFilters() {
      Array.prototype.forEach.call(doc.querySelectorAll("[data-filter]"), function (node) {
        var active = node.getAttribute("data-filter") === state.filter;
        node.setAttribute("aria-pressed", active ? "true" : "false");
      });
    }

    function renderList() {
      var list = $("#todo-list");
      if (!list) {
        return;
      }
      list.textContent = "";
      state.todos.forEach(function (todo) {
        var done = !!todo.done;
        var item = el("li", {
          "data-testid": "todo-item",
          "data-id": todo.id,
          "data-done": done ? "true" : "false",
          "class": done ? "done" : ""
        });

        var checkbox = el("input", {
          type: "checkbox",
          "data-testid": "toggle-" + todo.id,
          "aria-label": "切换完成状态"
        });
        setChecked(checkbox, done);
        checkbox.disabled = !state.healthy;
        checkbox.addEventListener("change", function () {
          toggleTodo(todo.id, checkbox.checked);
        });
        item.appendChild(checkbox);

        if (state.editingId === todo.id) {
          var input = el("input", {
            type: "text",
            "data-testid": "edit-input-" + todo.id,
            "class": "title"
          });
          input.value = todo.title;
          item.appendChild(input);

          var save = el("button", {
            type: "button",
            "data-testid": "save-" + todo.id
          }, "保存");
          save.disabled = !state.healthy;
          save.addEventListener("click", function () {
            saveTitle(todo.id, input.value);
          });
          item.appendChild(save);

          var cancel = el("button", {
            type: "button",
            "data-testid": "cancel-" + todo.id
          }, "取消");
          cancel.disabled = !state.healthy;
          cancel.addEventListener("click", function () {
            state.editingId = null;
            renderList();
          });
          item.appendChild(cancel);
        } else {
          item.appendChild(el("span", { "class": "title", "data-testid": "title-" + todo.id }, todo.title));

          var edit = el("button", {
            type: "button",
            "data-testid": "edit-" + todo.id
          }, "编辑");
          edit.disabled = !state.healthy;
          edit.addEventListener("click", function () {
            state.editingId = todo.id;
            renderList();
          });
          item.appendChild(edit);
        }

        var remove = el("button", {
          type: "button",
          "data-testid": "delete-" + todo.id
        }, "删除");
        remove.disabled = !state.healthy;
        remove.addEventListener("click", function () {
          deleteTodo(todo.id);
        });
        item.appendChild(remove);

        list.appendChild(item);
      });
    }

    function render() {
      renderCounts();
      renderFilters();
      renderList();
    }

    function applyPayload(payload) {
      state.todos = (payload && payload.todos) || [];
      state.counts = (payload && payload.counts) || { all: 0, undone: 0, done: 0 };
      render();
    }

    function refresh() {
      return request("GET", "/todos?filter=" + encodeURIComponent(state.filter)).then(function (res) {
        if (res.status !== 200) {
          setError((res.payload && res.payload.error) || "加载失败");
          return;
        }
        setError("");
        applyPayload(res.payload);
      });
    }

    /**
     * 记录变更后刷新列表。若当前筛选会隐藏刚变更的记录（例如在“未完成”
     * 里勾选完成、在“已完成”里取消完成），回退到“全部”，避免记录丢失。
     */
    function refreshAfterChange(todo) {
      if (todo && state.filter !== "all") {
        var visible =
          state.filter === "done" ? !!todo.done : !todo.done;
        if (!visible) {
          state.filter = "all";
          renderFilters();
        }
      }
      return refresh();
    }

    function addTodo(title) {
      if (!state.healthy) {
        return Promise.resolve(false);
      }
      var trimmed = String(title == null ? "" : title).trim();
      if (!trimmed) {
        setError("标题不能为空");
        return Promise.resolve(false);
      }
      return request("POST", "/todos", { title: trimmed }).then(function (res) {
        if (res.status !== 201) {
          setError((res.payload && res.payload.error) || "添加失败");
          return false;
        }
        setError("");
        return refresh().then(function () {
          return true;
        });
      });
    }

    function saveTitle(id, title) {
      if (!state.healthy) {
        return Promise.resolve(false);
      }
      var trimmed = String(title == null ? "" : title).trim();
      if (!trimmed) {
        setError("标题不能为空");
        return Promise.resolve(false);
      }
      return request("PUT", "/todos/" + encodeURIComponent(id), { title: trimmed }).then(function (res) {
        if (res.status !== 200) {
          setError((res.payload && res.payload.error) || "保存失败");
          return false;
        }
        setError("");
        state.editingId = null;
        return refresh().then(function () {
          return true;
        });
      });
    }

    function toggleTodo(id, done) {
      if (!state.healthy) {
        return Promise.resolve(false);
      }
      return request("PATCH", "/todos/" + encodeURIComponent(id), { done: !!done }).then(function (res) {
        if (res.status !== 200) {
          setError((res.payload && res.payload.error) || "更新失败");
          return false;
        }
        setError("");
        return refreshAfterChange(res.payload && res.payload.todo).then(function () {
          return true;
        });
      });
    }

    function deleteTodo(id) {
      if (!state.healthy) {
        return Promise.resolve(false);
      }
      return request("DELETE", "/todos/" + encodeURIComponent(id)).then(function (res) {
        if (res.status !== 200) {
          setError((res.payload && res.payload.error) || "删除失败");
          return false;
        }
        setError("");
        return refresh().then(function () {
          return true;
        });
      });
    }

    function setFilter(filter) {
      if (FILTERS.indexOf(filter) === -1) {
        return Promise.resolve(false);
      }
      state.filter = filter;
      renderFilters();
      if (!state.healthy) {
        return Promise.resolve(false);
      }
      return refresh().then(function () {
        return true;
      });
    }

    function bind() {
      var form = $("#add-form");
      if (form) {
        form.addEventListener("submit", function (event) {
          if (event && typeof event.preventDefault === "function") {
            event.preventDefault();
          }
          var input = $("#new-title");
          var value = input ? input.value : "";
          addTodo(value).then(function (ok) {
            if (ok && input) {
              input.value = "";
            }
          });
        });
      }
      Array.prototype.forEach.call(doc.querySelectorAll("[data-filter]"), function (node) {
        node.addEventListener("click", function () {
          setFilter(node.getAttribute("data-filter"));
        });
      });
    }

    function init() {
      setInteractive(false);
      bind();
      render();
      return request("GET", "/health").then(function (res) {
        var healthy = res.status === 200 && res.payload && res.payload.healthy === true;
        if (!healthy) {
          setInteractive(false);
          setError("健康检查未通过，页面暂不可交互");
          return false;
        }
        setInteractive(true);
        setError("");
        return refresh().then(function () {
          return true;
        });
      });
    }

    return {
      state: state,
      init: init,
      refresh: refresh,
      addTodo: addTodo,
      saveTitle: saveTitle,
      toggleTodo: toggleTodo,
      deleteTodo: deleteTodo,
      setFilter: setFilter,
      render: render
    };
  }

  var api = { createPage: createPage, FILTERS: FILTERS };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  if (global) {
    global.TodoPage = api;
    if (global.document && typeof global.document.addEventListener === "function") {
      global.document.addEventListener("DOMContentLoaded", function () {
        var page = createPage(global.document, {});
        global.todoPage = page;
        page.init();
      });
    }
  }
})(typeof globalThis !== "undefined" ? globalThis : this);

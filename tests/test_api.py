"""T-03 服务端接口与健康检查测试：C6 增删改查 + C7 健康检查。"""

from __future__ import annotations

import json

import pytest

from src.app import App, AppConfig, TodoApi, create_app, parse_args
from src.health import check_health
from src.store import TodoStore


@pytest.fixture()
def app(tmp_path) -> App:
    return create_app(AppConfig(tmp_path / "data"))


@pytest.fixture()
def api(app: App) -> TodoApi:
    return app.api


def _seed(api: TodoApi) -> tuple[str, str]:
    """新增两条记录，把第一条标记为已完成，返回 (done_id, undone_id)。"""
    _, first = api.add_todo({"title": "买牛奶"})
    _, second = api.add_todo({"title": "写周报"})
    done_id = first["todo"]["id"]
    undone_id = second["todo"]["id"]
    api.set_done(done_id, {"done": True})
    return done_id, undone_id


# --- C6 查询 -------------------------------------------------------------
def test_list_todos_empty(api: TodoApi):
    status, payload = api.list_todos()
    assert status == 200
    assert payload["todos"] == []
    assert payload["counts"] == {"all": 0, "undone": 0, "done": 0}


def test_list_todos_after_add(api: TodoApi):
    api.add_todo({"title": "买牛奶"})
    api.add_todo({"title": "写周报"})
    status, payload = api.list_todos()
    assert status == 200
    assert [t["title"] for t in payload["todos"]] == ["买牛奶", "写周报"]
    assert payload["counts"] == {"all": 2, "undone": 2, "done": 0}


def test_list_todos_default_filter_is_all(api: TodoApi):
    _seed(api)
    status, payload = api.list_todos()
    assert status == 200
    assert len(payload["todos"]) == 2
    assert payload["counts"] == {"all": 2, "undone": 1, "done": 1}


def test_list_todos_filter_all(api: TodoApi):
    _seed(api)
    status, payload = api.list_todos("all")
    assert status == 200
    assert len(payload["todos"]) == 2
    assert payload["counts"] == {"all": 2, "undone": 1, "done": 1}


def test_list_todos_filter_undone(api: TodoApi):
    _done_id, undone_id = _seed(api)
    status, payload = api.list_todos("undone")
    assert status == 200
    assert [t["id"] for t in payload["todos"]] == [undone_id]
    assert all(t["done"] is False for t in payload["todos"])
    assert payload["counts"] == {"all": 2, "undone": 1, "done": 1}


def test_list_todos_filter_done(api: TodoApi):
    done_id, _ = _seed(api)
    status, payload = api.list_todos("done")
    assert status == 200
    assert [t["id"] for t in payload["todos"]] == [done_id]
    assert all(t["done"] is True for t in payload["todos"])
    assert payload["counts"] == {"all": 2, "undone": 1, "done": 1}


@pytest.mark.parametrize("alias", ["全部", "未完成", "已完成"])
def test_list_todos_accepts_chinese_filter(api: TodoApi, alias):
    _seed(api)
    status, payload = api.list_todos(alias)
    assert status == 200
    assert payload["counts"] == {"all": 2, "undone": 1, "done": 1}


def test_list_todos_invalid_filter_returns_400(api: TodoApi):
    status, payload = api.list_todos("bogus")
    assert status == 400
    assert "error" in payload


def test_list_todos_counts_reflect_state(api: TodoApi):
    _, first = api.add_todo({"title": "a"})
    api.add_todo({"title": "b"})
    api.add_todo({"title": "c"})
    api.set_done(first["todo"]["id"], {"done": True})
    _, payload = api.list_todos()
    assert payload["counts"] == {"all": 3, "undone": 2, "done": 1}


# --- C6 新增 -------------------------------------------------------------
def test_add_todo_returns_201_and_record(api: TodoApi):
    status, payload = api.add_todo({"title": "买牛奶"})
    assert status == 201
    todo = payload["todo"]
    assert todo["title"] == "买牛奶"
    assert todo["done"] is False
    assert todo["id"]


def test_add_todo_strips_whitespace(api: TodoApi):
    status, payload = api.add_todo({"title": "  买牛奶  "})
    assert status == 201
    assert payload["todo"]["title"] == "买牛奶"


@pytest.mark.parametrize("blank", ["", "   ", "\t", "\n"])
def test_add_todo_blank_title_returns_400(api: TodoApi, blank):
    status, payload = api.add_todo({"title": blank})
    assert status == 400
    assert "error" in payload
    assert api.list_todos()[1]["todos"] == []


def test_add_todo_missing_title_returns_400(api: TodoApi):
    status, _ = api.add_todo({})
    assert status == 400


def test_add_todo_none_body_returns_400(api: TodoApi):
    status, _ = api.add_todo(None)
    assert status == 400


def test_add_todo_non_string_title_returns_400(api: TodoApi):
    status, _ = api.add_todo({"title": 123})
    assert status == 400


# --- C6 改标题 -----------------------------------------------------------
def test_update_title_success(api: TodoApi):
    _, created = api.add_todo({"title": "旧标题"})
    todo_id = created["todo"]["id"]
    status, payload = api.update_title(todo_id, {"title": "新标题"})
    assert status == 200
    assert payload["todo"]["title"] == "新标题"
    assert api.list_todos()[1]["todos"][0]["title"] == "新标题"


def test_update_title_blank_returns_400(api: TodoApi):
    _, created = api.add_todo({"title": "旧标题"})
    todo_id = created["todo"]["id"]
    status, _ = api.update_title(todo_id, {"title": "   "})
    assert status == 400
    assert api.list_todos()[1]["todos"][0]["title"] == "旧标题"


def test_update_title_missing_id_returns_404(api: TodoApi):
    status, _ = api.update_title("missing", {"title": "新标题"})
    assert status == 404


# --- C6 切换完成 ---------------------------------------------------------
def test_set_done_success(api: TodoApi):
    _, created = api.add_todo({"title": "买牛奶"})
    todo_id = created["todo"]["id"]
    status, payload = api.set_done(todo_id, {"done": True})
    assert status == 200
    assert payload["todo"]["done"] is True
    status, payload = api.set_done(todo_id, {"done": False})
    assert status == 200
    assert payload["todo"]["done"] is False


def test_set_done_missing_id_returns_404(api: TodoApi):
    status, _ = api.set_done("missing", {"done": True})
    assert status == 404


def test_set_done_invalid_body_returns_400(api: TodoApi):
    _, created = api.add_todo({"title": "买牛奶"})
    todo_id = created["todo"]["id"]
    assert api.set_done(todo_id, {})[0] == 400
    assert api.set_done(todo_id, {"done": "yes"})[0] == 400


# --- C6 删除 -------------------------------------------------------------
def test_delete_todo_success(api: TodoApi):
    _, created = api.add_todo({"title": "买牛奶"})
    todo_id = created["todo"]["id"]
    status, payload = api.delete_todo(todo_id)
    assert status == 200
    assert payload == {"removed": True}
    assert api.list_todos()[1]["todos"] == []


def test_delete_todo_missing_id_returns_404(api: TodoApi):
    status, _ = api.delete_todo("missing")
    assert status == 404


# --- C7 健康检查 ---------------------------------------------------------
def test_health_ok(api: TodoApi):
    status, payload = api.health()
    assert status == 200
    assert payload["healthy"] is True
    assert payload["status"] == "ok"
    assert payload["writable"] is True


def test_check_health_accepts_store(tmp_path):
    store = TodoStore(tmp_path / "data")
    result = check_health(store)
    assert result["healthy"] is True
    assert result["status"] == "ok"
    assert result["writable"] is True


def test_check_health_reports_corrupted_data(tmp_path):
    store = TodoStore(tmp_path / "data")
    store.data_dir.mkdir(parents=True, exist_ok=True)
    store.data_file.write_text("{not json", encoding="utf-8")
    result = check_health(store)
    assert result["healthy"] is False
    assert result["status"] == "error"
    assert result["detail"]


def test_health_endpoint_reports_error_status(tmp_path):
    app = create_app(AppConfig(tmp_path / "data"))
    app.store.data_dir.mkdir(parents=True, exist_ok=True)
    app.store.data_file.write_text("{not json", encoding="utf-8")
    status, payload = app.api.health()
    assert status == 503
    assert payload["healthy"] is False
    assert payload["status"] == "error"


# --- 路由分发 ------------------------------------------------------------
def test_dispatch_routes(app: App):
    status, payload = app.dispatch("POST", "/todos", {"title": "买牛奶"})
    assert status == 201
    todo_id = payload["todo"]["id"]

    assert app.dispatch("GET", "/todos")[0] == 200
    assert app.dispatch("PUT", f"/todos/{todo_id}", {"title": "新标题"})[0] == 200
    assert app.dispatch("PATCH", f"/todos/{todo_id}", {"done": True})[0] == 200
    assert app.dispatch("GET", "/health")[0] == 200
    assert app.dispatch("DELETE", f"/todos/{todo_id}")[0] == 200
    assert app.dispatch("GET", "/todos")[1]["todos"] == []


def test_dispatch_filter_query_string(app: App):
    _, first = app.dispatch("POST", "/todos", {"title": "买牛奶"})
    app.dispatch("POST", "/todos", {"title": "写周报"})
    app.dispatch("PATCH", f"/todos/{first['todo']['id']}", {"done": True})

    status, payload = app.dispatch("GET", "/todos?filter=done")
    assert status == 200
    assert [t["id"] for t in payload["todos"]] == [first["todo"]["id"]]
    assert payload["counts"] == {"all": 2, "undone": 1, "done": 1}

    status, payload = app.dispatch("GET", "/todos?filter=undone")
    assert status == 200
    assert len(payload["todos"]) == 1
    assert payload["todos"][0]["done"] is False


def test_dispatch_invalid_filter_returns_400(app: App):
    status, payload = app.dispatch("GET", "/todos?filter=bogus")
    assert status == 400
    assert "error" in payload


def test_dispatch_unknown_route_returns_404(app: App):
    assert app.dispatch("GET", "/nope")[0] == 404


def test_dispatch_blank_title_returns_400(app: App):
    assert app.dispatch("POST", "/todos", {"title": "  "})[0] == 400


def test_handle_json_roundtrip(app: App):
    status, text = app.handle_json("POST", "/todos", json.dumps({"title": "买牛奶"}))
    assert status == 201
    assert json.loads(text)["todo"]["title"] == "买牛奶"


def test_handle_json_invalid_body_returns_400(app: App):
    status, text = app.handle_json("POST", "/todos", "{not json")
    assert status == 400
    assert "error" in json.loads(text)


# --- 装配与启动参数 ------------------------------------------------------
def test_create_app_uses_data_dir(tmp_path):
    data_dir = tmp_path / "custom"
    app = create_app(AppConfig(data_dir))
    app.api.add_todo({"title": "买牛奶"})
    assert (data_dir / "todos.json").exists()


def test_parse_args_data_dir(tmp_path):
    config = parse_args(["--data-dir", str(tmp_path)])
    assert config.data_dir == tmp_path


def test_api_persists_across_app_instances(tmp_path):
    data_dir = tmp_path / "data"
    first = create_app(AppConfig(data_dir))
    _, payload = first.api.add_todo({"title": "买牛奶"})
    todo_id = payload["todo"]["id"]

    second = create_app(AppConfig(data_dir))
    status, listed = second.api.list_todos()
    assert status == 200
    assert [t["id"] for t in listed["todos"]] == [todo_id]

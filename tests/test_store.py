"""T-02 存储层实现测试：C1–C5 行为与磁盘持久化。"""

from __future__ import annotations

import json

import pytest

from src.store import (
    NotFoundError,
    StoreError,
    TodoStore,
    ValidationError,
    create_store,
)


# --- C1 读取 -------------------------------------------------------------
def test_list_todos_empty_when_no_data(tmp_path):
    store = TodoStore(tmp_path)
    assert store.list_todos() == []


def test_list_todos_returns_created_records_in_order(tmp_path):
    store = TodoStore(tmp_path)
    first = store.add_todo("买牛奶")
    second = store.add_todo("写周报")
    todos = store.list_todos()
    assert [t["id"] for t in todos] == [first["id"], second["id"]]
    assert [t["title"] for t in todos] == ["买牛奶", "写周报"]
    assert all(t["done"] is False for t in todos)


def test_list_todos_returns_copies(tmp_path):
    store = TodoStore(tmp_path)
    store.add_todo("买牛奶")
    snapshot = store.list_todos()
    snapshot[0]["title"] = "被篡改"
    assert store.list_todos()[0]["title"] == "买牛奶"


# --- C2 新增 -------------------------------------------------------------
def test_add_todo_returns_record_with_fields(tmp_path):
    store = TodoStore(tmp_path)
    todo = store.add_todo("买牛奶")
    assert set(todo) == {"id", "title", "done"}
    assert todo["title"] == "买牛奶"
    assert todo["done"] is False
    assert isinstance(todo["id"], str) and todo["id"]


def test_add_todo_ids_are_unique(tmp_path):
    store = TodoStore(tmp_path)
    ids = {store.add_todo(f"任务{i}")["id"] for i in range(5)}
    assert len(ids) == 5


def test_add_todo_strips_surrounding_whitespace(tmp_path):
    store = TodoStore(tmp_path)
    todo = store.add_todo("  买牛奶  ")
    assert todo["title"] == "买牛奶"


@pytest.mark.parametrize("blank", ["", "   ", "\t", "\n", " \t\n "])
def test_add_todo_rejects_blank_title(tmp_path, blank):
    store = TodoStore(tmp_path)
    with pytest.raises(ValidationError):
        store.add_todo(blank)
    assert store.list_todos() == []


def test_add_todo_rejects_non_string_title(tmp_path):
    store = TodoStore(tmp_path)
    with pytest.raises(ValidationError):
        store.add_todo(None)


# --- C3 改标题 -----------------------------------------------------------
def test_update_title_changes_title(tmp_path):
    store = TodoStore(tmp_path)
    todo = store.add_todo("旧标题")
    updated = store.update_title(todo["id"], "新标题")
    assert updated["title"] == "新标题"
    assert updated["id"] == todo["id"]
    assert store.list_todos()[0]["title"] == "新标题"


def test_update_title_rejects_blank_title(tmp_path):
    store = TodoStore(tmp_path)
    todo = store.add_todo("旧标题")
    with pytest.raises(ValidationError):
        store.update_title(todo["id"], "   ")
    assert store.list_todos()[0]["title"] == "旧标题"


def test_update_title_missing_id_raises_not_found(tmp_path):
    store = TodoStore(tmp_path)
    with pytest.raises(NotFoundError):
        store.update_title("missing-id", "新标题")


# --- C4 切换 done --------------------------------------------------------
def test_set_done_toggles_state(tmp_path):
    store = TodoStore(tmp_path)
    todo = store.add_todo("买牛奶")
    done = store.set_done(todo["id"], True)
    assert done["done"] is True
    assert store.list_todos()[0]["done"] is True
    undone = store.set_done(todo["id"], False)
    assert undone["done"] is False
    assert store.list_todos()[0]["done"] is False


def test_set_done_missing_id_raises_not_found(tmp_path):
    store = TodoStore(tmp_path)
    with pytest.raises(NotFoundError):
        store.set_done("missing-id", True)


# --- C5 删除 -------------------------------------------------------------
def test_delete_todo_removes_record(tmp_path):
    store = TodoStore(tmp_path)
    keep = store.add_todo("保留")
    drop = store.add_todo("删除")
    assert store.delete_todo(drop["id"]) is True
    remaining = store.list_todos()
    assert [t["id"] for t in remaining] == [keep["id"]]


def test_delete_todo_missing_id_raises_not_found(tmp_path):
    store = TodoStore(tmp_path)
    with pytest.raises(NotFoundError):
        store.delete_todo("missing-id")


# --- 持久化 --------------------------------------------------------------
def test_records_persist_across_store_instances(tmp_path):
    store = TodoStore(tmp_path)
    todo = store.add_todo("买牛奶")
    store.set_done(todo["id"], True)

    reopened = TodoStore(tmp_path)
    todos = reopened.list_todos()
    assert len(todos) == 1
    assert todos[0] == {"id": todo["id"], "title": "买牛奶", "done": True}


def test_data_written_into_data_dir(tmp_path):
    data_dir = tmp_path / "nested" / "data"
    store = create_store(data_dir)
    store.add_todo("买牛奶")
    assert store.data_file.exists()
    assert store.data_file.parent == data_dir
    raw = json.loads(store.data_file.read_text(encoding="utf-8"))
    assert isinstance(raw, list) and raw[0]["title"] == "买牛奶"


def test_delete_persists_across_instances(tmp_path):
    store = TodoStore(tmp_path)
    todo = store.add_todo("买牛奶")
    store.delete_todo(todo["id"])
    assert TodoStore(tmp_path).list_todos() == []


def test_corrupted_data_file_raises_store_error(tmp_path):
    store = TodoStore(tmp_path)
    store.data_dir.mkdir(parents=True, exist_ok=True)
    store.data_file.write_text("{not json", encoding="utf-8")
    with pytest.raises(StoreError):
        store.list_todos()

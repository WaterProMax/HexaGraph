import json
from pathlib import Path

import pytest

import store


@pytest.fixture()
def data_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "items.json"


def test_ensure_data_file_creates_empty_list(data_path: Path) -> None:
    assert not data_path.exists()
    path = store.ensure_data_file(data_path)
    assert path == data_path
    assert data_path.exists()
    assert json.loads(data_path.read_text(encoding="utf-8")) == []
    assert store.load_items(data_path) == []


def test_load_items_missing_file_returns_empty_and_rebuilds(data_path: Path) -> None:
    assert store.load_items(data_path) == []
    assert data_path.exists()
    assert json.loads(data_path.read_text(encoding="utf-8")) == []


def test_load_items_corrupted_file_returns_empty_and_rebuilds(data_path: Path) -> None:
    data_path.parent.mkdir(parents=True, exist_ok=True)
    data_path.write_text("{not valid json", encoding="utf-8")
    assert store.load_items(data_path) == []
    assert json.loads(data_path.read_text(encoding="utf-8")) == []


def test_add_item_fields_and_unique_ids(data_path: Path) -> None:
    payload = {"title": "黑色钱包", "description": "地铁站捡到", "contact": "a@b.com"}
    first = store.add_item(dict(payload), data_path)
    second = store.add_item(dict(payload), data_path)

    for record in (first, second):
        assert record["title"] == payload["title"]
        assert record["description"] == payload["description"]
        assert record["contact"] == payload["contact"]
        assert record["status"] == "open"
        assert isinstance(record["id"], str) and record["id"]
        assert isinstance(record["created_at"], str) and record["created_at"]

    assert first["id"] != second["id"]

    items = store.load_items(data_path)
    assert len(items) == 2
    assert {item["id"] for item in items} == {first["id"], second["id"]}


def test_get_item_hit_and_miss(data_path: Path) -> None:
    record = store.add_item({"title": "钥匙"}, data_path)
    found = store.get_item(record["id"], data_path)
    assert found is not None
    assert found["id"] == record["id"]
    assert found["title"] == "钥匙"
    assert store.get_item("does-not-exist", data_path) is None


def test_mark_found_persists(data_path: Path) -> None:
    record = store.add_item({"title": "雨伞"}, data_path)
    assert store.mark_found(record["id"], data_path) is True

    reloaded = store.get_item(record["id"], data_path)
    assert reloaded is not None
    assert reloaded["status"] == "found"

    raw = json.loads(data_path.read_text(encoding="utf-8"))
    assert raw[0]["status"] == "found"


def test_mark_found_missing_returns_false(data_path: Path) -> None:
    store.ensure_data_file(data_path)
    assert store.mark_found("missing-id", data_path) is False


def test_save_items_rewrites_valid_json_array(data_path: Path) -> None:
    store.add_item({"title": "旧记录"}, data_path)
    new_items = [{"id": "x1", "title": "新记录", "status": "open"}]
    store.save_items(new_items, data_path)

    raw = json.loads(data_path.read_text(encoding="utf-8"))
    assert isinstance(raw, list)
    assert raw == new_items
    assert store.load_items(data_path) == new_items


def test_save_items_leaves_no_temp_files(data_path: Path) -> None:
    store.save_items([{"id": "a"}], data_path)
    leftovers = [p.name for p in data_path.parent.iterdir() if p.name != data_path.name]
    assert leftovers == []
"""补充 F-09 主路径端到端 pytest 用例（发布/搜索/标记已找回）。

本测试文件独立于 tests/test_main_paths.py，直接调用 store.py 与 search_extra.py
验证三条主路径：
- F-01：发布后 JSON 新增且 id 唯一
- F-03：搜索命中且倒序
- F-05：标记已找回后列表/详情/JSON 三处状态一致并重新读取仍为 found

仅使用 pytest 与标准库，无第三方依赖。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import search_extra
import store


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------

def _make_valid_form() -> dict[str, Any]:
    """生成一个合法的发布表单。"""
    return {
        "title": "黑色钱包",
        "location": "图书馆三楼",
        "event_time": "2024-05-01 10:30",
        "description": "内有校园卡和少量现金",
        "contact": "13800000000",
        "type": "lost",
    }


def _make_items_for_search() -> list[dict[str, Any]]:
    """构造用于搜索测试的多条记录。"""
    return [
        {
            "id": "item1",
            "title": "黑色钱包",
            "description": "内有校园卡",
            "location": "图书馆三楼",
            "created_at": "2024-05-01T10:00:00+00:00",
            "status": "open",
        },
        {
            "id": "item2",
            "title": "Blue Umbrella",
            "description": "Found near the gate",
            "location": "Main Gate",
            "created_at": "2024-05-03T09:00:00+00:00",
            "status": "open",
        },
        {
            "id": "item3",
            "title": "学生证",
            "description": "姓名模糊，蓝色卡套",
            "location": "食堂二楼",
            "created_at": "2024-05-02T12:00:00+00:00",
            "status": "open",
        },
    ]


# ---------------------------------------------------------------------------
# F-01：发布路径 —— 发布后 JSON 新增且 id 唯一
# ---------------------------------------------------------------------------

class TestPublishPathExtra:
    """F-01 发布路径端到端测试：发布后 JSON 新增且 id 唯一。"""

    @pytest.fixture()
    def data_path(self, tmp_path: Path) -> Path:
        return tmp_path / "data" / "items.json"

    def test_publish_adds_new_record_to_json(self, data_path: Path) -> None:
        """发布后 JSON 文件新增一条记录。"""
        form = _make_valid_form()
        
        # 发布前文件为空或不存在
        items_before = store.load_items(data_path)
        assert len(items_before) == 0
        
        # 发布
        record = store.add_item(form, data_path)
        
        # 发布后 JSON 文件新增一条记录
        items_after = store.load_items(data_path)
        assert len(items_after) == 1
        assert items_after[0]["id"] == record["id"]

    def test_publish_generates_unique_id(self, data_path: Path) -> None:
        """多次发布生成的 id 唯一。"""
        form = _make_valid_form()
        
        record1 = store.add_item(dict(form), data_path)
        record2 = store.add_item(dict(form), data_path)
        
        assert record1["id"] != record2["id"]
        
        # 验证 JSON 中有两条记录且 id 不同
        items = store.load_items(data_path)
        assert len(items) == 2
        ids = {item["id"] for item in items}
        assert len(ids) == 2
        assert record1["id"] in ids
        assert record2["id"] in ids

    def test_publish_persists_to_json_file(self, data_path: Path) -> None:
        """发布后数据持久化到 JSON 文件。"""
        form = _make_valid_form()
        record = store.add_item(form, data_path)
        
        # 验证文件存在
        assert data_path.exists()
        
        # 直接读取 JSON 文件内容
        raw = json.loads(data_path.read_text(encoding="utf-8"))
        assert isinstance(raw, list)
        assert len(raw) == 1
        assert raw[0]["id"] == record["id"]
        assert raw[0]["title"] == form["title"]


# ---------------------------------------------------------------------------
# F-03：搜索路径 —— 搜索命中且倒序
# ---------------------------------------------------------------------------

class TestSearchPathExtra:
    """F-03 搜索路径端到端测试：搜索命中且倒序。"""

    @pytest.fixture()
    def data_path(self, tmp_path: Path) -> Path:
        return tmp_path / "data" / "items.json"

    @pytest.fixture()
    def items_with_data(self, data_path: Path) -> list[dict[str, Any]]:
        """将预构造的记录写入数据文件并返回。"""
        items = _make_items_for_search()
        store.save_items(items, data_path)
        return items

    def test_search_hits_by_keyword(self, data_path: Path, items_with_data: list[dict[str, Any]]) -> None:
        """搜索能命中包含关键词的记录。"""
        loaded = store.load_items(data_path)
        
        # 使用 search_extra.search_items 进行搜索
        result = search_extra.search_items(loaded, "钱包")
        
        # 应命中 item1（标题含"黑色钱包"）
        assert len(result) == 1
        assert result[0]["id"] == "item1"

    def test_search_hits_case_insensitive(self, data_path: Path, items_with_data: list[dict[str, Any]]) -> None:
        """搜索大小写不敏感。"""
        loaded = store.load_items(data_path)
        
        # 使用小写搜索 "blue" 应命中 item2（标题含 "Blue Umbrella"）
        result = search_extra.search_items(loaded, "blue")
        assert len(result) == 1
        assert result[0]["id"] == "item2"

    def test_search_results_sorted_descending(self, data_path: Path, items_with_data: list[dict[str, Any]]) -> None:
        """搜索结果按 created_at 倒序排列。"""
        loaded = store.load_items(data_path)
        
        # 空关键词返回全部，应按 created_at 倒序
        result = search_extra.search_items(loaded, "")
        
        # item2 (2024-05-03) > item3 (2024-05-02) > item1 (2024-05-01)
        ids = [item["id"] for item in result]
        assert ids == ["item2", "item3", "item1"]

    def test_search_multi_keyword_and_match(self, data_path: Path, items_with_data: list[dict[str, Any]]) -> None:
        """多关键词 AND 匹配：两个关键词都需命中同一条目。"""
        loaded = store.load_items(data_path)
        
        # "BLUE gate" 应命中 item2（标题含 Blue，描述含 gate）
        result = search_extra.search_items(loaded, "BLUE gate")
        ids = [item["id"] for item in result]
        assert ids == ["item2"]

    def test_search_no_match_returns_empty(self, data_path: Path, items_with_data: list[dict[str, Any]]) -> None:
        """无命中时返回空列表。"""
        loaded = store.load_items(data_path)
        
        result = search_extra.search_items(loaded, "不存在的关键词xyz")
        assert result == []


# ---------------------------------------------------------------------------
# F-05：标记已找回路径 —— 列表/详情/JSON 三处状态一致并重新读取仍为 found
# ---------------------------------------------------------------------------

class TestMarkFoundPathExtra:
    """F-05 标记已找回路径端到端测试：标记已找回后列表/详情/JSON 三处状态一致并重新读取仍为 found。"""

    @pytest.fixture()
    def data_path(self, tmp_path: Path) -> Path:
        return tmp_path / "data" / "items.json"

    def test_mark_found_consistent_across_list_detail_json(self, data_path: Path) -> None:
        """标记已找回后，列表/详情/JSON 三处状态一致。"""
        # 添加一条记录
        record = store.add_item({"title": "雨伞", "type": "lost"}, data_path)
        item_id = record["id"]
        
        # 标记已找回
        assert store.mark_found(item_id, data_path) is True
        
        # 1. 详情（get_item）中状态为 found
        detail = store.get_item(item_id, data_path)
        assert detail is not None
        assert detail["status"] == "found"
        
        # 2. 列表（load_items）中该记录状态为 found
        items = store.load_items(data_path)
        matched = [item for item in items if item["id"] == item_id]
        assert len(matched) == 1
        assert matched[0]["status"] == "found"
        
        # 3. JSON 文件中状态为 found
        raw = json.loads(data_path.read_text(encoding="utf-8"))
        json_matched = [item for item in raw if item["id"] == item_id]
        assert len(json_matched) == 1
        assert json_matched[0]["status"] == "found"

    def test_mark_found_persists_after_reload(self, data_path: Path) -> None:
        """重新读取（模拟重启）后状态仍为 found。"""
        # 添加一条记录
        record = store.add_item({"title": "钥匙", "type": "lost"}, data_path)
        item_id = record["id"]
        
        # 标记已找回
        store.mark_found(item_id, data_path)
        
        # 模拟重启：重新从文件加载
        reloaded_items = store.load_items(data_path)
        matched = [item for item in reloaded_items if item["id"] == item_id]
        assert len(matched) == 1
        assert matched[0]["status"] == "found"
        
        # 再次重新加载，状态仍为 found
        reloaded_again = store.load_items(data_path)
        matched_again = [item for item in reloaded_again if item["id"] == item_id]
        assert len(matched_again) == 1
        assert matched_again[0]["status"] == "found"

    def test_mark_found_detail_status_is_found(self, data_path: Path) -> None:
        """标记已找回后，详情查询返回的状态为 found。"""
        record = store.add_item({"title": "书包", "type": "lost"}, data_path)
        item_id = record["id"]
        
        store.mark_found(item_id, data_path)
        
        found = store.get_item(item_id, data_path)
        assert found is not None
        assert found["status"] == "found"

    def test_mark_found_list_status_is_found(self, data_path: Path) -> None:
        """标记已找回后，列表查询中该记录状态为 found。"""
        record = store.add_item({"title": "手表", "type": "lost"}, data_path)
        item_id = record["id"]
        
        store.mark_found(item_id, data_path)
        
        items = store.load_items(data_path)
        matched = [item for item in items if item["id"] == item_id]
        assert len(matched) == 1
        assert matched[0]["status"] == "found"

    def test_mark_found_json_file_status_is_found(self, data_path: Path) -> None:
        """标记已找回后，JSON 文件中该记录状态为 found。"""
        record = store.add_item({"title": "笔记本", "type": "lost"}, data_path)
        item_id = record["id"]
        
        store.mark_found(item_id, data_path)
        
        raw = json.loads(data_path.read_text(encoding="utf-8"))
        matched = [item for item in raw if item["id"] == item_id]
        assert len(matched) == 1
        assert matched[0]["status"] == "found"

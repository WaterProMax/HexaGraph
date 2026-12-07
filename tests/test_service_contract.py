"""集成验证：校验与检索服务对 HTTP 路由的输入契约（C2）。

验证 search_extra 的 validate_item_form / search_items / sort_by_created_at
输出结构与 C2 契约一致（valid、errors、results 字段存在且类型正确），
并验证与 store.py 全量读取结果组合后能产出按 created_at 倒序的搜索结果，
确保 M3 路由可直接消费。

C2 契约定义的响应结构：
{
    "valid": bool,       # 表单校验是否通过
    "errors": list,      # 错误列表（每项为 {"field": str, "message": str}）
    "results": list,     # 搜索结果列表（按 created_at 倒序）
}
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import search_extra
import store


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------

def _valid_form() -> dict[str, Any]:
    """生成一个合法的发布表单。"""
    return {
        "title": "黑色钱包",
        "location": "图书馆三楼",
        "event_time": "2024-05-01 10:30",
        "description": "内有校园卡和少量现金",
        "contact": "13800000000",
        "type": "lost",
    }


def _build_c2_response(
    form: dict[str, Any] | None,
    items: list[dict[str, Any]],
    keyword: str | None = None,
) -> dict[str, Any]:
    """构建符合 C2 契约的响应结构。

    使用 search_extra 模块的函数来构建响应：
    - validate_item_form 用于校验表单
    - search_items 用于检索物品
    """
    errors = search_extra.validate_item_form(form)
    valid = len(errors) == 0
    results = search_extra.search_items(items, keyword)

    return {
        "valid": valid,
        "errors": errors,
        "results": results,
    }


# ---------------------------------------------------------------------------
# C2 契约：validate_item_form 输出结构验证
# ---------------------------------------------------------------------------

class TestValidateItemFormContract:
    """验证 validate_item_form 输出符合 C2 契约的 errors 字段要求。"""

    def test_validate_item_form_returns_list(self) -> None:
        """validate_item_form 返回列表类型。"""
        result = search_extra.validate_item_form(_valid_form())
        assert isinstance(result, list)

    def test_validate_item_form_errors_have_field_and_message(self) -> None:
        """错误项包含 field 和 message 字段。"""
        errors = search_extra.validate_item_form({})
        assert len(errors) > 0
        for err in errors:
            assert isinstance(err, dict)
            assert "field" in err
            assert "message" in err
            assert isinstance(err["field"], str)
            assert isinstance(err["message"], str)

    def test_valid_form_produces_empty_errors(self) -> None:
        """合法表单产生空错误列表。"""
        errors = search_extra.validate_item_form(_valid_form())
        assert errors == []
        assert isinstance(errors, list)

    def test_invalid_form_produces_non_empty_errors(self) -> None:
        """非法表单产生非空错误列表。"""
        errors = search_extra.validate_item_form({})
        assert len(errors) > 0

    def test_valid_can_be_derived_from_errors(self) -> None:
        """valid 字段可以从 errors 列表推导得出。"""
        # 合法表单
        errors = search_extra.validate_item_form(_valid_form())
        valid = len(errors) == 0
        assert valid is True

        # 非法表单
        errors = search_extra.validate_item_form({})
        valid = len(errors) == 0
        assert valid is False


# ---------------------------------------------------------------------------
# C2 契约：search_items 输出结构验证
# ---------------------------------------------------------------------------

class TestSearchItemsContract:
    """验证 search_items 输出符合 C2 契约的 results 字段要求。"""

    def _sample_items(self) -> list[dict[str, Any]]:
        return [
            {
                "id": "1",
                "title": "黑色钱包",
                "description": "内有校园卡",
                "location": "图书馆三楼",
                "created_at": "2024-05-01T10:00:00+00:00",
            },
            {
                "id": "2",
                "title": "Blue Umbrella",
                "description": "Found near the gate",
                "location": "Main Gate",
                "created_at": "2024-05-03T09:00:00+00:00",
            },
            {
                "id": "3",
                "title": "学生证",
                "description": "姓名模糊，蓝色卡套",
                "location": "食堂二楼",
                "created_at": "2024-05-02T12:00:00+00:00",
            },
        ]

    def test_search_items_returns_list(self) -> None:
        """search_items 返回列表类型。"""
        result = search_extra.search_items(self._sample_items(), "钱包")
        assert isinstance(result, list)

    def test_search_items_results_are_mappings(self) -> None:
        """搜索结果中的每个元素都是映射类型。"""
        result = search_extra.search_items(self._sample_items(), "")
        for item in result:
            assert hasattr(item, "__getitem__")  # Mapping-like

    def test_search_items_empty_keyword_returns_all(self) -> None:
        """空关键词返回全部条目。"""
        items = self._sample_items()
        result = search_extra.search_items(items, "")
        assert len(result) == len(items)

    def test_search_items_no_match_returns_empty_list(self) -> None:
        """无匹配时返回空列表。"""
        result = search_extra.search_items(self._sample_items(), "不存在的关键词")
        assert result == []
        assert isinstance(result, list)


# ---------------------------------------------------------------------------
# C2 契约：sort_by_created_at 输出结构验证
# ---------------------------------------------------------------------------

class TestSortByCreatedAtContract:
    """验证 sort_by_created_at 输出符合 C2 契约的 results 字段要求。"""

    def _sample_items(self) -> list[dict[str, Any]]:
        return [
            {
                "id": "1",
                "title": "黑色钱包",
                "created_at": "2024-05-01T10:00:00+00:00",
            },
            {
                "id": "2",
                "title": "Blue Umbrella",
                "created_at": "2024-05-03T09:00:00+00:00",
            },
            {
                "id": "3",
                "title": "学生证",
                "created_at": "2024-05-02T12:00:00+00:00",
            },
        ]

    def test_sort_by_created_at_returns_list(self) -> None:
        """sort_by_created_at 返回列表类型。"""
        result = search_extra.sort_by_created_at(self._sample_items())
        assert isinstance(result, list)

    def test_sort_by_created_at_descending_order(self) -> None:
        """排序结果为 created_at 倒序。"""
        result = search_extra.sort_by_created_at(self._sample_items())
        ids = [item["id"] for item in result]
        # 2024-05-03 > 2024-05-02 > 2024-05-01
        assert ids == ["2", "3", "1"]

    def test_sort_by_created_at_handles_none_input(self) -> None:
        """None 输入返回空列表。"""
        result = search_extra.sort_by_created_at(None)
        assert result == []
        assert isinstance(result, list)

    def test_sort_by_created_at_handles_empty_input(self) -> None:
        """空列表输入返回空列表。"""
        result = search_extra.sort_by_created_at([])
        assert result == []
        assert isinstance(result, list)


# ---------------------------------------------------------------------------
# C2 契约：完整响应结构验证
# ---------------------------------------------------------------------------

class TestC2ResponseStructure:
    """验证完整的 C2 响应结构包含 valid、errors、results 字段且类型正确。"""

    def test_c2_response_has_valid_field(self) -> None:
        """C2 响应包含 valid 字段且为布尔值。"""
        response = _build_c2_response(_valid_form(), [])
        assert "valid" in response
        assert isinstance(response["valid"], bool)

    def test_c2_response_has_errors_field(self) -> None:
        """C2 响应包含 errors 字段且为列表。"""
        response = _build_c2_response(_valid_form(), [])
        assert "errors" in response
        assert isinstance(response["errors"], list)

    def test_c2_response_has_results_field(self) -> None:
        """C2 响应包含 results 字段且为列表。"""
        response = _build_c2_response(_valid_form(), [])
        assert "results" in response
        assert isinstance(response["results"], list)

    def test_c2_response_valid_true_for_valid_form(self) -> None:
        """合法表单时 valid 为 True。"""
        response = _build_c2_response(_valid_form(), [])
        assert response["valid"] is True
        assert response["errors"] == []

    def test_c2_response_valid_false_for_invalid_form(self) -> None:
        """非法表单时 valid 为 False。"""
        response = _build_c2_response({}, [])
        assert response["valid"] is False
        assert len(response["errors"]) > 0

    def test_c2_response_errors_structure(self) -> None:
        """errors 列表中每项包含 field 和 message 字段。"""
        response = _build_c2_response({}, [])
        for err in response["errors"]:
            assert isinstance(err, dict)
            assert "field" in err
            assert "message" in err


# ---------------------------------------------------------------------------
# F-08：与 store.py 组合后搜索结果按 created_at 倒序
# ---------------------------------------------------------------------------

class TestStoreIntegrationWithSortOrder:
    """验证与 store.py 全量读取结果组合后能产出按 created_at 倒序的搜索结果。"""

    def _setup_store_with_items(self, data_path: Path) -> list[dict[str, Any]]:
        """在 store 中创建多条记录并返回。

        注意：store.add_item 会覆盖 created_at 字段，所以使用 save_items
        直接保存具有特定 created_at 值的记录。
        """
        items_data = [
            {
                "id": "item1",
                "title": "黑色钱包",
                "description": "内有校园卡",
                "location": "图书馆三楼",
                "type": "lost",
                "status": "open",
                "created_at": "2024-05-01T10:00:00+00:00",
            },
            {
                "id": "item2",
                "title": "Blue Umbrella",
                "description": "Found near the gate",
                "location": "Main Gate",
                "type": "found",
                "status": "open",
                "created_at": "2024-05-03T09:00:00+00:00",
            },
            {
                "id": "item3",
                "title": "学生证",
                "description": "姓名模糊，蓝色卡套",
                "location": "食堂二楼",
                "type": "lost",
                "status": "open",
                "created_at": "2024-05-02T12:00:00+00:00",
            },
        ]
        store.save_items(items_data, data_path)
        return store.load_items(data_path)

    def test_store_load_combined_with_search_returns_sorted_results(
        self, tmp_path: Path
    ) -> None:
        """从 store 加载数据后搜索，结果按 created_at 倒序。"""
        data_path = tmp_path / "data" / "items.json"
        store.ensure_data_file(data_path)

        items = self._setup_store_with_items(data_path)

        # 使用 search_extra.search_items 进行搜索
        result = search_extra.search_items(items, "")

        # 验证结果按 created_at 倒序
        created_ats = [item["created_at"] for item in result]
        assert created_ats == sorted(created_ats, reverse=True)

        # 验证顺序：2024-05-03 > 2024-05-02 > 2024-05-01
        titles = [item["title"] for item in result]
        assert titles == ["Blue Umbrella", "学生证", "黑色钱包"]

    def test_store_load_combined_with_keyword_search_returns_sorted_results(
        self, tmp_path: Path
    ) -> None:
        """从 store 加载数据后按关键词搜索，结果仍按 created_at 倒序。"""
        data_path = tmp_path / "data" / "items.json"
        store.ensure_data_file(data_path)

        items = self._setup_store_with_items(data_path)

        # 搜索包含"卡"的物品（黑色钱包和学生证）
        result = search_extra.search_items(items, "卡")

        # 验证结果按 created_at 倒序
        created_ats = [item["created_at"] for item in result]
        assert created_ats == sorted(created_ats, reverse=True)

        # 学生证 (2024-05-02) > 黑色钱包 (2024-05-01)
        titles = [item["title"] for item in result]
        assert titles == ["学生证", "黑色钱包"]

    def test_c2_response_with_store_data_has_sorted_results(
        self, tmp_path: Path
    ) -> None:
        """C2 响应中的 results 字段包含按 created_at 倒序的 store 数据。"""
        data_path = tmp_path / "data" / "items.json"
        store.ensure_data_file(data_path)

        items = self._setup_store_with_items(data_path)

        # 构建 C2 响应
        response = _build_c2_response(_valid_form(), items, "")

        # 验证响应结构
        assert response["valid"] is True
        assert response["errors"] == []
        assert isinstance(response["results"], list)

        # 验证结果按 created_at 倒序
        created_ats = [item["created_at"] for item in response["results"]]
        assert created_ats == sorted(created_ats, reverse=True)

    def test_m3_route_can_consume_c2_response_structure(
        self, tmp_path: Path
    ) -> None:
        """验证 M3 路由可以直接消费 C2 响应结构。

        M3 路由期望的响应结构：
        - valid: bool
        - errors: list
        - results: list (按 created_at 倒序)
        """
        data_path = tmp_path / "data" / "items.json"
        store.ensure_data_file(data_path)

        items = self._setup_store_with_items(data_path)

        # 模拟 M3 路由处理请求
        form = _valid_form()
        keyword = ""

        # 构建 C2 响应
        response = _build_c2_response(form, items, keyword)

        # M3 路由可以访问这些字段
        assert "valid" in response
        assert "errors" in response
        assert "results" in response

        # 验证类型
        assert isinstance(response["valid"], bool)
        assert isinstance(response["errors"], list)
        assert isinstance(response["results"], list)

        # 验证结果按 created_at 倒序
        if response["results"]:
            created_ats = [item["created_at"] for item in response["results"]]
            assert created_ats == sorted(created_ats, reverse=True)

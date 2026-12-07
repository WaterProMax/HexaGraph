"""search_extra.py 的单元测试（W2-01）。

覆盖：
- 校验：必填缺失、非法时间、非法类型（三类错误）；
- 检索：大小写不敏感命中、多关键词 AND、空关键词全量、无命中空结果；
- 排序：created_at 倒序，以及与搜索组合。
"""

from __future__ import annotations

import search_extra


def _valid_form() -> dict:
    return {
        "title": "黑色钱包",
        "location": "图书馆三楼",
        "event_time": "2024-05-01 10:30",
        "description": "内有校园卡和少量现金",
        "contact": "13800000000",
        "type": "lost",
    }


def _fields(errors: list[dict]) -> list[str]:
    return [err["field"] for err in errors]


# ---------------------------------------------------------------- 校验：合法


def test_valid_form_has_no_errors() -> None:
    assert search_extra.validate_item_form(_valid_form()) == []


def test_valid_form_found_type_has_no_errors() -> None:
    form = _valid_form()
    form["type"] = "found"
    assert search_extra.validate_item_form(form) == []


# ---------------------------------------------------------------- 校验：必填缺失


def test_missing_all_required_fields_reported() -> None:
    errors = search_extra.validate_item_form({})
    assert len(errors) == len(search_extra.REQUIRED_FIELDS)
    assert _fields(errors) == list(search_extra.REQUIRED_FIELDS)
    for err in errors:
        assert err["message"]


def test_blank_required_field_reported() -> None:
    form = _valid_form()
    form["title"] = "   "
    errors = search_extra.validate_item_form(form)
    assert _fields(errors) == ["title"]


def test_none_form_reports_all_required_fields() -> None:
    errors = search_extra.validate_item_form(None)
    assert _fields(errors) == list(search_extra.REQUIRED_FIELDS)


def test_non_mapping_form_rejected() -> None:
    errors = search_extra.validate_item_form(["not", "a", "mapping"])  # type: ignore[arg-type]
    assert errors
    assert errors[0]["field"] == "form"


# ---------------------------------------------------------------- 校验：非法时间


def test_invalid_event_time_slash_format() -> None:
    form = _valid_form()
    form["event_time"] = "2024/13/40"
    errors = search_extra.validate_item_form(form)
    assert _fields(errors) == ["event_time"]


def test_invalid_event_time_nonexistent_date() -> None:
    form = _valid_form()
    form["event_time"] = "2024-13-40 10:00"
    errors = search_extra.validate_item_form(form)
    assert _fields(errors) == ["event_time"]


def test_invalid_event_time_missing_minutes() -> None:
    form = _valid_form()
    form["event_time"] = "2024-05-01 10"
    errors = search_extra.validate_item_form(form)
    assert _fields(errors) == ["event_time"]


def test_invalid_event_time_non_string() -> None:
    form = _valid_form()
    form["event_time"] = 20240501
    errors = search_extra.validate_item_form(form)
    assert _fields(errors) == ["event_time"]


# ---------------------------------------------------------------- 校验：非法类型


def test_invalid_type_rejected() -> None:
    form = _valid_form()
    form["type"] = "other"
    errors = search_extra.validate_item_form(form)
    assert _fields(errors) == ["type"]


def test_type_case_sensitive_rejected() -> None:
    form = _valid_form()
    form["type"] = "Lost"
    errors = search_extra.validate_item_form(form)
    assert _fields(errors) == ["type"]


def test_multiple_errors_collected() -> None:
    form = _valid_form()
    form["title"] = ""
    form["event_time"] = "2024/13/40"
    form["type"] = "unknown"
    errors = search_extra.validate_item_form(form)
    assert _fields(errors) == ["title", "event_time", "type"]


# ---------------------------------------------------------------- 检索


def _items() -> list[dict]:
    return [
        {
            "id": 1,
            "title": "黑色钱包",
            "description": "内有校园卡",
            "location": "图书馆三楼",
            "created_at": "2024-05-01 10:00",
        },
        {
            "id": 2,
            "title": "Blue Umbrella",
            "description": "Found near the gate",
            "location": "Main Gate",
            "created_at": "2024-05-03 09:00",
        },
        {
            "id": 3,
            "title": "学生证",
            "description": "姓名模糊，蓝色卡套",
            "location": "食堂二楼",
            "created_at": "2024-05-02 12:00",
        },
    ]


def test_search_case_insensitive_title() -> None:
    assert [i["id"] for i in search_extra.search_items(_items(), "blue")] == [2]
    assert [i["id"] for i in search_extra.search_items(_items(), "BLUE")] == [2]
    assert [i["id"] for i in search_extra.search_items(_items(), "BlUe")] == [2]


def test_search_matches_description_and_location() -> None:
    assert [i["id"] for i in search_extra.search_items(_items(), "校园卡")] == [1]
    assert [i["id"] for i in search_extra.search_items(_items(), "食堂")] == [3]


def test_search_multi_keyword_and() -> None:
    # 两个关键词都命中同一条目
    assert [i["id"] for i in search_extra.search_items(_items(), "BLUE gate")] == [2]
    # 关键词分别命中不同条目时不应返回结果
    assert search_extra.search_items(_items(), "钱包 食堂") == []


def test_search_empty_keyword_returns_all() -> None:
    items = _items()
    assert len(search_extra.search_items(items, "")) == len(items)
    assert len(search_extra.search_items(items, "   ")) == len(items)
    assert len(search_extra.search_items(items, None)) == len(items)


def test_search_no_match_returns_empty_list() -> None:
    result = search_extra.search_items(_items(), "不存在的关键词")
    assert result == []
    assert isinstance(result, list)


def test_search_does_not_mutate_input() -> None:
    items = _items()
    original_order = [i["id"] for i in items]
    search_extra.search_items(items, "")
    assert [i["id"] for i in items] == original_order


# ---------------------------------------------------------------- 排序


def test_sort_by_created_at_desc() -> None:
    result = search_extra.sort_by_created_at(_items())
    assert [i["id"] for i in result] == [2, 3, 1]
    created = [i["created_at"] for i in result]
    assert created == sorted(created, reverse=True)


def test_sort_by_created_at_does_not_mutate_input() -> None:
    items = _items()
    search_extra.sort_by_created_at(items)
    assert [i["id"] for i in items] == [1, 2, 3]


def test_sort_by_created_at_handles_none_and_empty() -> None:
    assert search_extra.sort_by_created_at(None) == []
    assert search_extra.sort_by_created_at([]) == []


# ---------------------------------------------------------------- 排序 + 搜索组合


def test_search_results_sorted_desc() -> None:
    result = search_extra.search_items(_items(), "")
    assert [i["id"] for i in result] == [2, 3, 1]


def test_search_filtered_results_still_sorted_desc() -> None:
    items = [
        {
            "id": 10,
            "title": "钥匙",
            "description": "一串钥匙",
            "location": "教学楼",
            "created_at": "2024-05-01 08:00",
        },
        {
            "id": 11,
            "title": "钥匙扣",
            "description": "钥匙扣挂件",
            "location": "教学楼",
            "created_at": "2024-05-04 08:00",
        },
        {
            "id": 12,
            "title": "雨伞",
            "description": "长柄雨伞",
            "location": "教学楼",
            "created_at": "2024-05-05 08:00",
        },
    ]
    result = search_extra.search_items(items, "钥匙")
    assert [i["id"] for i in result] == [11, 10]


def test_sort_then_search_combination() -> None:
    items = _items()
    sorted_items = search_extra.sort_by_created_at(items)
    result = search_extra.search_items(sorted_items, "卡")
    # 命中 id=1（校园卡）与 id=3（卡套），按 created_at 倒序：3 晚于 1
    assert [i["id"] for i in result] == [3, 1]
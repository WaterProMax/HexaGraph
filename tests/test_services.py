"""services.py 的单元测试：表单校验（F-06）与关键词检索（F-03 / F-08）。"""

from __future__ import annotations

import services


def _valid_form() -> dict:
    return {
        "title": "黑色钱包",
        "location": "图书馆三楼",
        "event_time": "2024-05-01 10:30",
        "description": "内有校园卡和少量现金",
        "contact": "13800000000",
        "type": "lost",
    }


# ---------------------------------------------------------------- 校验：合法


def test_valid_form_passes() -> None:
    valid, errors = services.validate_form(_valid_form())
    assert valid is True
    assert errors == []


def test_valid_form_found_type_passes() -> None:
    form = _valid_form()
    form["type"] = "found"
    valid, errors = services.validate_form(form)
    assert valid is True
    assert errors == []


# ---------------------------------------------------------------- 校验：必填项


def test_missing_required_fields_reported() -> None:
    valid, errors = services.validate_form({})
    assert valid is False
    assert len(errors) == len(services.REQUIRED_FIELDS)
    for field in services.REQUIRED_FIELDS:
        assert any(field in err for err in errors)


def test_blank_required_field_reported() -> None:
    form = _valid_form()
    form["title"] = "   "
    valid, errors = services.validate_form(form)
    assert valid is False
    assert any("title" in err for err in errors)


def test_none_form_rejected() -> None:
    valid, errors = services.validate_form(None)
    assert valid is False
    assert errors


# ---------------------------------------------------------------- 校验：时间格式


def test_invalid_event_time_slash_format() -> None:
    form = _valid_form()
    form["event_time"] = "2024/13/40"
    valid, errors = services.validate_form(form)
    assert valid is False
    assert any("event_time" in err for err in errors)


def test_invalid_event_time_nonexistent_date() -> None:
    form = _valid_form()
    form["event_time"] = "2024-13-40 10:00"
    valid, errors = services.validate_form(form)
    assert valid is False
    assert any("event_time" in err for err in errors)


def test_invalid_event_time_missing_minutes() -> None:
    form = _valid_form()
    form["event_time"] = "2024-05-01 10"
    valid, errors = services.validate_form(form)
    assert valid is False
    assert any("event_time" in err for err in errors)


# ---------------------------------------------------------------- 校验：类型


def test_invalid_type_rejected() -> None:
    form = _valid_form()
    form["type"] = "other"
    valid, errors = services.validate_form(form)
    assert valid is False
    assert any("type" in err for err in errors)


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
    result = services.search_items(_items(), "blue")
    assert [item["id"] for item in result] == [2]


def test_search_matches_description_and_location() -> None:
    by_desc = services.search_items(_items(), "校园卡")
    assert [item["id"] for item in by_desc] == [1]

    by_location = services.search_items(_items(), "食堂")
    assert [item["id"] for item in by_location] == [3]


def test_search_multi_keyword_and() -> None:
    result = services.search_items(_items(), "BLUE gate")
    assert [item["id"] for item in result] == [2]

    # 两个关键词分别命中不同条目时不应返回任何结果
    assert services.search_items(_items(), "钱包 食堂") == []


def test_search_empty_keyword_returns_all() -> None:
    items = _items()
    assert len(services.search_items(items, "")) == len(items)
    assert len(services.search_items(items, "   ")) == len(items)
    assert len(services.search_items(items, None)) == len(items)


def test_search_no_match_returns_empty_list() -> None:
    result = services.search_items(_items(), "不存在的关键词")
    assert result == []
    assert isinstance(result, list)


def test_search_results_sorted_by_created_at_desc() -> None:
    result = services.search_items(_items(), "")
    created = [item["created_at"] for item in result]
    assert created == sorted(created, reverse=True)
    assert [item["id"] for item in result] == [2, 3, 1]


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
    result = services.search_items(items, "钥匙")
    assert [item["id"] for item in result] == [11, 10]
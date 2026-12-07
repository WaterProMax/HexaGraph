"""表单校验与关键词检索 / 倒序排序的增量增强模块（W2-01）。

本模块在 ``services.py`` 的基础上提供**独立、无副作用**的增量能力，
不修改 ``services.py`` 与 ``store.py``：

- ``validate_item_form(form)``：校验发布表单，返回字段级错误列表。
- ``search_items(items, keyword)``：大小写不敏感子串匹配，多关键词 AND，
  空关键词返回全部。
- ``sort_by_created_at(items)``：按 ``created_at`` 倒序排列。

设计要点：
- 所有函数均为纯函数，不修改入参（返回新列表）。
- 错误以 ``{"field": ..., "message": ...}`` 的字段级结构返回，便于前端定位。
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Iterable, Mapping, Sequence

__all__ = [
    "REQUIRED_FIELDS",
    "ALLOWED_TYPES",
    "EVENT_TIME_FORMAT",
    "validate_item_form",
    "search_items",
    "sort_by_created_at",
]

#: 必填字段（顺序即错误顺序）
REQUIRED_FIELDS: tuple[str, ...] = (
    "title",
    "location",
    "event_time",
    "description",
    "contact",
    "type",
)

#: 允许的物品类型
ALLOWED_TYPES: tuple[str, ...] = ("lost", "found")

#: event_time 的严格格式说明
EVENT_TIME_FORMAT = "YYYY-MM-DD HH:MM"

# 严格匹配 YYYY-MM-DD HH:MM（两位月/日/时/分，单个空格分隔）
_EVENT_TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")

#: 字段中文名，用于错误提示
_FIELD_LABELS: dict[str, str] = {
    "title": "标题",
    "location": "地点",
    "event_time": "时间",
    "description": "描述",
    "contact": "联系方式",
    "type": "类型",
}


def _is_blank(value: Any) -> bool:
    """判断值是否为空（None、空白字符串或仅含空白的字符串）。"""
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    return False


def _parse_event_time(value: str) -> datetime | None:
    """按严格格式解析 event_time，非法时返回 None。"""
    if not _EVENT_TIME_RE.match(value):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M")
    except ValueError:
        return None


def _error(field: str, message: str) -> dict[str, str]:
    """构造字段级错误对象。"""
    return {"field": field, "message": message}


def validate_item_form(form: Mapping[str, Any] | None) -> list[dict[str, str]]:
    """校验发布表单，返回字段级错误列表（空列表表示校验通过）。

    校验规则：
    1. 必填项 ``title/location/event_time/description/contact/type`` 不能缺失或空白；
    2. ``event_time`` 必须符合 ``YYYY-MM-DD HH:MM`` 且为真实日期时间
       （如 ``2024/13/40``、``2024-13-40 10:00`` 均非法）；
    3. ``type`` 只能是 ``lost`` 或 ``found``。

    参数:
        form: 表单字典，可能缺少字段或为 ``None``。

    返回:
        错误列表，每项形如 ``{"field": "title", "message": "..."}``。
    """
    errors: list[dict[str, str]] = []

    if form is None:
        form = {}
    if not isinstance(form, Mapping):
        return [_error("form", "表单格式不正确")]

    # 1. 必填项非空
    for field in REQUIRED_FIELDS:
        if _is_blank(form.get(field)):
            label = _FIELD_LABELS.get(field, field)
            errors.append(_error(field, f"{label}（{field}）不能为空"))

    # 2. event_time 格式与真实性
    event_time = form.get("event_time")
    if not _is_blank(event_time):
        if not isinstance(event_time, str):
            errors.append(
                _error("event_time", f"时间（event_time）格式必须为 {EVENT_TIME_FORMAT}")
            )
        elif _parse_event_time(event_time) is None:
            errors.append(
                _error(
                    "event_time",
                    f"时间（event_time）格式必须为 {EVENT_TIME_FORMAT} 且为真实日期时间",
                )
            )

    # 3. type 取值
    item_type = form.get("type")
    if not _is_blank(item_type):
        if not isinstance(item_type, str) or item_type not in ALLOWED_TYPES:
            errors.append(_error("type", "类型（type）只能是 lost 或 found"))

    return errors


def _created_at_key(item: Mapping[str, Any]) -> str:
    """取 created_at 作为排序键（字符串形式，缺失视为空串）。"""
    value = item.get("created_at")
    if value is None:
        return ""
    return str(value)


def _match_item(item: Mapping[str, Any], keywords: Sequence[str]) -> bool:
    """判断条目是否命中全部关键词（AND，关键词已小写化）。"""
    haystack_parts = [
        str(item.get("title") or ""),
        str(item.get("description") or ""),
        str(item.get("location") or ""),
    ]
    haystack = "\n".join(haystack_parts).lower()
    return all(kw in haystack for kw in keywords)


def search_items(
    items: Iterable[Mapping[str, Any]] | None,
    keyword: str | None,
) -> list[Mapping[str, Any]]:
    """按关键词检索物品。

    - 对 ``title`` / ``description`` / ``location`` 做不区分大小写的子串匹配；
    - 空格分隔的多个关键词须全部命中（AND）；
    - 空关键词（``None`` / ``""`` / 仅空白）返回全部条目；
    - 结果按 ``created_at`` 倒序排列。

    参数:
        items: 物品字典的可迭代对象，可为 ``None``。
        keyword: 检索关键词，可为 ``None``。

    返回:
        匹配到的物品列表（新列表，元素为原对象）。
    """
    item_list = list(items or [])

    raw = "" if keyword is None else str(keyword)
    keywords = [kw.lower() for kw in raw.split() if kw]

    if keywords:
        matched = [item for item in item_list if _match_item(item, keywords)]
    else:
        matched = list(item_list)

    return sort_by_created_at(matched)


def sort_by_created_at(
    items: Iterable[Mapping[str, Any]] | None,
) -> list[Mapping[str, Any]]:
    """按 ``created_at`` 倒序（最新在前）返回新列表，不修改入参。

    参数:
        items: 物品字典的可迭代对象，可为 ``None``。

    返回:
        排序后的新列表（元素为原对象）。
    """
    item_list = list(items or [])
    # 稳定排序：created_at 倒序
    item_list.sort(key=_created_at_key, reverse=True)
    return item_list
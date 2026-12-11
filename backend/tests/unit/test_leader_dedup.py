from __future__ import annotations

from app.discussion import driver

SPEC = """## 功能列表

- F-01 查看空位：学生可选择教学楼和楼层查看空位。来源：方案 A 的 F-01。
- F-02 学生查看自习室座位状态：学生可查看当前座位状态。来源：方案 Leader 的 F-01。
- F-03 用户查看空位：用户可查看空位。来源：方案 Bob 的 F-01。
- F-04 上报空位：学生可上报空位。来源：方案 A 的 F-02。
- F-05 座位详情查看：学生可查看某个座位的详情。来源：方案 Bob 的 F-05。

## 本版不做

不做跨校区。
"""


def test_duplicate_feature_groups_collapse_same_function() -> None:
    groups = driver._duplicate_feature_groups(SPEC)
    assert len(groups) == 1
    codes = {entry["code"] for entry in groups[0]["entries"]}
    assert codes == {"F-01", "F-02", "F-03"}


def test_feature_entries_ignore_other_sections() -> None:
    entries = driver._feature_entries(SPEC)
    assert [entry["code"] for entry in entries] == [
        "F-01",
        "F-02",
        "F-03",
        "F-04",
        "F-05",
    ]


def test_distinct_functions_are_not_collapsed() -> None:
    groups = driver._duplicate_feature_groups(SPEC)
    grouped = {entry["code"] for group in groups for entry in group["entries"]}
    assert "F-04" not in grouped
    assert "F-05" not in grouped


def test_dedup_hint_lists_codes_and_titles() -> None:
    groups = driver._duplicate_feature_groups(SPEC)
    hint = driver._leader_dedup_hint(groups)
    assert "F-01" in hint and "F-02" in hint and "F-03" in hint
    assert "来源合并" in hint


FALSE_POSITIVE_SPEC = """## 功能列表

- F-01 核对上报：管理员核对上报内容。来源：方案 A 的 F-03。
- F-02 异常上报处理：系统处理异常上报。来源：方案 A 的 F-05。
- F-03 限制重复上报：限制重复上报同一座位。来源：方案 A 的 F-06。
- F-04 控制上报频率：控制学生上报频率。来源：方案 B 的 F-06。
- F-05 用户登录与权限控制：用户登录并控制权限。来源：方案 A 的 F-07。

## 本版不做
不做跨校区。
"""


def test_actions_with_overlapping_words_are_not_false_positive() -> None:
    groups = driver._duplicate_feature_groups(FALSE_POSITIVE_SPEC)
    assert len(groups) == 1
    assert {entry["code"] for entry in groups[0]["entries"]} == {"F-03", "F-04"}
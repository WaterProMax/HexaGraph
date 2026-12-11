"""Role defaults and dimension coverage for multi-bot discussions.

A bot's review responsibility is data, not prompt folklore: the optional
``primary_dimension`` field wins, otherwise the role template supplies the
default.  The grouping step freezes the resolved values into the session's
``execution_snapshot`` so later bot edits cannot change a running discussion.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import get_args

from app.schemas.bot import BotInstance, PrimaryDimension

DIMENSIONS: tuple[PrimaryDimension, ...] = get_args(PrimaryDimension)
DIMENSION_LABELS: dict[str, str] = {
    "value": "用户价值",
    "feasibility": "可行性",
    "testability": "可测性",
    "clarity": "清晰度",
}
ROLE_DEFAULT_DIMENSION: dict[str, PrimaryDimension] = {
    "pm": "value",
    "backend": "feasibility",
    "coder": "feasibility",
    "qa": "testability",
    "leader": "clarity",
}
FALLBACK_DIMENSION: PrimaryDimension = "clarity"

ROLE_RESPONSIBILITY: dict[str, str] = {
    "value": (
        "主责用户价值：聚焦核心痛点、目标用户与优先级；"
        "功能超过 10 条时必须说明为什么不能拆到二期；"
        "「本版不做」列出最容易混淆的范围边界。"
    ),
    "feasibility": (
        "主责可行性：凡涉及写入、竞争、外部依赖或离线场景，"
        "必须给出一致性、并发、幂等与降级边界；"
        "纯静态或不适用的功能明确写“不适用及原因”。"
    ),
    "testability": (
        "主责可测性：核心功能覆盖正常路径与关键失败/边界路径；"
        "每条验收标准都必须可观察判定，并绑定功能编号或具体条件。"
    ),
    "clarity": (
        "主责清晰度：红线对齐、术语一致、编号连续，"
        "确保冲突已关闭或被明确记录为待定。"
    ),
}


@dataclass(frozen=True)
class DimensionCoverageReport:
    covered: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    duplicated: dict[str, list[str]] = field(default_factory=dict)

    @property
    def duplicates(self) -> list[str]:
        return [
            dimension for dimension, names in self.duplicated.items() if len(names) > 1
        ]


def resolve_primary_dimension(bot: BotInstance) -> PrimaryDimension:
    if bot.primary_dimension in DIMENSIONS:
        return bot.primary_dimension  # type: ignore[return-value]
    return ROLE_DEFAULT_DIMENSION.get(bot.role_template, FALLBACK_DIMENSION)


def check_dimension_coverage(
    reviewers: list[BotInstance],
) -> DimensionCoverageReport:
    """Covered/missing/duplicated dimensions among the reviewing bots."""
    by_dimension: dict[str, list[str]] = {}
    for bot in reviewers:
        dimension = resolve_primary_dimension(bot)
        by_dimension.setdefault(dimension, []).append(bot.display_name or bot.bot_id)
    covered = [dimension for dimension in DIMENSIONS if dimension in by_dimension]
    missing = [dimension for dimension in DIMENSIONS if dimension not in by_dimension]
    duplicated = {
        dimension: names
        for dimension, names in by_dimension.items()
        if len(names) > 1
    }
    return DimensionCoverageReport(
        covered=covered, missing=missing, duplicated=duplicated
    )


def role_responsibility(bot: BotInstance) -> str:
    dimension = resolve_primary_dimension(bot)
    return ROLE_RESPONSIBILITY[dimension]


def dimension_coverage_payload(
    report: DimensionCoverageReport,
) -> dict[str, object]:
    return {
        "covered": report.covered,
        "missing": report.missing,
        "duplicated": report.duplicated,
        "labels": {dimension: DIMENSION_LABELS[dimension] for dimension in DIMENSIONS},
        "fallback": "缺失维度回退为全体评委均值，不重复加权任何单一角色。",
    }


__all__ = [
    "DIMENSIONS",
    "DIMENSION_LABELS",
    "FALLBACK_DIMENSION",
    "ROLE_DEFAULT_DIMENSION",
    "DimensionCoverageReport",
    "check_dimension_coverage",
    "dimension_coverage_payload",
    "resolve_primary_dimension",
    "role_responsibility",
]
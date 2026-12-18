"""Independent post-synthesis review with deterministic arbitration.

Reviewers may only block the Leader's final specification through four
structured categories.  Anything outside that contract (free-form wording,
missing target, unknown category) is deterministically demoted to a
non-blocking note, so an opinionated reviewer cannot ping-pong the Leader
forever.

Two reviewers are arbitrated together: both must block, or a single block must
hit a high-risk category.  A single non-high-risk block becomes a high-priority
note for the human.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

from app.discussion.role_profiles import resolve_primary_dimension
from app.schemas.bot import BotInstance

PostReviewCategory = Literal[
    "missing_user_decision",
    "ungrounded_scope_change",
    "internal_contradiction",
    "untestable_or_infeasible",
]

VALID_CATEGORIES: tuple[str, ...] = (
    "missing_user_decision",
    "ungrounded_scope_change",
    "internal_contradiction",
    "untestable_or_infeasible",
)
HIGH_RISK_CATEGORIES = frozenset(
    {"missing_user_decision", "internal_contradiction"}
)
SECTION_TARGETS = (
    "概述",
    "功能列表",
    "本版不做",
    "验收标准",
    "非功能需求",
    "还没定的问题",
)
_FEATURE_TARGET = re.compile(r"^F-\d{2,}$")
_PREFERRED_DIMENSIONS = ("testability", "feasibility")


class BlockingIssue(BaseModel):
    category: PostReviewCategory
    target: str
    reason: str


class NormalizedVerdict(BaseModel):
    reviewer_bot_id: str
    approved: bool = True
    blocking_issues: list[BlockingIssue] = Field(default_factory=list)
    non_blocking_notes: list[str] = Field(default_factory=list)
    dimension_verdicts: dict[str, str] = Field(default_factory=dict)
    summary: str = ""
    boundary_version: int | None = None
    condition_results: list[dict] = Field(default_factory=list)
    boundary_challenges: list[dict] = Field(default_factory=list)


class ArbitrationResult(BaseModel):
    blocked: bool
    issues: list[BlockingIssue] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    verdicts: list[NormalizedVerdict] = Field(default_factory=list)
    high_priority_notes: list[str] = Field(default_factory=list)
    summary: str = ""


def _valid_target(target: object) -> bool:
    text = str(target or "").strip()
    return bool(_FEATURE_TARGET.match(text) or text in SECTION_TARGETS)


def _optional_int(value: object) -> int | None:
    """Real models often quote numeric ids; do not silently drop the binding."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def normalize_verdict(
    payload: object, reviewer_bot_id: str
) -> NormalizedVerdict:
    """Coerce one reviewer's JSON into the contract, demoting invalid blocks."""
    data = payload if isinstance(payload, dict) else {}
    notes: list[str] = []
    valid_issues: list[BlockingIssue] = []
    raw_issues = data.get("blocking_issues")
    if raw_issues is not None and not isinstance(raw_issues, list):
        notes.append("blocking_issues 不是数组，已降级为提示。")
        raw_issues = []
    for raw in raw_issues or []:
        if not isinstance(raw, dict):
            notes.append(f"非法阻塞项已降级：{raw!r}")
            continue
        category = str(raw.get("category") or "").strip()
        target = str(raw.get("target") or "").strip()
        reason = str(raw.get("reason") or "").strip()
        if category not in VALID_CATEGORIES:
            notes.append(
                f"非法 category「{category or '缺失'}」已降级：{reason or target or '无说明'}"
            )
            continue
        if not _valid_target(target):
            notes.append(
                f"缺少合法 target（F-xx 或章节名）已降级：{category} / {reason or '无说明'}"
            )
            continue
        valid_issues.append(
            BlockingIssue(
                category=category,  # type: ignore[arg-type]
                target=target,
                reason=reason or "未提供理由",
            )
        )
    raw_notes = data.get("non_blocking_notes")
    if isinstance(raw_notes, list):
        notes.extend(str(item) for item in raw_notes if str(item).strip())
    verdicts = data.get("dimension_verdicts")
    dimension_verdicts = (
        {str(key): str(value) for key, value in verdicts.items()}
        if isinstance(verdicts, dict)
        else {}
    )
    approved = data.get("approved") if isinstance(data.get("approved"), bool) else False
    summary = str(data.get("summary") or "").strip()
    if not approved and not valid_issues:
        notes.append("评委判未通过，但没有合法阻塞项；已按非阻塞提示处理。")
    return NormalizedVerdict(
        reviewer_bot_id=reviewer_bot_id,
        approved=approved,
        blocking_issues=valid_issues,
        non_blocking_notes=notes,
        dimension_verdicts=dimension_verdicts,
        summary=summary,
        boundary_version=_optional_int(data.get("boundary_version")),
        condition_results=data.get("condition_results") if isinstance(data.get("condition_results"), list) else [],
        boundary_challenges=data.get("boundary_challenges") if isinstance(data.get("boundary_challenges"), list) else [],
    )


def select_reviewers(
    bots: list[BotInstance],
    *,
    leader_bot_id: str,
    proposer_bot_ids: list[str],
    limit: int = 2,
) -> list[BotInstance]:
    """Prefer qa/testability then backend/coder/feasibility reviewers."""
    candidates = [
        bot
        for bot in bots
        if bot.bot_id != leader_bot_id
        and bot.bot_id in proposer_bot_ids
        and bot.status == "active"
        and bot.role_template in {"pm", "qa", "backend", "coder"}
    ]

    def rank(bot: BotInstance) -> tuple[int, str]:
        dimension = resolve_primary_dimension(bot)
        if dimension in _PREFERRED_DIMENSIONS:
            return (_PREFERRED_DIMENSIONS.index(dimension), bot.bot_id)
        return (len(_PREFERRED_DIMENSIONS), bot.bot_id)

    return sorted(candidates, key=rank)[: max(0, limit)]


def arbitrate(verdicts: list[NormalizedVerdict]) -> ArbitrationResult:
    """Deterministic 1-vs-2 reviewer arbitration."""
    blocking = [verdict for verdict in verdicts if verdict.blocking_issues]
    notes = [note for verdict in verdicts for note in verdict.non_blocking_notes]
    high_priority: list[str] = []
    if not blocking:
        return ArbitrationResult(
            blocked=False,
            notes=notes,
            verdicts=verdicts,
            summary="终稿独立评审未提出有效阻塞项。",
        )
    if len(blocking) >= 2:
        issues = [issue for verdict in blocking for issue in verdict.blocking_issues]
        return ArbitrationResult(
            blocked=True,
            issues=issues,
            notes=notes,
            verdicts=verdicts,
            summary="两名评委均判定阻塞，退回 Leader 重新综合。",
        )
    # Exactly one blocking verdict.  With only one valid reviewer this is
    # authoritative; with two reviewers only high-risk categories block.
    issues = list(blocking[0].blocking_issues)
    if len(verdicts) <= 1:
        return ArbitrationResult(
            blocked=True,
            issues=issues,
            notes=notes,
            verdicts=verdicts,
            summary="唯一评委判定阻塞，退回 Leader 重新综合。",
        )
    if any(issue.category in HIGH_RISK_CATEGORIES for issue in issues):
        return ArbitrationResult(
            blocked=True,
            issues=issues,
            notes=notes,
            verdicts=verdicts,
            summary="单票命中高危类别，退回 Leader 重新综合。",
        )
    for issue in issues:
        high_priority.append(
            f"高优提示（单票非高危，已交人类确认）：{issue.category} / {issue.target} / {issue.reason}"
        )
    return ArbitrationResult(
        blocked=False,
        issues=[],
        notes=notes,
        verdicts=verdicts,
        high_priority_notes=high_priority,
        summary="单票非高危阻塞已转为高优提示，交人类确认。",
    )


def post_review_payload(result: ArbitrationResult) -> list[dict]:
    """Persist verdicts in their *effective* form.

    A single non-high-risk block with two reviewers is demoted by arbitration.
    The UI must not re-block on the raw verdict, so move those issues into the
    non-blocking notes exactly once here, at the serialization boundary.
    """
    payload: list[dict] = []
    for verdict in result.verdicts:
        data = verdict.model_dump()
        if not result.blocked and data["blocking_issues"]:
            for issue in data["blocking_issues"]:
                data["non_blocking_notes"].append(
                    "高优提示（单票非高危，已交人类确认）："
                    f"{issue['category']} / {issue['target']} / {issue['reason']}"
                )
            data["blocking_issues"] = []
        payload.append(data)
    return payload


def format_blocking_feedback(result: ArbitrationResult) -> str:
    lines = [
        f"- [{issue.category} / {issue.target}] {issue.reason}"
        for issue in result.issues
    ]
    if not lines:
        return ""
    return (
        "终稿独立评审发现以下阻塞问题，必须逐条修复后重新输出完整规格：\n"
        + "\n".join(lines)
        + "\n修复要求：属于用户已裁决口径的必须落到对应功能与验收；"
        "不得删除已达成共识的功能；不得引入提案外的新功能；"
        "功能、验收与非功能需求之间不得自相矛盾；主责维度不得不可行或不可判定。"
        "重新输出完整需求规格 Markdown，并在最后附上 JSON 自查块。"
    )


__all__ = [
    "ArbitrationResult",
    "BlockingIssue",
    "HIGH_RISK_CATEGORIES",
    "NormalizedVerdict",
    "PostReviewCategory",
    "SECTION_TARGETS",
    "VALID_CATEGORIES",
    "arbitrate",
    "format_blocking_feedback",
    "normalize_verdict",
    "post_review_payload",
    "select_reviewers",
]
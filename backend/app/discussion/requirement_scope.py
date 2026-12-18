"""Versioned requirement scope and deterministic completion checks.

The clarification model proposes structure; this module owns validation,
immutable minimum conditions, evidence references and completion status.  No
score is consulted here, and an empty/missing evidence set can never pass.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from pydantic import ValidationError

from app.discussion.models import (
    BoundaryChallenge,
    CompletionCondition,
    ConditionResult,
    DiscussionSession,
    RequirementScope,
    RequirementScopeItem,
    ReviewBallot,
    ScopeChangeSummary,
    ScopeHistoryEntry,
    ScopeResolution,
    ScopeSource,
    ScopeSupplement,
)

CLARIFICATION_PROMPT_VERSION = 3

_RESOLVED_DISPOSITIONS = {"answered", "resolved", "accepted"}

# Interrogative/filler characters are not evidence that a user answer addresses
# a question.  Domain characters (退款/手机号/授权/失效/邮箱/学校/...) remain.
_ANSWER_STOP_CHARS = set(
    "的了吗呢吧啊是在有和与及或就都也还又很更最这那些个不没可可以先再中上下里外对为以于之其而且但并等把被让给向从到由将能会要需要应该必须是否如何什么怎样多少几时侯后前内"
)
_ANSWER_STOP_PHRASES = (
    "已确认",
    "仍然缺少",
    "缺少的一点",
    "确认的前提",
    "是否允许",
    "是否可以",
    "能否",
    "是否",
    "如何",
    "什么",
    "怎样",
    "哪些",
    "需要",
    "应该",
    "可以",
    "必须",
    "允许",
    "仍然",
    "还有",
    "以及",
    "或者",
    "还是",
    "这个",
    "那个",
    "一点",
    "前提",
)
_CLAUSE_SPLIT = re.compile(r"[，,；;。！!？?\n]+")
_MEANINGFUL = re.compile(r"[A-Za-z0-9]+|[\u4e00-\u9fff]+")


def _answer_units(text: str) -> list[str]:
    units: list[str] = []
    for part in _CLAUSE_SPLIT.split(str(text or "")):
        cleaned = part.strip()
        if cleaned:
            units.append(cleaned)
    return units


def _content_chars(text: str) -> set[str]:
    cleaned = str(text or "")
    for phrase in _ANSWER_STOP_PHRASES:
        cleaned = cleaned.replace(phrase, "")
    chars: set[str] = set()
    for match in _MEANINGFUL.finditer(cleaned):
        token = match.group(0)
        if token.isascii():
            if len(token) >= 2:
                chars.update(token.lower())
        else:
            chars.update(ch for ch in token if ch not in _ANSWER_STOP_CHARS)
    return chars


def _content_tokens(text: str) -> set[str]:
    cleaned = str(text or "")
    for phrase in _ANSWER_STOP_PHRASES:
        cleaned = cleaned.replace(phrase, "")
    tokens: set[str] = set()
    for match in _MEANINGFUL.finditer(cleaned):
        token = match.group(0)
        if token.isascii():
            if len(token) >= 2:
                tokens.add(token.lower())
            continue
        filtered = "".join(ch for ch in token if ch not in _ANSWER_STOP_CHARS)
        for index in range(len(filtered) - 1):
            tokens.add(filtered[index : index + 2])
    return tokens


def _uncovered_question_parts(question: str, excerpt: str) -> list[str]:
    """Return question clauses with no lexical anchor in the user's excerpt.

    This is deliberately conservative: source existence alone does not prove
    that a supplement answers a question.  The model must still point to the
    question explicitly, and reviewers check semantic contradictions.  A
    clause with no shared content character/token stays unresolved.
    """
    excerpt_tokens = _content_tokens(excerpt)
    excerpt_chars = _content_chars(excerpt)
    missing: list[str] = []
    for unit in _answer_units(question):
        unit_tokens = _content_tokens(unit)
        unit_chars = _content_chars(unit)
        if not unit_tokens and not unit_chars:
            continue
        token_ratio = (
            len(unit_tokens & excerpt_tokens) / len(unit_tokens) if unit_tokens else 0.0
        )
        char_ratio = (
            len(unit_chars & excerpt_chars) / len(unit_chars) if unit_chars else 0.0
        )
        # A single shared topic word (for example "预约") is not enough to
        # prove that the supplement answered a different question.
        if token_ratio >= 0.3 or char_ratio >= 0.3:
            continue
        missing.append(unit)
    return missing


def _source_text(
    source_type: str,
    source_id: str,
    *,
    original: str,
    original_message_id: str,
    supplements: list[ScopeSupplement],
) -> tuple[str | None, ScopeSource | None]:
    source_type = source_type.strip()
    source_id = source_id.strip()
    if source_type == "user_original":
        if source_id in {"original_requirement", "requirement"}:
            source_id = original_message_id
        if source_id != original_message_id:
            return None, None
        return original, ScopeSource(
            source_type=source_type, source_id=source_id, excerpt=""
        )
    if source_type in {"user_supplement", "user_edit"}:
        supplement = next(
            (item for item in supplements if item.supplement_id == source_id), None
        )
        if supplement is None:
            return None, None
        return supplement.text, ScopeSource(
            source_type=source_type, source_id=source_id, excerpt=""
        )
    return None, None


def _validate_resolution(
    *,
    item_id: str,
    item_text: str,
    raw: Any,
    version: int,
    original: str,
    original_message_id: str,
    supplements: list[ScopeSupplement],
) -> ScopeResolution | None:
    if not isinstance(raw, dict):
        return None
    question_item_id = str(raw.get("question_item_id") or "").strip()
    if question_item_id != item_id:
        return None
    raw_source = raw.get("source")
    if not isinstance(raw_source, dict):
        return None
    source_type = str(raw_source.get("source_type") or "").strip()
    if source_type not in {"user_original", "user_supplement", "user_edit"}:
        return None
    source_id = str(raw_source.get("source_id") or "").strip()
    excerpt = str(raw_source.get("excerpt") or "").strip()
    if not excerpt:
        return None
    text, base_source = _source_text(
        source_type,
        source_id,
        original=original,
        original_message_id=original_message_id,
        supplements=supplements,
    )
    if text is None or base_source is None or excerpt not in text:
        return None
    resolved_content = str(raw.get("resolved_content") or "").strip()
    if not resolved_content:
        return None
    status = str(raw.get("answer_status") or "complete").strip().lower()
    if status not in {"complete", "partial"}:
        return None
    remaining = str(raw.get("remaining_question") or "").strip()
    missing = _uncovered_question_parts(item_text, excerpt)
    content_units = [
        unit
        for unit in _answer_units(item_text)
        if _content_tokens(unit) or _content_chars(unit)
    ]
    if content_units and len(missing) >= len(content_units):
        # The quote exists but addresses none of the question's parts.
        return None
    if status == "complete" and missing:
        # A quote that exists but only answers part of a compound question must
        # not close the remaining part.
        status = "partial"
        remaining = remaining or "；".join(missing)
    if status == "partial" and not remaining:
        remaining = "；".join(missing) or "仍有未确认部分"
    return ScopeResolution(
        question_item_id=item_id,
        source=base_source.model_copy(update={"excerpt": excerpt}),
        resolved_content=resolved_content,
        answer_status=status,  # type: ignore[arg-type]
        remaining_question=remaining if status == "partial" else "",
        resolved_in_version=version,
    )


def _resolution_is_verified(
    scope: RequirementScope, item: RequirementScopeItem
) -> bool:
    if item.kind != "Q" or item.resolution is None:
        return False
    resolution = item.resolution
    if resolution.answer_status != "complete":
        return False
    if resolution.question_item_id != item.item_id:
        return False
    if not resolution.resolved_content.strip():
        return False
    source = resolution.source
    if source.source_type not in {"user_original", "user_supplement", "user_edit"}:
        return False
    text, base_source = _source_text(
        source.source_type,
        source.source_id,
        original=scope.original_requirement,
        original_message_id=scope.original_message_id,
        supplements=scope.supplements,
    )
    if text is None or base_source is None:
        return False
    excerpt = source.excerpt.strip()
    if not excerpt or excerpt not in text:
        return False
    if _uncovered_question_parts(item.text, excerpt):
        return False
    if resolution.resolved_in_version is None or resolution.resolved_in_version > scope.version:
        return False
    return True


def scope_safety_issues(scope: RequirementScope | None) -> list[str]:
    """Detect old or malformed active scopes that can no longer fail closed."""
    if scope is None:
        return []
    issues: list[str] = []
    items = {item.item_id: item for item in scope.items}
    conditions_by_id: dict[str, list[CompletionCondition]] = {}
    for condition in scope.conditions:
        conditions_by_id.setdefault(condition.condition_id, []).append(condition)
    for item in scope.items:
        if item.kind in {"R", "X"}:
            if not item.blocking:
                issues.append(f"{item.item_id} 是用户明确要求或排除项，却被降级为非阻塞")
            required_id = f"C-{item.item_id}"
            matching = conditions_by_id.get(required_id, [])
            if len(matching) != 1:
                issues.append(f"{item.item_id} 缺少唯一的最低完成条件 {required_id}")
            else:
                condition = matching[0]
                if (
                    condition.item_id != item.item_id
                    or not condition.minimum_required
                    or not condition.blocking
                    or condition.stage != "round"
                ):
                    issues.append(f"{item.item_id} 的最低完成条件被降级或改写")
            if item.disposition in _RESOLVED_DISPOSITIONS:
                # Allowed only while still enforced (blocking above); an old
                # answered/resolved mark must never silently skip the item.
                if not required_id:
                    issues.append(f"{item.item_id} 缺少强制完成条件")
        elif item.kind == "Q":
            if item.disposition in _RESOLVED_DISPOSITIONS:
                if not _resolution_is_verified(scope, item):
                    issues.append(
                        f"已答问题 {item.item_id} 缺少可核验的用户依据，需重新澄清并采用新版本"
                    )
            elif item.resolution is not None and item.resolution.answer_status == "complete":
                if not _resolution_is_verified(scope, item):
                    issues.append(f"问题 {item.item_id} 的回答依据失效")
    # R/X conditions must not be replaced by an extra condition with the same
    # item but no minimum marker; duplicate minimum IDs are caught above.
    for condition in scope.conditions:
        item = items.get(condition.item_id)
        if item is None:
            issues.append(f"完成条件 {condition.condition_id} 指向不存在的条目")
    return list(dict.fromkeys(issues))


def _check_polarity_semantics(kind: str, text: str, excerpt: str) -> None:
    if not excerpt:
        return
    if any(marker in excerpt for marker in ("不强制", "不要求", "无需")):
        if "不强制" not in text and "不要求" not in text and "无需" not in text and "不是必须" not in text:
            if kind == "X" and any(
                marker in text for marker in ("禁止", "不允许", "不得", "不可", "不能", "严禁")
            ):
                raise ValueError(
                    "user wording is non-mandatory, not a prohibition; cannot turn it into an exclusion"
                )
            if kind == "R" and any(
                marker in text for marker in ("必须", "强制使用", "强制要求", "强制填写")
            ):
                raise ValueError(
                    "user wording is non-mandatory; cannot turn it into a mandatory requirement"
                )


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def requirement_text(record: DiscussionSession) -> str:
    if record.requirement_text:
        return record.requirement_text.strip()
    return ""


def initial_scope(record: DiscussionSession) -> RequirementScope:
    return RequirementScope(
        version=0,
        status="pending",
        original_requirement=requirement_text(record),
        original_message_id="original",
        created_at=utc_now(),
    )


def current_scope(record: DiscussionSession) -> RequirementScope | None:
    return record.requirement_scope


def adopted_scope(record: DiscussionSession) -> RequirementScope | None:
    version = record.adopted_scope_version
    if version is None:
        return None
    for scope in record.scope_versions:
        if scope.version == version:
            return scope
    if record.requirement_scope and record.requirement_scope.version == version:
        return record.requirement_scope
    return None


def scope_version(record: DiscussionSession, version: int) -> RequirementScope | None:
    if record.requirement_scope and record.requirement_scope.version == version:
        return record.requirement_scope
    return next((item for item in record.scope_versions if item.version == version), None)


def is_bounded(record: DiscussionSession) -> bool:
    return int(getattr(record, "protocol_version", 1) or 1) >= 2


def assert_scope_adopted(record: DiscussionSession, *, latest: bool = True) -> None:
    """Raise ``ValueError`` with a stable API category when the gate is open."""
    if not is_bounded(record):
        return
    adopted = adopted_scope(record)
    if adopted is None or adopted.status != "adopted":
        raise ValueError("requirement_scope_not_adopted")
    if latest and (
        record.requirement_scope is None
        or record.requirement_scope.version != adopted.version
        or record.requirement_scope.status != "adopted"
    ):
        raise ValueError("requirement_scope_revision_not_adopted")
    if not adopted.items or not any(item.kind == "R" for item in adopted.items):
        raise ValueError("requirement_scope_empty")


def _source_for(
    raw: dict[str, Any],
    *,
    original: str,
    original_message_id: str,
    supplements: list[ScopeSupplement],
    kind: str,
) -> ScopeSource:
    source = ScopeSource.model_validate(raw)
    source_type = source.source_type.strip()
    source_id = source.source_id.strip()
    excerpt = source.excerpt.strip()
    if source_type == "user_original":
        if source_id in {"original_requirement", "requirement"}:
            source_id = original_message_id
        if source_id != original_message_id or not excerpt or excerpt not in original:
            raise ValueError("R/X source must quote the original requirement")
    elif source_type in {"user_supplement", "user_edit"}:
        supplement = next((item for item in supplements if item.supplement_id == source_id), None)
        if supplement is None or not excerpt or excerpt not in supplement.text:
            raise ValueError("R/X source must quote a persisted user supplement")
    elif source_type in {"model_inferred", "bot_challenge"}:
        if kind in {"R", "X"}:
            raise ValueError("model cannot invent a user requirement or exclusion")
        source_id = source_id or "clarifier"
    else:
        raise ValueError(f"unsupported scope source type: {source_type}")
    return source.model_copy(update={"source_type": source_type, "source_id": source_id, "excerpt": excerpt})


def _item_id(raw: Any, kind: str, used: set[str]) -> str:
    candidate = str(raw or "").strip()
    if candidate and candidate.startswith(f"{kind}-") and candidate not in used:
        used.add(candidate)
        return candidate
    index = 1
    while f"{kind}-{index:03d}" in used:
        index += 1
    candidate = f"{kind}-{index:03d}"
    used.add(candidate)
    return candidate


def normalize_scope(
    payload: dict[str, Any],
    *,
    previous: RequirementScope,
    supplements: list[ScopeSupplement],
    actor: str,
) -> RequirementScope:
    """Validate model output and restore fields the model is not allowed to own."""
    raw_items = payload.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise ValueError("clarification returned no requirement items")
    previous_by_id = {item.item_id: item for item in previous.items}
    original = previous.original_requirement
    version = previous.version + 1
    used_ids: set[str] = set()
    parsed: list[tuple[str, str, dict[str, Any]]] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            raise ValueError("scope item must be an object")
        kind = str(raw.get("kind") or "").strip().upper()
        if kind not in {"R", "X", "A", "Q"}:
            raise ValueError("scope item kind must be R, X, A or Q")
        item_id = _item_id(raw.get("item_id"), kind, used_ids)
        parsed.append((item_id, kind, raw))
    current_question_ids = {item_id for item_id, kind, _ in parsed if kind == "Q"}
    previous_question_ids = {
        item.item_id for item in previous.items if item.kind == "Q"
    }
    known_question_ids = previous_question_ids | current_question_ids
    items: list[RequirementScopeItem] = []
    for item_id, kind, raw in parsed:
        source_raw = raw.get("source")
        if not isinstance(source_raw, dict):
            raise ValueError(f"{item_id} has no verifiable source")
        source = _source_for(
            source_raw,
            original=original,
            original_message_id=previous.original_message_id,
            supplements=supplements,
            kind=kind,
        )
        text = str(raw.get("text") or "").strip()
        _check_polarity_semantics(kind, text, source.excerpt)
        old = previous_by_id.get(item_id)
        blocking = bool(raw.get("blocking", kind in {"R", "X", "Q"}))
        if kind in {"R", "X"}:
            # Accepted/answered/resolved labels and repeated conditions can
            # never downgrade an explicit user requirement or exclusion.
            blocking = True
        disposition = str(
            raw.get("disposition") or (old.disposition if old else "open")
        ).strip()
        if disposition not in {"open", "answered", "resolved", "accepted"}:
            disposition = "open"
        resolution: ScopeResolution | None = None
        if kind == "Q":
            resolution = _validate_resolution(
                item_id=item_id,
                item_text=text,
                raw=raw.get("resolution"),
                version=version,
                original=original,
                original_message_id=previous.original_message_id,
                supplements=supplements,
            )
            if (
                resolution is None
                and old is not None
                and old.kind == "Q"
                and old.text == text
                and old.resolution is not None
                and _resolution_is_verified(previous, old)
            ):
                resolution = old.resolution
            if resolution is not None and resolution.answer_status == "complete":
                disposition = (
                    disposition if disposition in _RESOLVED_DISPOSITIONS else "answered"
                )
                blocking = False
            else:
                if resolution is not None:
                    disposition = "open"
                elif disposition in _RESOLVED_DISPOSITIONS:
                    # The model claimed an answered/resolved question without
                    # verifiable user evidence.  Keep the question open; do
                    # not silently archive it and do not force non-blocking Qs
                    # to become blocking.
                    disposition = "open"
                if old is not None and "blocking" not in raw:
                    blocking = old.blocking
        resolves = [
            str(value).strip()
            for value in (raw.get("resolves_question_ids") or [])
            if str(value).strip()
        ]
        replaces = str(raw.get("replaces_item_id") or "").strip() or None
        item = RequirementScopeItem(
            item_id=item_id,
            kind=kind,
            text=text,
            source=source,
            blocking=blocking,
            blocking_reason=str(raw.get("blocking_reason") or "").strip(),
            disposition=disposition,
            resolution=resolution,
            resolves_question_ids=resolves,
            replaces_item_id=replaces,
            history=list(old.history) if old else [],
        )
        items.append(item)
    if not any(item.kind == "R" for item in items):
        raise ValueError("scope must retain at least one user requirement")
    known_item_ids = set(previous_by_id) | {item.item_id for item in items}
    for item in items:
        for question_id in item.resolves_question_ids:
            if question_id not in known_question_ids:
                raise ValueError(f"{item.item_id} resolves an unknown question")
        if item.replaces_item_id and item.replaces_item_id not in known_item_ids:
            raise ValueError(f"{item.item_id} replaces an unknown item")

    # A complete answer to a question is a business rule: when the clarifier
    # created an R/X from the same user supplement, link it back to the archived
    # question automatically so the source chain is explicit.
    complete_questions = [
        item
        for item in items
        if item.kind == "Q"
        and item.resolution is not None
        and item.resolution.answer_status == "complete"
    ]
    for question in complete_questions:
        resolution = question.resolution
        assert resolution is not None
        already = any(
            question.item_id in other.resolves_question_ids
            for other in items
            if other.kind in {"R", "X"}
        )
        if already:
            continue
        for other in items:
            if other.kind not in {"R", "X"}:
                continue
            if (
                other.source.source_type == resolution.source.source_type
                and other.source.source_id == resolution.source.source_id
            ):
                other.resolves_question_ids = [
                    *other.resolves_question_ids,
                    question.item_id,
                ]

    for index, item in enumerate(items):
        old = previous_by_id.get(item.item_id)
        if old and old.model_dump(exclude={"history"}) != item.model_dump(
            exclude={"history"}
        ):
            history = list(item.history)
            history.append(
                ScopeHistoryEntry(
                    version=version,
                    change=(
                        "replaced"
                        if item.replaces_item_id
                        else "modified"
                    ),
                    text=item.text,
                    disposition=item.disposition,
                    blocking=item.blocking,
                    actor=actor,
                )
            )
            items[index] = item.model_copy(update={"history": history})

    raw_conditions = payload.get("conditions") or []
    if not isinstance(raw_conditions, list):
        raise ValueError("conditions must be a list")
    condition_by_item: dict[str, CompletionCondition] = {}
    conditions: list[CompletionCondition] = []
    known_items = {item.item_id: item for item in items}
    for raw in raw_conditions:
        condition = CompletionCondition.model_validate(raw)
        if condition.item_id not in known_items or condition.condition_id in {c.condition_id for c in conditions}:
            raise ValueError("condition has an unknown item or duplicate id")
        if condition.item_id in condition_by_item:
            # Extra final-only checks are allowed; the per-item minimum remains
            # unique and is restored below.
            conditions.append(condition)
            continue
        condition_by_item[condition.item_id] = condition
        conditions.append(condition)

    for item in items:
        required_id = f"C-{item.item_id}"
        condition = condition_by_item.get(item.item_id)
        question = condition.question if condition else f"方案是否以可核验证据处理 {item.item_id}：{item.text}"
        evidence = condition.evidence_types if condition else ["proposal_section", "acceptance_criterion"]
        minimum = CompletionCondition(
            condition_id=required_id,
            item_id=item.item_id,
            question=question,
            evidence_types=evidence,
            minimum_required=True,
            blocking=True if item.kind in {"R", "X"} else item.blocking,
            stage="round",
        )
        conditions = [c for c in conditions if c.condition_id != required_id]
        conditions.append(minimum)

    normalized = RequirementScope(
        version=version,
        status="ready",
        original_requirement=original,
        original_message_id=previous.original_message_id,
        items=items,
        conditions=conditions,
        supplements=supplements,
        parent_version=previous.version if previous.version else None,
        prompt_version=CLARIFICATION_PROMPT_VERSION,
        created_by=actor,
        created_at=utc_now(),
        generation=previous.generation + 1,
    )
    normalized.change_summary = diff_scope(previous, normalized)
    safety = scope_safety_issues(normalized)
    if safety:
        raise ValueError("normalized scope failed safety check: " + "；".join(safety))
    return normalized


def diff_scope(previous: RequirementScope, current: RequirementScope) -> ScopeChangeSummary:
    old = {item.item_id: item for item in previous.items}
    new = {item.item_id: item for item in current.items}
    added = [item_id for item_id in new if item_id not in old]
    removed = [item_id for item_id in old if item_id not in new]
    changed = [
        item_id
        for item_id in new.keys() & old.keys()
        if new[item_id].model_dump(exclude={"history"}) != old[item_id].model_dump(exclude={"history"})
    ]
    unresolved = [
        item.item_id
        for item in current.items
        if item.kind in {"A", "Q"}
        and item.blocking
        and item.disposition not in {"resolved", "accepted", "answered"}
    ]
    return ScopeChangeSummary(added=added, removed=removed, changed=changed, unresolved=unresolved)


def scope_prompt_payload(record: DiscussionSession, *, adopted: bool = True) -> dict[str, Any]:
    scope = adopted_scope(record) if adopted else current_scope(record)
    if scope is None:
        return {}
    return {
        "original_requirement": scope.original_requirement,
        "original_message_id": scope.original_message_id,
        "supplements": [item.model_dump() for item in scope.supplements],
        "boundary_version": scope.version,
        "items": [item.model_dump() for item in scope.items],
        "completion_conditions": [condition.model_dump() for condition in scope.conditions],
    }


def repair_review_ballot(
    ballot: ReviewBallot,
    record: DiscussionSession,
    *,
    proposal_body: str,
) -> ReviewBallot:
    """Keep a real review vote while making missing/bad evidence conservative.

    A reviewer that omits one condition must not lose the whole ballot: the
    missing condition becomes ``insufficient`` and the score still counts.
    A ``pass`` with fake evidence is demoted to ``insufficient``.  A stale
    boundary version still raises because that vote belongs to another scope.
    """
    if not is_bounded(record):
        return ballot
    scope = adopted_scope(record)
    if scope is None:
        return ballot
    version = scope.version if ballot.boundary_version is None else ballot.boundary_version
    if version != scope.version:
        raise ValueError("boundary_version_mismatch")
    expected = {condition.condition_id for condition in scope.conditions}
    item_ids = {item.item_id for item in scope.items}
    results: list[ConditionResult] = []
    seen: set[str] = set()
    for result in ballot.condition_results:
        if result.condition_id not in expected or result.condition_id in seen:
            continue
        seen.add(result.condition_id)
        repaired = result
        if repaired.verdict == "pass" and not _result_is_valid(
            repaired, ballot.proposal_id, proposal_body
        ):
            repaired = repaired.model_copy(
                update={
                    "verdict": "insufficient",
                    "evidence": [],
                    "rationale": repaired.rationale.strip()
                    or "证据无法在本次评审的方案原文中定位，按证据不足处理。",
                }
            )
        elif repaired.verdict != "pass":
            evidence = [
                ref
                for ref in repaired.evidence
                if ref.artifact_kind == "proposal"
                and ref.artifact_id == ballot.proposal_id
                and (not ref.excerpt or ref.excerpt in proposal_body)
            ]
            repaired = repaired.model_copy(update={"evidence": evidence})
            if not repaired.rationale.strip():
                repaired = repaired.model_copy(
                    update={"rationale": "评审给出负面结论，但未提供具体理由。"}
                )
        results.append(repaired)
    for condition in scope.conditions:
        if condition.condition_id in seen:
            continue
        results.append(
            ConditionResult(
                condition_id=condition.condition_id,
                verdict="insufficient",
                evidence=[],
                rationale="评审未返回该完成条件的结论，按证据不足处理。",
            )
        )
    challenges = [
        challenge
        for challenge in ballot.boundary_challenges
        if challenge.item_id in item_ids
    ]
    return ballot.model_copy(
        update={
            "boundary_version": version,
            "condition_results": results,
            "boundary_challenges": challenges,
        }
    )


def validate_condition_results(
    ballot: ReviewBallot,
    record: DiscussionSession,
    *,
    proposal_body: str,
) -> None:
    scope = adopted_scope(record)
    if not is_bounded(record):
        return
    if scope is None or ballot.boundary_version != scope.version:
        raise ValueError("boundary_version_mismatch")
    expected = {condition.condition_id: condition for condition in scope.conditions}
    actual: dict[str, ConditionResult] = {}
    for result in ballot.condition_results:
        if result.condition_id not in expected or result.condition_id in actual:
            raise ValueError("unknown_or_duplicate_condition_result")
        actual[result.condition_id] = result
        if result.verdict in {"fail", "insufficient", "user_decision"} and not result.rationale.strip():
            raise ValueError("negative_condition_result_requires_rationale")
        for evidence in result.evidence:
            if evidence.artifact_kind != "proposal":
                raise ValueError("condition_evidence_must_be_proposal")
            if evidence.artifact_id != ballot.proposal_id:
                raise ValueError("condition_evidence_must_reference_reviewed_proposal")
            if evidence.excerpt and evidence.excerpt not in proposal_body:
                raise ValueError("condition_evidence_excerpt_not_in_proposal")
        if result.verdict == "pass" and not result.evidence:
            raise ValueError("pass_condition_requires_proposal_evidence")
        if result.verdict == "pass" and any(
            not evidence.excerpt.strip() for evidence in result.evidence
        ):
            raise ValueError("pass_condition_requires_nonempty_proposal_excerpt")
    if set(actual) != set(expected):
        raise ValueError("condition_results_incomplete")
    item_ids = {item.item_id for item in scope.items}
    if any(challenge.item_id not in item_ids for challenge in ballot.boundary_challenges):
        raise ValueError("boundary_challenge_unknown_item")


def _proposal_map(proposals: list[Any]) -> dict[str, str]:
    result: dict[str, str] = {}
    for proposal in proposals:
        if isinstance(proposal, dict):
            proposal_id = str(proposal.get("proposal_id") or "")
            body = str(proposal.get("body_md") or "")
        else:
            proposal_id = str(getattr(proposal, "proposal_id", ""))
            body = str(getattr(proposal, "body_md", ""))
        if proposal_id:
            result[proposal_id] = body
    return result


def build_requirement_report(
    record: DiscussionSession,
    ballots: list[ReviewBallot],
    proposals: list[Any],
    *,
    post_review_summary: list[dict[str, Any]] | None = None,
    final_body: str | None = None,
    post_review_blocked: bool = False,
    post_review_issues: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Aggregate structured evidence; scores are intentionally not an input."""
    scope = adopted_scope(record)
    if not is_bounded(record) or scope is None:
        return {"protocol_version": 1, "ready": True, "items": [], "user_decisions": []}
    scope_issues = scope_safety_issues(scope)
    proposal_bodies = _proposal_map(proposals)

    # Independent final reviewers use the same ConditionResult schema in JSON.
    final_results: dict[str, list[ConditionResult]] = {}
    challenges: list[BoundaryChallenge] = []
    for verdict in post_review_summary or []:
        if not isinstance(verdict, dict):
            continue
        try:
            verdict_version = int(verdict.get("boundary_version") or -1)
        except (TypeError, ValueError):
            continue
        if verdict_version != scope.version:
            continue
        for raw in verdict.get("condition_results") or []:
            try:
                result = ConditionResult.model_validate(raw)
            except ValidationError:
                continue
            if result.verdict == "pass":
                if not result.evidence or any(
                    ref.artifact_kind != "final_spec"
                    or ref.artifact_id not in {"final_spec", "decision_package"}
                    or not ref.excerpt
                    or ref.excerpt not in (final_body or "")
                    for ref in result.evidence
                ):
                    continue
            if result.verdict in {"fail", "insufficient", "user_decision"} and not result.rationale.strip():
                continue
            final_results.setdefault(result.condition_id, []).append(result)
        for raw in verdict.get("boundary_challenges") or []:
            try:
                challenges.append(BoundaryChallenge.model_validate(raw))
            except ValidationError:
                continue

    rows: list[dict[str, Any]] = []
    decisions: list[dict[str, Any]] = []
    items_by_id = {item.item_id: item for item in scope.items}

    def row_for_condition(condition: CompletionCondition, item: RequirementScopeItem) -> dict[str, Any]:
        results = final_results.get(condition.condition_id, []) if final_body is not None else []
        if final_body is None:
            results = [
                result
                for ballot in ballots
                if ballot.boundary_version == scope.version and ballot.proposal_id in proposal_bodies
                for result in ballot.condition_results
                if result.condition_id == condition.condition_id
                and _result_is_valid(result, ballot.proposal_id, proposal_bodies[ballot.proposal_id])
            ]
        status = "missing"
        evidence: list[dict[str, Any]] = []
        reasons: list[str] = []
        if results:
            evidence = [ref.model_dump() for result in results for ref in result.evidence]
            reasons = [result.rationale for result in results if result.rationale]
            verdicts = {result.verdict for result in results}
            if final_body is None:
                # Round reviews are independent observations of the same
                # proposal.  A valid pass is positive evidence; another
                # reviewer's ``insufficient`` (often a malformed/partial JSON
                # repair) is not a contradiction.  An explicit fail still wins.
                if "fail" in verdicts:
                    status = "fail"
                elif "user_decision" in verdicts:
                    status = "user_decision"
                elif "pass" in verdicts and evidence:
                    status = "pass"
                else:
                    status = "insufficient"
            elif "user_decision" in verdicts:
                status = "user_decision"
            elif verdicts & {"fail", "insufficient"}:
                status = "fail" if "fail" in verdicts else "insufficient"
            elif verdicts == {"pass"} and evidence:
                status = "pass"
            else:
                status = "insufficient"
            if status == "pass":
                # Do not decorate a satisfied condition with another reviewer's
                # "not returned" repair note; the pass evidence is the answer.
                reasons = [
                    result.rationale
                    for result in results
                    if result.verdict == "pass" and result.rationale
                ]
        blocking = (
            item.kind in {"R", "X"}
            or condition.blocking
            or (condition.minimum_required and item.blocking)
        )
        if status == "user_decision" and blocking:
            decisions.append(
                {
                    "condition_id": condition.condition_id,
                    "item_id": item.item_id,
                    "question": condition.question,
                }
            )
        return {
            "condition_id": condition.condition_id,
            "item_id": item.item_id,
            "kind": item.kind,
            "requirement": item.text,
            "question": condition.question,
            "blocking": blocking,
            "status": status,
            "evidence": evidence,
            "reasons": reasons,
        }

    rendered_items: set[str] = set()
    for condition in scope.conditions:
        item = items_by_id.get(condition.item_id)
        if item is None:
            continue
        rows.append(row_for_condition(condition, item))
        if condition.minimum_required:
            rendered_items.add(item.item_id)
    # Old active versions could have lost the minimum condition entirely; R/X
    # still appears as a blocking missing row so approval cannot slip through.
    for item in scope.items:
        if item.item_id in rendered_items:
            continue
        if item.kind not in {"R", "X"}:
            continue
        fallback = CompletionCondition(
            condition_id=f"C-{item.item_id}",
            item_id=item.item_id,
            question=f"方案是否以可核验证据处理 {item.item_id}：{item.text}",
            evidence_types=["proposal_section", "acceptance_criterion"],
            minimum_required=True,
            blocking=True,
            stage="round",
        )
        rows.append(row_for_condition(fallback, item))

    def needs_user(challenge: BoundaryChallenge) -> bool:
        if not challenge.requires_user:
            return False
        item = items_by_id.get(challenge.item_id)
        if item is None:
            return False
        if item.kind == "Q" and _resolution_is_verified(scope, item):
            # An answered question stays closed unless the reviewer brings
            # concrete new evidence (not a repeated old objection).
            return bool(challenge.evidence.strip())
        if item.disposition in _RESOLVED_DISPOSITIONS and not item.blocking:
            return False
        # A blocking A/Q item needs the user even when a reviewer graded the
        # challenge as non-blocking: "requires_user" is the stronger signal.
        return challenge.severity == "blocking" or item.blocking

    for ballot in ballots:
        if ballot.boundary_version != scope.version:
            continue
        for challenge in ballot.boundary_challenges:
            if needs_user(challenge):
                decisions.append(
                    {
                        "item_id": challenge.item_id,
                        "question": challenge.challenge.strip()
                        or "该需求边界需要用户确认。",
                        **({"evidence": challenge.evidence.strip()} if challenge.evidence.strip() else {}),
                    }
                )
    for challenge in challenges:
        if needs_user(challenge):
            decisions.append(
                {
                    "item_id": challenge.item_id,
                    "question": challenge.challenge.strip()
                    or "该需求边界需要用户确认。",
                    **({"evidence": challenge.evidence.strip()} if challenge.evidence.strip() else {}),
                }
            )
    # A blocking question that is not verified as answered still needs the
    # user; a proposal cannot decide it on the user's behalf.  Non-blocking Qs
    # remain non-blocking and never create this decision.
    for item in scope.items:
        if item.kind != "Q" or not item.blocking or _resolution_is_verified(scope, item):
            continue
        if item.resolution is not None and item.resolution.remaining_question.strip():
            question = item.resolution.remaining_question.strip()
        else:
            question = item.text
        decisions.append({"item_id": item.item_id, "question": question})
    unique_decisions: list[dict[str, Any]] = []
    by_key: dict[str, dict[str, Any]] = {}
    for decision in decisions:
        key = str(
            decision.get("item_id") or decision.get("condition_id") or decision.get("question")
        )
        existing = by_key.get(key)
        question = str(decision.get("question") or "").strip()
        if existing is not None:
            previous = str(existing.get("question") or "").strip()
            if question and question not in previous:
                existing["question"] = f"{previous}；{question}" if previous else question
            continue
        entry = dict(decision)
        by_key[key] = entry
        unique_decisions.append(entry)
    # A requires-user challenge is not a proposal-quality note: it means the
    # condition is still waiting for the user, even if every reviewer passed it.
    for decision in unique_decisions:
        for row in rows:
            matches_condition = (
                decision.get("condition_id")
                and row["condition_id"] == decision["condition_id"]
            )
            matches_item = decision.get("item_id") and row["item_id"] == decision["item_id"]
            if not (matches_condition or matches_item):
                continue
            row["status"] = "user_decision"
            question = str(decision.get("question") or "").strip()
            if question and question not in row["reasons"]:
                row["reasons"].append(question)
    blocking_open = [row for row in rows if row["blocking"] and row["status"] != "pass"]
    report = {
        "protocol_version": 2,
        "boundary_version": scope.version,
        "round": record.current_round,
        "stage": "final_spec" if final_body is not None else "round",
        "ready": (
            bool(scope.items)
            and not blocking_open
            and not unique_decisions
            and not post_review_blocked
            and not scope_issues
        ),
        "items": rows,
        "blocking_item_ids": [row["item_id"] for row in blocking_open],
        "user_decisions": unique_decisions,
        "post_review_blocked": post_review_blocked,
        "post_review_issues": list(post_review_issues or []),
        "scope_safety_issues": scope_issues,
        "scope_revalidation_required": bool(scope_issues),
        "generated_at": utc_now(),
    }
    if final_body is not None:
        report["decision_body_sha256"] = hashlib.sha256(final_body.encode("utf-8")).hexdigest()
    return report


def _result_is_valid(result: ConditionResult, proposal_id: str, body: str) -> bool:
    if result.verdict == "pass":
        return bool(result.evidence) and all(
            ref.artifact_kind == "proposal"
            and ref.artifact_id == proposal_id
            and bool(ref.excerpt.strip())
            and ref.excerpt in body
            for ref in result.evidence
        )
    return all(
        ref.artifact_id == proposal_id and (not ref.excerpt or ref.excerpt in body)
        for ref in result.evidence
    )


def report_with_limit(record: DiscussionSession, report: dict[str, Any]) -> dict[str, Any]:
    result = dict(report)
    result["limit_reached"] = record.current_round >= record.effective_max_rounds()
    result["recommended_action"] = (
        "ask_user"
        if report.get("user_decisions")
        else "leader_synthesis"
        if report.get("ready")
        else "submit_unfinished"
        if result["limit_reached"]
        else "continue_discussion"
    )
    return result


def assert_final_requirement_gate(record: DiscussionSession, body: str) -> None:
    if not is_bounded(record):
        return
    report = record.final_requirement_report
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    if (
        not report
        or report.get("decision_body_sha256") != digest
        or report.get("boundary_version") != record.adopted_scope_version
    ):
        raise ValueError("final_requirement_review_stale")
    scope_issues = scope_safety_issues(adopted_scope(record))
    if scope_issues:
        raise ValueError(
            "final_requirement_scope_revalidation_required:"
            + "；".join(scope_issues)
        )
    if (
        (record.checkpoint or {}).get("synthesis_stage") == "post_review_blocked"
        or report.get("post_review_blocked")
    ):
        raise ValueError("final_requirement_post_review_blocked")
    if not report.get("ready"):
        raise ValueError("final_requirement_unresolved")


def scope_digest(scope: RequirementScope) -> str:
    payload = scope.model_dump(mode="json", exclude={"adopted_at", "adopted_by", "status", "error"})
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def new_supplement(text: str, actor: str) -> ScopeSupplement:
    return ScopeSupplement(
        supplement_id=f"supp-{uuid.uuid4().hex}",
        text=text.strip(),
        created_at=utc_now(),
        actor=actor,
    )


__all__ = [
    "CLARIFICATION_PROMPT_VERSION",
    "adopted_scope",
    "assert_final_requirement_gate",
    "assert_scope_adopted",
    "build_requirement_report",
    "current_scope",
    "diff_scope",
    "initial_scope",
    "is_bounded",
    "new_supplement",
    "normalize_scope",
    "repair_review_ballot",
    "report_with_limit",
    "requirement_text",
    "scope_digest",
    "scope_prompt_payload",
    "scope_safety_issues",
    "scope_version",
    "validate_condition_results",
]

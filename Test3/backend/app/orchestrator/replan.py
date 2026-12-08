from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.docs.checks import check_task_acceptance, check_task_graph
from app.errors import WriteDenied
from app.schemas.common import TaskReplanDecision
from app.schemas.docs import DesignDoc, SpecDoc, TaskCard, TaskGraph
from app.tools.sandbox import normalize_under


def propose_replan(graph: TaskGraph, spec: SpecDoc, design: DesignDoc, capacity: int) -> dict[str, Any]:
    errors = check_task_graph(graph, spec, design, capacity)
    return {"ok": not errors, "errors": errors, "graph": graph}


def _as_entry(item: Any) -> tuple[TaskCard, str]:
    if isinstance(item, TaskCard):
        return item, ""
    if isinstance(item, dict):
        state = str(item.get("state") or "")
        raw = item.get("card") if isinstance(item.get("card"), dict) else item
        return TaskCard.model_validate(raw), state
    return TaskCard.model_validate(item), ""


def _normalize_write_path(repo_root: Path, raw: str) -> str:
    text = str(raw or "").strip()
    if not text or "\\" in text or text.startswith(("/", "~")):
        raise WriteDenied(f"拒绝不安全路径: {raw}")
    parts = Path(text).parts
    if any(part in {"..", ".git"} for part in parts):
        raise WriteDenied(f"拒绝不安全路径: {raw}")
    target = normalize_under(repo_root, text)
    rel = target.relative_to(repo_root.resolve()).as_posix()
    if rel == ".git" or rel.startswith(".git/") or "/.git/" in f"/{rel}/":
        raise WriteDenied(f"拒绝不安全路径: {raw}")
    return rel


def _overlap(left: list[str], right: list[str]) -> bool:
    for a in left:
        for b in right:
            if a == b or a.startswith(b.rstrip("/") + "/") or b.startswith(a.rstrip("/") + "/"):
                return True
    return False


def _reaches(src: str, dst: str, deps: dict[str, list[str]]) -> bool:
    seen: set[str] = set()
    stack = list(deps.get(src) or [])
    while stack:
        current = stack.pop()
        if current == dst:
            return True
        if current in seen:
            continue
        seen.add(current)
        stack.extend(deps.get(current) or [])
    return False


def _cycle_if_add(deps: dict[str, list[str]], src: str, dst: str) -> bool:
    return src == dst or _reaches(dst, src, deps)


def _acceptance_errors(card: TaskCard) -> list[str]:
    try:
        return list(check_task_acceptance(card))
    except Exception as exc:  # noqa: BLE001 - invalid cards are rejected, not applied
        return [str(exc)]


def _finished(state: str) -> bool:
    return state in {"done", "skipped", "cancelled"}


def validate_local_replan(
    decision: TaskReplanDecision | dict[str, Any],
    *,
    original: TaskCard,
    all_tasks: Any,
    repo_root: Path,
    running_codes: set[str],
) -> tuple[bool, list[str], list[TaskCard]]:
    """Return whether a single-task replan is safe, and the cards to apply.

    Done tasks are never rewritten. New paths must stay inside the repo.
    Overlapping write sets gain a dependency, or the replan is rejected when
    that edge would cycle (especially against a task that is already running).
    """
    try:
        parsed = decision if isinstance(decision, TaskReplanDecision) else TaskReplanDecision.model_validate(decision)
    except ValidationError as exc:
        return False, [str(exc.errors()[0].get("msg") or "invalid replan")], []
    entries = [_as_entry(item) for item in all_tasks]
    by_code = {card.code: (card, state) for card, state in entries}
    original_state = by_code.get(original.code, (original, ""))[1]
    if original_state == "done" or any(card.code == original.code and state == "done" for card, state in entries):
        return False, [f"不能修改已完成任务 {original.code}"], []
    if parsed.action == "defer":
        return False, [parsed.reason or "无法在当前规格内修复"], []

    repo_root = repo_root.resolve()
    repo_root.mkdir(parents=True, exist_ok=True)
    try:
        if parsed.action == "expand_write_set":
            cards = [_expand(parsed, original, repo_root)]
        elif parsed.action == "rewrite_task":
            cards = [_rewrite(parsed, original, repo_root)]
        elif parsed.action == "split_task":
            cards = _split(parsed, original, repo_root)
        else:
            return False, ["未知的重排动作"], []
    except (WriteDenied, ValueError, ValidationError) as exc:
        return False, [str(exc)], []

    errors: list[str] = []
    for card in cards:
        if by_code.get(card.code, (card, ""))[1] == "done" and card.code != original.code:
            return False, [f"不能修改已完成任务 {card.code}"], []
        errors.extend(_acceptance_errors(card))
    if errors:
        return False, errors, []

    if parsed.action == "split_task":
        for card in cards:
            if card.code == original.code or card.code not in by_code:
                continue
            state = by_code[card.code][1]
            if state == "done":
                return False, [f"不能修改已完成任务 {card.code}"], []
            return False, [f"子任务编号与未完成任务冲突: {card.code}"], []
        covered: list[str] = []
        for card in cards:
            covered.extend(card.sources)
        missing = [src for src in original.sources if src not in covered]
        if missing:
            return False, [f"子任务未覆盖原任务来源: {missing}"], []
        last = cards[-1]
        retargeted, retarget_errors = _retarget_downstream(original.code, last.code, entries)
        if retarget_errors:
            return False, retarget_errors, []
        cards = [*cards, *retargeted]

    deps = {card.code: list(card.depends_on) for card, _state in entries}
    for card in cards:
        deps[card.code] = list(card.depends_on)
    adjusted: list[TaskCard] = []
    changed_others: list[TaskCard] = []
    seen_adjusted: set[str] = set()
    for card in cards:
        updated, others, overlap_errors = _serialize_overlaps(
            card, entries, running_codes, deps, skip_codes={card.code, original.code},
        )
        if overlap_errors:
            return False, overlap_errors, []
        adjusted.append(updated)
        seen_adjusted.add(updated.code)
        deps[updated.code] = list(updated.depends_on)
        for other in others:
            deps[other.code] = list(other.depends_on)
            changed_others.append(other)
    merged: dict[str, TaskCard] = {}
    for card in [*adjusted, *changed_others]:
        merged[card.code] = card
    result = list(merged.values())
    for card in result:
        if by_code.get(card.code, (card, ""))[1] == "done":
            previous = by_code[card.code][0]
            if previous.model_dump() != card.model_dump():
                return False, [f"不能修改已完成任务 {card.code}"], []
    return True, [], result


def _expand(decision: TaskReplanDecision, original: TaskCard, repo_root: Path) -> TaskCard:
    paths = list(original.write_set)
    extras = list(decision.add_write_paths)
    updated = decision.updated_card or {}
    if isinstance(updated.get("write_set"), list):
        extras.extend(str(item) for item in updated["write_set"] if str(item) not in paths)
    for raw in extras:
        rel = _normalize_write_path(repo_root, raw)
        if rel not in paths:
            paths.append(rel)
    if len(paths) > 12:
        raise ValueError("单个任务的写入范围不能超过 12 个路径")
    outputs = list(dict.fromkeys([*original.outputs, *paths]))
    return original.model_copy(update={"write_set": paths, "outputs": outputs})


def _rewrite(decision: TaskReplanDecision, original: TaskCard, repo_root: Path) -> TaskCard:
    data = original.model_dump()
    for key, value in (decision.updated_card or {}).items():
        if key == "code" or value is None:
            continue
        data[key] = value
    data["code"] = original.code
    paths: list[str] = []
    for raw in list(data.get("write_set") or []):
        rel = raw if raw in original.write_set else _normalize_write_path(repo_root, str(raw))
        if str(raw) in original.write_set:
            rel = str(raw)
        elif rel not in paths:
            paths.append(rel)
            continue
        if rel not in paths:
            paths.append(rel)
    for raw in decision.add_write_paths:
        rel = _normalize_write_path(repo_root, raw)
        if rel not in paths:
            paths.append(rel)
    if len(paths) > 12:
        raise ValueError("单个任务的写入范围不能超过 12 个路径")
    data["write_set"] = paths
    return TaskCard.model_validate(data)


def _split(decision: TaskReplanDecision, original: TaskCard, repo_root: Path) -> list[TaskCard]:
    raw_tasks = list(decision.subtasks or [])
    if not raw_tasks or len(raw_tasks) > 2:
        raise ValueError("拆分任务最多 2 个子任务")
    cards: list[TaskCard] = []
    for index, raw in enumerate(raw_tasks):
        if not isinstance(raw, dict):
            raise ValueError("子任务必须是对象")
        code = str(raw.get("code") or f"{original.code}-{index + 1}")
        data = original.model_dump()
        for key, value in raw.items():
            if key == "code" or value is None:
                continue
            data[key] = value
        data["code"] = code
        paths = []
        for item in data.get("write_set") or []:
            rel = str(item) if str(item) in original.write_set else _normalize_write_path(repo_root, str(item))
            if rel not in paths:
                paths.append(rel)
        if len(paths) > 12:
            raise ValueError("单个任务的写入范围不能超过 12 个路径")
        data["write_set"] = paths
        cards.append(TaskCard.model_validate(data))
    if len(cards) == 2 and cards[0].code == cards[1].code:
        raise ValueError("两个子任务编号不能相同")
    base = list(original.depends_on)
    first_deps = list(dict.fromkeys([*cards[0].depends_on, *base]))
    cards[0] = cards[0].model_copy(update={"depends_on": first_deps})
    if len(cards) == 2:
        second = list(dict.fromkeys([*cards[1].depends_on, cards[0].code]))
        cards[1] = cards[1].model_copy(update={"depends_on": second})
    return cards


def _retarget_downstream(
    original_code: str,
    last_code: str,
    entries: list[tuple[TaskCard, str]],
) -> tuple[list[TaskCard], list[str]]:
    updated: list[TaskCard] = []
    errors: list[str] = []
    for card, state in entries:
        if original_code not in card.depends_on or card.code == last_code:
            continue
        if state == "done":
            errors.append(f"不能修改已完成任务 {card.code}")
            continue
        deps = [last_code if dep == original_code else dep for dep in card.depends_on]
        updated.append(card.model_copy(update={"depends_on": deps}))
    return updated, errors


def _serialize_overlaps(
    subject: TaskCard,
    entries: list[tuple[TaskCard, str]],
    running_codes: set[str],
    deps: dict[str, list[str]],
    *,
    skip_codes: set[str],
) -> tuple[TaskCard, list[TaskCard], list[str]]:
    new_deps = list(subject.depends_on)
    others: list[TaskCard] = []
    errors: list[str] = []
    for card, state in entries:
        if card.code in skip_codes or card.code == subject.code or _finished(state):
            continue
        if not _overlap(list(subject.write_set), list(card.write_set)):
            continue
        if _reaches(subject.code, card.code, deps):
            continue
        running = card.code in running_codes or state == "running"
        if _reaches(card.code, subject.code, deps):
            if running:
                errors.append(f"{subject.code} 与正在运行的 {card.code} 写集冲突，补依赖会形成环")
            continue
        if not _cycle_if_add(deps, subject.code, card.code):
            if card.code not in new_deps:
                new_deps.append(card.code)
            deps[subject.code] = new_deps
            continue
        if running:
            errors.append(f"{subject.code} 与正在运行的 {card.code} 写集冲突，补依赖会形成环")
            continue
        reverse = list(dict.fromkeys([*card.depends_on, subject.code]))
        others.append(card.model_copy(update={"depends_on": reverse}))
        deps[card.code] = reverse
    subject = subject.model_copy(update={"depends_on": list(dict.fromkeys(new_deps))})
    return subject, others, errors

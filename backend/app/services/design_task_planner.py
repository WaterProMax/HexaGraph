"""Deterministic design-to-plan compiler and validator.

The model supplies task intents; this module owns stable identifiers, strict
scope normalization, command-catalog binding, source/acceptance coverage,
cycle detection, topological batches and localized diagnostics.  The same
implementation is used by both direct design import and discussion planning
(while the v2.1 planning protocol keeps its own review pipeline).
"""

from __future__ import annotations

import copy
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Iterable

from app.docs.checks import check_task_graph
from app.execution.scope_paths import normalize_scope_path, scopes_overlap
from app.schemas.docs import DesignDoc, SpecDoc, TaskCard, TaskGraph


@dataclass
class PlanCompilation:
    graph: TaskGraph | None = None
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    task_errors: dict[str, list[str]] = field(default_factory=dict)
    localized_tasks: list[str] = field(default_factory=list)
    batches: list[list[str]] = field(default_factory=list)
    coverage: dict[str, list[str]] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.graph is not None and not self.errors


def _source_codes(spec: SpecDoc, design: DesignDoc) -> set[str]:
    return (
        {item.code for item in spec.features + spec.nonfunc}
        | {module.code for module in design.modules}
        | {item.code for item in design.interfaces}
        | {str(item.get("code")) for item in design.data if item.get("code")}
        | {str(item.get("code")) for item in design.decisions if item.get("code")}
        | {str(item.get("code")) for item in design.contingencies if item.get("code")}
    )


def _criteria_codes(spec: SpecDoc, design: DesignDoc) -> set[str]:
    return (
        _source_codes(spec, design)
        | {str(item.get("code")) for item in spec.open_questions if item.get("code")}
    )


def _resolve_criterion(raw: str, criteria: set[str]) -> str:
    """Resolve a model-written criterion label such as ``F1 空白标题不能保存``.

    Models sometimes copy a source code plus human-readable acceptance text
    into ``from_criterion``.  The plan compiler owns stable criterion IDs, so a
    unique known code prefix followed by a boundary is normalized back to that
    code; unknown or ambiguous labels are left untouched and reported.
    """
    value = str(raw or "").strip()
    if value in criteria:
        return value
    for code in sorted(criteria, key=len, reverse=True):
        if not value.startswith(code) or len(value) == len(code):
            continue
        rest = value[len(code):]
        if rest[:1].isspace() or rest[:1] in {":", "：", "-", "–", "—", ".", "。"}:
            return code
    return value


def _batches(tasks: list[TaskCard]) -> list[list[str]]:
    by_code = {task.code: task for task in tasks}
    pending = {code: set(task.depends_on) & set(by_code) for code, task in by_code.items()}
    batches: list[list[str]] = []
    done: set[str] = set()
    while pending:
        level = sorted(code for code, deps in pending.items() if deps <= done)
        if not level:
            break
        batches.append(level)
        done.update(level)
        pending = {code: deps for code, deps in pending.items() if code not in done}
    return batches


def _cycle_members(tasks: dict[str, list[str]]) -> set[str]:
    """Return only tasks that participate in a dependency cycle."""
    members: set[str] = set()
    for start in tasks:
        stack = [(start, [start])]
        while stack:
            node, path = stack.pop()
            for dep in tasks.get(node, []):
                if dep in path:
                    members.update(path[path.index(dep):])
                elif dep in tasks and dep not in path:
                    stack.append((dep, path + [dep]))
    return members


def _add(task_errors: dict[str, list[str]], errors: list[str], code: str | None, message: str) -> None:
    errors.append(message if not code or message.startswith(code) else f"{code}: {message}")
    if code:
        task_errors.setdefault(code, []).append(message)


def compile_plan(
    raw: dict[str, Any] | TaskGraph,
    spec: SpecDoc,
    design: DesignDoc,
    *,
    capacity_points: int,
    command_catalog: Iterable[Iterable[str]],
    whitelist: Iterable[str],
) -> PlanCompilation:
    """Compile raw model plan intents into an approved executable TaskGraph."""
    payload = raw.model_dump() if isinstance(raw, TaskGraph) else copy.deepcopy(raw)
    if not isinstance(payload, dict):
        return PlanCompilation(errors=["任务计划必须是对象"])
    raw_tasks = payload.get("tasks")
    if not isinstance(raw_tasks, list) or not raw_tasks:
        return PlanCompilation(errors=["任务图为空"])

    result = PlanCompilation()
    errors = result.errors
    task_errors = result.task_errors

    # Stable, deterministic IDs: preserve declared codes when possible and
    # assign T-01.. in sorted code order for placeholder/missing codes.
    codes: list[str] = []
    placeholders: dict[int, str] = {}
    for index, item in enumerate(raw_tasks):
        if not isinstance(item, dict):
            _add(task_errors, errors, None, f"第 {index + 1} 个任务不是对象")
            continue
        code = str(item.get("code") or "").strip()
        if not code:
            code = f"__slot_{index + 1:03d}"
            item["code"] = code
            placeholders[index] = code
        codes.append(code)
    if len(set(codes)) != len(codes):
        _add(task_errors, errors, None, "任务编号重复，无法自动修复存在歧义的引用")
        return result
    if any(code.startswith("__slot_") for code in codes):
        ordered = sorted(codes)
        mapping = {old: f"T-{idx:02d}" for idx, old in enumerate(ordered, start=1)}
    else:
        # Placeholder-like codes are also reassigned deterministically; real
        # T-xx codes stay stable across retries.
        # Keep already-structured discussion/package codes (W1-01, T-01) so
        # approval/manifest revisions remain stable across the shared compiler.
        needs_ids = any(
            not (code.upper().startswith("T-") or code.upper().startswith("W"))
            for code in codes
        )
        if needs_ids:
            ordered = sorted(codes)
            mapping = {old: f"T-{idx:02d}" for idx, old in enumerate(ordered, start=1)}
        else:
            mapping = {code: code for code in codes}
    for item in raw_tasks:
        if not isinstance(item, dict):
            continue
        old = item["code"]
        item["code"] = mapping[old]
        if old in mapping and item.get("parent") in mapping:
            item["parent"] = mapping[item["parent"]]
        deps = item.get("depends_on") or []
        if isinstance(deps, list):
            item["depends_on"] = [mapping.get(dep, dep) for dep in deps]

    # Normalize and validate scope syntax before Pydantic/checks.
    for item in raw_tasks:
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "")
        writes = item.get("write_set")
        if not isinstance(writes, list) or not writes:
            _add(task_errors, errors, code, f"{code} 写集为空")
            item["write_set"] = []
            continue
        normalized: list[str] = []
        for path in writes:
            try:
                normalized.append(normalize_scope_path(path))
            except ValueError as exc:
                _add(task_errors, errors, code, f"{code} 写集路径无效 {path!r}: {exc}")
        item["write_set"] = normalized

    if isinstance(payload.get("tasks"), list) and all(isinstance(item, dict) for item in payload["tasks"]):
        criteria_for_resolution = _criteria_codes(spec, design)
        for item in payload["tasks"]:
            acceptance = item.get("acceptance")
            if isinstance(acceptance, list):
                for check in acceptance:
                    if isinstance(check, dict) and "from_criterion" in check:
                        check["from_criterion"] = _resolve_criterion(
                            str(check.get("from_criterion") or ""), criteria_for_resolution
                        )
        payload["tasks"] = sorted(payload["tasks"], key=lambda item: str(item.get("code") or ""))
    try:
        graph = TaskGraph.model_validate(payload)
    except Exception as exc:  # noqa: BLE001 - Pydantic error is user-facing
        _add(task_errors, errors, None, f"任务计划格式无效: {exc}")
        return result

    modules = {module.code for module in design.modules}
    known = _source_codes(spec, design)
    criteria = _criteria_codes(spec, design)
    catalog = [list(item) for item in command_catalog]
    allowed_exec = set(whitelist)

    by_code = {task.code: task for task in graph.tasks}
    for task in graph.tasks:
        code = task.code
        if task.module not in modules:
            _add(task_errors, errors, code, f"{code} 未知模块 {task.module}")
        if not task.sources:
            _add(task_errors, errors, code, f"{code} 缺少来源")
        for source in task.sources:
            if source not in known:
                _add(task_errors, errors, code, f"{code} 未知来源 {source}")
        for check in task.acceptance:
            if check.from_criterion not in criteria:
                _add(task_errors, errors, code, f"{code} 验收来源不存在: {check.from_criterion}")
            cmd = list(check.cmd)
            if not cmd:
                _add(task_errors, errors, code, f"{code} 验收命令为空")
                continue
            if cmd not in catalog:
                _add(task_errors, errors, code, f"{code} 验收命令未在批准命令目录: {cmd}")
            if cmd[0] not in allowed_exec:
                _add(task_errors, errors, code, f"{code} 验收命令不允许: {cmd[0]}")
            if any(ch in str(arg) for arg in cmd for ch in ";&|`$<>"):
                _add(task_errors, errors, code, f"{code} 验收命令包含不允许的 shell 元字符")
            if cmd[0] in {"sh", "bash", "zsh"} and "-c" in cmd:
                _add(task_errors, errors, code, f"{code} 验收命令不允许内联 shell")
        if task.code in task.depends_on:
            _add(task_errors, errors, code, f"{code} 存在自依赖")
        for dep in task.depends_on:
            if dep not in by_code:
                _add(task_errors, errors, code, f"{code} 悬空依赖 {dep}")

    # Strict overlap detection: any concurrent non-ordered tasks sharing a
    # path/glob conflict.  Downstream ordered tasks are allowed.
    reachable: dict[str, set[str]] = {}
    edges: dict[str, list[str]] = {}
    for task in graph.tasks:
        for dep in task.depends_on:
            edges.setdefault(dep, []).append(task.code)
    for task in graph.tasks:
        seen: set[str] = set()
        queue = deque(edges.get(task.code, []))
        while queue:
            node = queue.popleft()
            if node in seen:
                continue
            seen.add(node)
            queue.extend(edges.get(node, []))
        reachable[task.code] = seen
    for i, left in enumerate(graph.tasks):
        for right in graph.tasks[i + 1:]:
            conflicts = scopes_overlap(left.write_set, right.write_set)
            if conflicts and right.code not in reachable[left.code] and left.code not in reachable[right.code]:
                _add(task_errors, errors, left.code, f"{left.code} 写集重叠无依赖: {left.code} / {right.code}")
                task_errors.setdefault(right.code, []).append(f"写集重叠无依赖: {left.code} / {right.code}")

    graph_errors = check_task_graph(graph, spec, design, capacity_points)
    for message in graph_errors:
        # Existing checker owns generic checks (coverage, work packages,
        # points, capacity).  Skip duplicates already localized above.
        if any(message in existing or existing in message for existing in errors):
            continue
        matched = [task.code for task in graph.tasks if task.code in message]
        if matched:
            for code in matched:
                _add(task_errors, errors, code, message)
        else:
            _add(task_errors, errors, None, message)

    cycle_codes = _cycle_members({task.code: list(task.depends_on) for task in graph.tasks})
    if cycle_codes:
        message = "任务图循环依赖: " + ", ".join(sorted(cycle_codes))
        for code in sorted(cycle_codes):
            _add(task_errors, errors, code, message)

    # Coverage map by source and acceptance criterion.
    coverage: dict[str, list[str]] = {}
    for task in graph.tasks:
        refs = set(task.sources) | {item.from_criterion for item in task.acceptance}
        for ref in refs:
            coverage.setdefault(ref, []).append(task.code)
    result.coverage = {key: sorted(value) for key, value in sorted(coverage.items())}
    result.batches = _batches(graph.tasks)
    result.localized_tasks = sorted(task_errors)
    if errors:
        return result
    result.graph = graph
    return result


__all__ = ["PlanCompilation", "compile_plan"]

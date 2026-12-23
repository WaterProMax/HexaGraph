"""Bridge a human-approved discussion to the existing planning gate."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import uuid
from collections.abc import Iterable
from datetime import datetime, timezone
from graphlib import CycleError, TopologicalSorter

from pydantic import BaseModel, Field, ValidationError

from app.discussion.driver import _call, _extract_json, _load_bot_context, _system_for
from app.discussion.models import DiscussionSession
from app.discussion.requirement_scope import adopted_scope
from app.docs.checks import (
    _known_plan_sources,
    check_design,
    check_spec,
    check_task_acceptance,
    check_task_graph,
    check_work_packages,
)
from app.errors import AgentOutputError, ValidationFailed
from app.llm.providers import ScriptedProvider
from app.schemas.docs import DesignDoc, SpecDoc, TaskCard, TaskGraph, WorkPackage

logger = logging.getLogger(__name__)
DESIGN_ATTEMPT_TIMEOUT_SECONDS = 600.0


class LeaderSpec(BaseModel):
    spec: SpecDoc


class LeaderOutline(BaseModel):
    spec: SpecDoc
    design: DesignDoc
    work_packages: list[WorkPackage]


class PackageOutline(BaseModel):
    work_packages: list[WorkPackage]


class TaskBatch(BaseModel):
    tasks: list[TaskCard]


class PackageTaskBatch(BaseModel):
    tasks: list[TaskCard]
    depends_on_packages: list[str] = Field(default_factory=list)


class LeaderPlan(BaseModel):
    spec: SpecDoc
    design: DesignDoc
    plan: TaskGraph


def _schema_errors(exc: ValidationError, *, root_name: str = "任务计划") -> list[str]:
    return [
        f"{'.'.join(str(part) for part in issue['loc']) or root_name}（{issue['type']}）"
        for issue in exc.errors(include_input=False, include_context=False, include_url=False)[:5]
    ]




def _is_scripted(bench) -> bool:
    return isinstance(getattr(getattr(bench, "gateway", None), "provider", None), ScriptedProvider)


def _prepare_package_tasks(
    package: WorkPackage,
    batch: PackageTaskBatch,
    target: int | None,
    spec: SpecDoc,
    design: DesignDoc,
    allowed_packages: set[str],
    *,
    extra_sources: Iterable[str] = (),
    min_tasks: int | None = None,
    max_tasks: int | None = None,
) -> tuple[list[str], list[TaskCard]]:
    """Validate and map package-local tasks to global task codes.

    Legacy planning passes ``target`` (the old per-package minimum, default
    10).  Planning v2 passes ``target=None, min_tasks=1`` and an optional
    ``max_tasks`` single-batch limit: no fixed target count and no "at least 10"
    rule, but an empty package or an over-limit batch still fails.
    """
    tasks = [task.model_copy(deep=True) for task in batch.tasks]
    errors: list[str] = []
    minimum = (target if min_tasks is None else min_tasks) or 0
    if minimum and len(tasks) < minimum:
        errors.append(f"当前 {len(tasks)} 个任务，至少需要 {minimum} 个")
    if max_tasks is not None and len(tasks) > max_tasks:
        errors.append(
            f"当前 {len(tasks)} 个任务，超过单批上限 {max_tasks}；"
            "请指出可分割的交付边界和未覆盖项并返回 blocked，不能截断后声称完整"
        )
    codes = [task.code for task in tasks]
    if len(set(codes)) != len(codes):
        errors.append("本地任务编号重复")
    modules = {module.code for module in design.modules}
    local = set(codes)
    for task in tasks:
        errors.extend(check_task_acceptance(task))
        if task.module not in modules or not task.sources:
            errors.append(f"{task.code} 的所属模块无效或缺少来源")
        if len(task.write_set) > 8:
            errors.append(f"{task.code} 写集文件超过 8")
        # A self-edge cannot express a prerequisite. Keep all other edges and
        # validate them; do not hide missing references or multi-task cycles.
        if task.code in task.depends_on:
            logger.warning("plan package %s: removed self-dependency from %s", package.code, task.code)
        task.depends_on = list(dict.fromkeys(dep for dep in task.depends_on if dep != task.code))
        for dep in task.depends_on:
            if dep not in local:
                errors.append(f"{task.code} 依赖了本包不存在的任务 {dep}")
    for dep in batch.depends_on_packages:
        if dep not in allowed_packages:
            errors.append(f"{package.code} 引用了不存在或自身的工作包 {dep}")
    if errors:
        return errors, tasks
    try:
        TopologicalSorter({task.code: task.depends_on for task in tasks}).prepare()
    except CycleError as exc:
        return ["本包任务依赖成环：" + " -> ".join(exc.args[1])], tasks
    mapping = {task.code: f"{package.code}-{index + 1:02d}" for index, task in enumerate(tasks)}
    for task in tasks:
        task.code = mapping[task.code]
        task.parent = package.code
        task.points = 1
        task.depends_on = [mapping[dep] for dep in task.depends_on]
    known_sources = _known_plan_sources(spec, design, extra_sources) | set(
        package.sources
    )
    interface_codes = {item.code for item in design.interfaces}
    outputs_by_code = {task.code: set(task.outputs) for task in tasks}
    fallback_sources = list(package.sources) or [package.module]
    for task in tasks:
        task.sources = [source for source in task.sources if source in known_sources] or fallback_sources
        allowed_inputs = set(interface_codes)
        for dep in task.depends_on:
            allowed_inputs.update(outputs_by_code.get(dep, set()))
        task.inputs = [ref for ref in task.inputs if ref in allowed_inputs]
    return [], tasks




def _write_sets_overlap(left: list[str], right: list[str]) -> bool:
    for a in left:
        for b in right:
            if a == b or a.startswith(b.rstrip("/") + "/") or b.startswith(a.rstrip("/") + "/"):
                return True
    return False


def _serialize_write_conflicts(tasks: list[TaskCard], package_order: list[str]) -> None:
    """Order same-file writes instead of rejecting an otherwise usable fine plan."""
    rank = {code: index for index, code in enumerate(package_order)}
    ordered = sorted(tasks, key=lambda task: (rank.get(task.parent, len(rank)), task.code))
    by_code = {task.code: task for task in ordered}

    def reaches(start: str, target: str) -> bool:
        seen: set[str] = set()
        stack = list(by_code[start].depends_on)
        while stack:
            code = stack.pop()
            if code == target:
                return True
            if code in seen or code not in by_code:
                continue
            seen.add(code)
            stack.extend(by_code[code].depends_on)
        return False

    for index, earlier in enumerate(ordered):
        for later in ordered[index + 1:]:
            if not _write_sets_overlap(earlier.write_set, later.write_set):
                continue
            if reaches(earlier.code, later.code) or reaches(later.code, earlier.code):
                continue
            later.depends_on = sorted(set(later.depends_on) | {earlier.code})


def _expand_package_dependencies(package_deps: dict[str, list[str]], tasks: list[TaskCard]) -> None:
    children: dict[str, list[TaskCard]] = {}
    for task in tasks:
        children.setdefault(task.parent, []).append(task)
    sinks: dict[str, list[str]] = {}
    for code, items in children.items():
        used = {dep for task in items for dep in task.depends_on}
        sinks[code] = [task.code for task in items if task.code not in used]
    for code, deps in package_deps.items():
        roots = [task for task in children.get(code, []) if not task.depends_on]
        extra = {sink for dep in deps for sink in sinks.get(dep, [])}
        if not extra:
            continue
        for root in roots:
            root.depends_on = sorted(set(root.depends_on) | extra)


def run_id_for(session_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"hexagraph:discussion:{session_id}"))


async def generate(bench, record: DiscussionSession, *, spec=None, design=None, rewrite=None, work_packages=None):
    package = record.decision_package
    if record.status != "approved" or package is None:
        raise ValidationFailed("需先确认需求规格")
    scope = adopted_scope(record)
    extra_sources = (
        {item.item_id for item in scope.items} if scope is not None else set()
    )
    initial = spec is None
    capacity = int(bench.limits["plan"]["capacity_points"])
    existing_run = (getattr(bench, "runs", {}) or {}).get(run_id_for(record.session_id))
    preflight = getattr(bench, "plan_preflight_root", None)
    repo_root = preflight(existing_run) if existing_run is not None and preflight else None
    bot, memory, files = await _load_bot_context(bench, record, record.leader_bot_id)
    outline_instructions = _system_for(bot, memory, files, "leader_planning.md")
    task_instructions = _system_for(bot, memory, files, "leader_tasks.md")

    if initial or not work_packages:
        outline_schema = LeaderOutline if initial else PackageOutline
        material = {
            "approved_specification": package.body_md,
            "capacity_points": capacity,
            "schema": outline_schema.model_json_schema(),
        }
        if not initial:
            material.update(
                spec=spec.model_dump(),
                design=design.model_dump(),
                note="SPEC/DESIGN 已批准；只输出 work_packages，不要重复返回文档。",
            )
        errors: list[str] = []
        for _ in range(2):
            result = await _call(
                bench,
                record.session_id,
                bot,
                [
                    {"role": "system", "content": outline_instructions},
                    {"role": "user", "content": json.dumps(
                        {**material, "validation_feedback": errors}, ensure_ascii=False
                    )},
                ],
                operation="plan",
                json_mode=True,
                track_discussion_usage=False,
                timeout=900.0,
                checkpoint=False,
            )
            try:
                if result.finish_reason == "length":
                    errors = ["工作包输出达到模型长度上限；只返回 work_packages，缩短 summary，保留所有必填字段。"]
                    continue
                parsed = result.parsed if isinstance(result.parsed, dict) else _extract_json(result.text)
                outline = outline_schema.model_validate(parsed)
            except ValidationError as exc:
                errors = _schema_errors(exc)
                continue
            target_spec = outline.spec if initial else spec
            target_design = outline.design if initial else design
            sketch = TaskGraph(tasks=[], work_packages=outline.work_packages)
            errors = (
                check_spec(target_spec, [])
                + check_design(
                    target_design,
                    target_spec,
                    [],
                    extra_sources=extra_sources,
                )
                + check_work_packages(
                    sketch,
                    target_spec,
                    target_design,
                    extra_sources=extra_sources,
                )
            )
            if not errors:
                if initial:
                    spec, design = outline.spec, outline.design
                packages = outline.work_packages
                break
        else:
            raise ValidationFailed("Leader 的工作包划分未通过校验：" + "、".join(errors[:5]))
    else:
        packages = work_packages or []

    scripted = _is_scripted(bench)
    if packages and not scripted:
        target = int((bench.limits.get("plan") or {}).get("min_tasks_per_package") or 10)
        package_instructions = _system_for(bot, memory, files, "leader_package_tasks.md")
        package_codes = {current.code for current in packages}

        async def generate_package(current: WorkPackage):
            errors = []
            for attempt in range(2):
                logger.info("plan package %s attempt %s", current.code, attempt + 1)
                material = {
                    "approved_specification": package.body_md,
                    "spec": spec.model_dump(),
                    "design": design.model_dump(),
                    "package": current.model_dump(),
                    "work_packages": [item.model_dump() for item in packages],
                    "target_count": target,
                    "capacity_points": capacity,
                    "schema": PackageTaskBatch.model_json_schema(),
                }
                from app.tools.sandbox import command_executable

                material["available_host_commands"] = [
                    name for name in ("node", "npm", "npx", "grep", "test", "python", "pytest")
                    if command_executable(name)
                ]
                if rewrite:
                    material["rewrite"] = rewrite
                result = await _call(
                    bench,
                    record.session_id,
                    bot,
                    [
                        {"role": "system", "content": package_instructions},
                        {"role": "user", "content": json.dumps(
                            {**material, "validation_feedback": errors}, ensure_ascii=False
                        )},
                    ],
                    operation="plan_rewrite" if not initial else "plan",
                    json_mode=True,
                    track_discussion_usage=False,
                    timeout=900.0,
                    checkpoint=False,
                )
                try:
                    if result.finish_reason == "length":
                        errors = [f"输出达到模型长度上限；只写 {target} 个任务，缩短描述，但每条验收必须保留 cmd、pass_criteria、from_criterion。"]
                        continue
                    parsed = result.parsed if isinstance(result.parsed, dict) else _extract_json(result.text)
                    batch = PackageTaskBatch.model_validate(parsed)
                except ValidationError as exc:
                    errors = _schema_errors(exc)
                    continue
                errors, prepared = _prepare_package_tasks(
                    current,
                    batch,
                    target,
                    spec,
                    design,
                    package_codes - {current.code},
                    extra_sources=extra_sources,
                )
                if not errors:
                    logger.info("plan package %s done with %s tasks", current.code, len(prepared))
                    return current.code, prepared, list(batch.depends_on_packages)
            raise ValidationFailed(
                f"工作包 {current.code} 未通过校验：" + "、".join(errors[:5])
            )

        results = await asyncio.gather(*(generate_package(current) for current in packages))
        all_tasks: list[TaskCard] = []
        for _code, prepared, _declared in results:
            all_tasks.extend(prepared)
        from app.workflow.rework.plan_repair import repair_plan_dependencies

        # Module outline ownership alone cannot determine the direction of
        # aggregate integration tasks. Build edges from actual producer tasks.
        repaired, _ = repair_plan_dependencies(TaskGraph(tasks=all_tasks, work_packages=packages, capacity=capacity), design)
        all_tasks = repaired.tasks
        _serialize_write_conflicts(all_tasks, [item.code for item in packages])
        graph = TaskGraph(tasks=all_tasks, work_packages=packages, capacity=capacity)
        modules = {module.code for module in design.modules}
        errors = [
            f"{task.code} 的所属模块无效或缺少来源"
            for task in graph.tasks
            if task.module not in modules or not task.sources
        ]
        errors += check_task_graph(
            graph, spec, design, capacity, extra_sources=extra_sources, repo_root=repo_root
        )
        if errors:
            raise ValidationFailed("Leader 的任务计划未通过校验：" + "、".join(errors[:5]))
        if initial:
            return LeaderPlan(spec=spec, design=design, plan=graph)
        return graph

    task_material = {
        "approved_specification": package.body_md,
        "spec": spec.model_dump(),
        "design": design.model_dump(),
        "work_packages": [item.model_dump() for item in packages],
        "capacity_points": capacity,
        "schema": TaskBatch.model_json_schema(),
    }
    if rewrite:
        task_material["rewrite"] = rewrite
    errors = []
    validation_retries = min(3, int((bench.limits.get("plan") or {}).get("validation_retries") or 2))
    previous_errors: list[str] | None = None
    for attempt in range(validation_retries + 1):
        result = await _call(
            bench,
            record.session_id,
            bot,
            [
                {"role": "system", "content": task_instructions},
                {"role": "user", "content": json.dumps(
                    {**task_material, "validation_feedback": errors}, ensure_ascii=False
                )},
            ],
            operation="plan" if initial else "plan_rewrite",
            json_mode=True,
            track_discussion_usage=False,
            timeout=900.0,
            checkpoint=False,
        )
        try:
            parsed = result.parsed if isinstance(result.parsed, dict) else _extract_json(result.text)
            batch = TaskBatch.model_validate(parsed)
        except ValidationError as exc:
            errors = _schema_errors(exc)
            if previous_errors == errors:
                break
            previous_errors = list(errors)
            continue
        graph = TaskGraph(tasks=batch.tasks, work_packages=packages, capacity=capacity)
        modules = {module.code for module in design.modules}
        errors = [
            f"{task.code} 的所属模块无效或缺少来源"
            for task in graph.tasks
            if task.module not in modules or not task.sources
        ]
        errors += check_task_graph(
            graph, spec, design, capacity, extra_sources=extra_sources, repo_root=repo_root
        )
        if not errors:
            if initial:
                return LeaderPlan(spec=spec, design=design, plan=graph)
            return graph
        if previous_errors == errors:
            break
        previous_errors = list(errors)
    raise ValidationFailed("Leader 的任务计划未通过校验：" + "、".join(errors[:5]))


def _ensure_binding(existing, record: DiscussionSession) -> None:
    """A deterministic run_id is only reusable for the same project and session."""
    if getattr(existing, "project_id", "") != record.project_id:
        raise ValidationFailed("讨论会话与既有计划运行的所属项目不一致")
    linked = (getattr(existing, "artifacts", None) or {}).get("discussion_session_id")
    if linked and str(linked) != record.session_id:
        raise ValidationFailed("既有计划运行绑定了其它讨论会话")


def _scope_text_tokens(text: str) -> set[str]:
    import re

    cleaned = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]+", " ", str(text or ""))
    tokens: set[str] = set()
    for part in cleaned.split():
        if part.isascii():
            if len(part) >= 2:
                tokens.add(part.lower())
            continue
        chunks = re.findall(r"[\u4e00-\u9fff]+", part)
        for chunk in chunks:
            for index in range(len(chunk) - 1):
                pair = chunk[index : index + 2]
                if pair not in {"本版", "本期", "首版", "不做", "包含", "支持", "提供", "实现", "用户", "可以", "必须", "需要"}:
                    tokens.add(pair)
    return tokens


def _spec_scope_errors(spec: SpecDoc, record: DiscussionSession) -> list[str]:
    from app.discussion.requirement_scope import adopted_scope

    scope = adopted_scope(record)
    if scope is None:
        return []
    errors: list[str] = []
    out_text = " ".join(
        f"{entry.get('code') or ''} {entry.get('title') or entry.get('text') or ''}"
        for entry in spec.out_of_scope
        if isinstance(entry, dict)
    )
    out_tokens = _scope_text_tokens(out_text)
    feature_text = " ".join(
        " ".join(
            [
                str(item.code or ""),
                str(item.title or ""),
                str(item.story or ""),
                " ".join(str(x) for x in item.acceptance or []),
                " ".join(str(x) for x in item.sources or []),
            ]
        )
        for item in [*spec.features, *spec.nonfunc]
    )
    feature_tokens = _scope_text_tokens(feature_text)
    open_text = " ".join(
        f"{entry.get('code') or ''} {entry.get('text') or entry.get('title') or ''}"
        for entry in spec.open_questions
        if isinstance(entry, dict)
    )
    open_tokens = _scope_text_tokens(open_text)
    for item in scope.items:
        item_tokens = _scope_text_tokens(item.text)
        if item.kind == "X":
            if item.item_id in out_text or (item_tokens & out_tokens):
                continue
            errors.append(
                f"结构化 SPEC 遗漏本版不做 {item.item_id}：{item.text[:60]}"
            )
        elif item.kind == "R":
            if item.item_id in feature_text or (item_tokens & feature_tokens):
                continue
            errors.append(
                f"结构化 SPEC 可能遗漏明确需求 {item.item_id}：{item.text[:60]}"
            )
        elif item.kind == "Q" and item.disposition == "open":
            if item.item_id in open_text or (item_tokens & open_tokens):
                continue
            errors.append(
                f"结构化 SPEC 遗漏待定问题 {item.item_id}：{item.text[:60]}"
            )
    return errors


async def structure_spec(bench, record: DiscussionSession) -> SpecDoc:
    """Leader structures the approved markdown specification into SPEC (no design)."""
    package = record.decision_package
    if record.status != "approved" or package is None:
        raise ValidationFailed("需先确认需求规格")
    from app.discussion.requirement_scope import adopted_scope, scope_prompt_payload

    scope = adopted_scope(record)
    bot, memory, files = await _load_bot_context(bench, record, record.leader_bot_id)
    instructions = _system_for(bot, memory, files, "leader_spec.md")
    errors: list[str] = []
    for _ in range(2):
        material: dict = {
            "approved_specification": package.body_md,
            "schema": LeaderSpec.model_json_schema(),
            "validation_feedback": errors,
        }
        if scope is not None:
            material["approved_scope"] = scope_prompt_payload(record)
            material["boundary_version"] = scope.version
        result = await _call(
            bench,
            record.session_id,
            bot,
            [
                {"role": "system", "content": instructions},
                {"role": "user", "content": json.dumps(material, ensure_ascii=False)},
            ],
            operation="plan",
            json_mode=True,
            track_discussion_usage=False,
            timeout=900.0,
            checkpoint=False,
        )
        try:
            parsed = result.parsed if isinstance(result.parsed, dict) else _extract_json(result.text)
            if getattr(result, "finish_reason", "") == "length":
                errors = [
                    "SPEC 输出达到模型输出上限而被截断，JSON 不完整。"
                    "请使用紧凑 JSON，精简说明和重复来源，保留全部已批准功能、"
                    "验收标准及待定问题，重新输出完整的 {\"spec\": {...}} 对象，不能删除需求。"
                ]
                continue
            if not isinstance(parsed, dict):
                try:
                    json.loads(result.text or "")
                except json.JSONDecodeError as exc:
                    errors = [
                        f"SPEC 回复不是完整合法的 JSON 对象（第 {exc.lineno} 行第 {exc.colno} 列）。"
                        "请检查引号、逗号和括号，使用紧凑 JSON，"
                        "重新输出完整的 {\"spec\": {...}} 对象，保留全部已批准需求。"
                    ]
                else:
                    errors = ["SPEC 回复顶层必须是 JSON 对象 {\"spec\": {...}}，不能是数组、字符串或 null。"]
                continue
            spec = LeaderSpec.model_validate(parsed).spec
        except ValidationError as exc:
            errors = _schema_errors(exc, root_name="需求规格 SPEC")
            continue
        errors = check_spec(spec, []) + _spec_scope_errors(spec, record)
        if not errors:
            return spec
    raise ValidationFailed("Leader 的需求规格整理未通过校验：" + "、".join(errors[:5]))


def _design_task(bench, run_id: str):
    task = bench._discussion_design_tasks.get(run_id)
    return task if task is not None and not task.done() else None


def _design_gate_pending(run) -> bool:
    return any(
        gate.get("kind") == "DESIGN基线确认" and gate.get("status") == "pending"
        for gate in run.gates
    )


def _change_gate_pending(run) -> bool:
    return any(
        gate.get("kind") == "变更决定" and gate.get("status") == "pending"
        for gate in run.gates
    )


async def _execute_design_attempt(bench, record: DiscussionSession, run, attempt: int) -> None:
    """Run outside the per-session lock; every write is guarded by attempt identity."""
    owner = asyncio.current_task()

    async def watchdog() -> None:
        await asyncio.sleep(DESIGN_ATTEMPT_TIMEOUT_SECONDS)
        if bench._design_attempt_current(run, attempt):
            bench._fail_discussion_design(
                run, AgentOutputError("设计生成超过 10 分钟", category="timeout"), attempt=attempt
            )
            if owner is not None:
                owner.cancel()

    timer = asyncio.create_task(watchdog())
    try:
        if not run.artifacts.get("spec"):
            bench._set_design_progress(
                run,
                attempt=attempt,
                step="spec",
                message="Leader 正在整理结构化需求规格",
                reviews=[],
            )
            spec = await structure_spec(bench, record)
            if not bench.complete_discussion_spec(run, spec, attempt=attempt):
                raise asyncio.CancelledError()
        result = await bench.run_design(run)
        # Also covers scripted/test doubles that return a gate without using the
        # real run_design instrumentation.
        bench._finish_design_result(run, attempt, result)
        progress = run.artifacts.get("design_progress") or {}
        if progress.get("status") == "running":
            raise ValidationFailed("设计生成未产生确认关卡，请重试")
        bench._persist_snapshot(run)
    except asyncio.CancelledError:
        if (run.artifacts.get("design_progress") or {}).get("error_category") != "timeout":
            bench._fail_discussion_design(
                run,
                ValidationFailed("设计生成已中断；可以重新生成。已发出的上游请求可能仍会计费"),
                attempt=attempt,
            )
        raise
    except Exception as exc:  # The task owns the error; the HTTP request has already returned.
        bench._fail_discussion_design(run, exc, attempt=attempt)
    finally:
        timer.cancel()


def _discard_design_task(bench, run_id: str, task: asyncio.Task) -> None:
    # A cancelled old task must not remove the replacement registered under the same run.
    if bench._discussion_design_tasks.get(run_id) is task:
        bench._discussion_design_tasks.pop(run_id, None)


async def wait_discussion_design(bench, run_id: str) -> None:
    """Test/fixture synchronization point; production clients poll workflow progress."""
    task = bench._discussion_design_tasks.get(run_id)
    if task is not None:
        try:
            await task
        except asyncio.CancelledError:
            pass


async def prepare_design_run(
    bench, record: DiscussionSession, *, retry: bool = False
) -> tuple[str, bool]:
    """Return immediately with ``(run_id, started)``; only registration holds the lock."""
    run_id = run_id_for(record.session_id)
    locks = bench._discussion_plan_locks
    async with locks.setdefault(run_id, asyncio.Lock()):
        run = bench.runs.get(run_id)
        if run is None:
            run = bench.create_discussion_design_run(record, None, run_id)
        else:
            _ensure_binding(run, record)

        task = _design_task(bench, run_id)
        progress = run.artifacts.get("design_progress") or {}
        status = str(progress.get("status") or "")
        complete = bool(run.artifacts.get("plan")) or _design_gate_pending(run) or status == "awaiting_confirmation"
        if complete and (not retry or not run.artifacts.get("design_rewrite")):
            return run_id, False
        if (task is not None or status == "running") and not retry:
            return run_id, False
        if status == "blocked":
            pending_human = _design_gate_pending(run) or _change_gate_pending(run)
            if not retry or pending_human:
                return run_id, False
        if status == "failed" and not retry:
            return run_id, False

        # Cancellation is best effort and never awaited under the lock. Incrementing
        # the attempt immediately makes any late provider result harmless.
        if task is not None:
            task.cancel()
        attempt = bench.begin_discussion_design(run, record)
        task = asyncio.create_task(
            _execute_design_attempt(bench, record, run, attempt),
            name=f"discussion-design-{run_id}-attempt-{attempt}",
        )
        bench._discussion_design_tasks[run_id] = task
        task.add_done_callback(lambda done, rid=run_id: _discard_design_task(bench, rid, done))
        return run_id, True


async def set_planning_version(
    bench, record: DiscussionSession, version: int
) -> DiscussionSession:
    """Select the planning version before planning inputs are frozen.

    Existing sessions default to legacy version 1.  Once a version is bound to
    a run or planning has started, changing it is rejected so old/new prompts
    and artifacts can never be mixed.
    """
    if version not in {1, 2}:
        raise ValidationFailed(f"不支持的规划版本: {version}")
    if int(getattr(record, "planning_version", 1) or 1) == version:
        return record
    existing = bench.runs.get(run_id_for(record.session_id))
    if existing is not None:
        frozen = (
            existing.artifacts.get("plan")
            or existing.artifacts.get("planning_version")
            or (existing.artifacts.get("planning_v2") or {}).get("manifest_digest")
        )
        if frozen:
            raise ValidationFailed("规划版本已绑定到当前运行，不能中途切换或混用旧版与新版")
    from app.discussion.session_store import DiscussionSessionStore

    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        locked = await store.get_locked(record.session_id)
        updated = locked.model_copy(update={"planning_version": version})
        await store.save(updated)
        await session.commit()
    return updated


async def set_planning_protocol(bench, record: DiscussionSession, protocol: str) -> DiscussionSession:
    """Select planning protocol 2 or 2.1 before planning inputs are frozen.

    2.1 is explicit. Existing sessions stay on their integer planning version
    until this is called, and a frozen run cannot be upgraded in place.
    """
    if protocol not in {"2", "2.1"}:
        raise ValidationFailed(f"不支持的规划协议: {protocol}")
    current = str(getattr(record, "planning_protocol", "") or "")
    if current == protocol and (protocol != "2.1" or int(getattr(record, "planning_version", 1) or 1) == 2):
        return record
    existing = bench.runs.get(run_id_for(record.session_id))
    if existing is not None:
        frozen = (
            existing.artifacts.get("plan")
            or existing.artifacts.get("planning_version")
            or (existing.artifacts.get("planning_v2") or {}).get("manifest_digest")
        )
        if frozen:
            raise ValidationFailed("规划协议已绑定到当前运行，不能中途切换或把旧结果写入新协议")
    from app.discussion.session_store import DiscussionSessionStore

    updates = {"planning_protocol": protocol}
    if protocol == "2.1":
        updates["planning_version"] = 2
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        locked = await store.get_locked(record.session_id)
        updated = locked.model_copy(update=updates)
        await store.save(updated)
        await session.commit()
    return updated


def repository_analysis_policy() -> dict:
    from app.discussion.planning_v2 import repository_analysis_policy as policy

    return policy()


async def set_repository_authorization(
    bench,
    record: DiscussionSession,
    *,
    authorized: bool,
    actor: str,
    reason: str = "",
) -> DiscussionSession:
    """Persist the user's optional read-only repository analysis choice."""
    from app.discussion.session_store import DiscussionSessionStore

    policy = repository_analysis_policy()
    authorization = {
        "authorized": bool(authorized),
        "decision": "authorized" if authorized else "declined",
        "authorized_by": actor,
        "authorized_at": datetime.now(timezone.utc).isoformat(),
        "reason": str(reason or "").strip(),
        "project_id": record.project_id,
        **copy.deepcopy(policy),
    }
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        locked = await store.get_locked(record.session_id)
        updated = locked.model_copy(update={"repository_analysis_authorization": authorization})
        await store.save(updated)
        await session.commit()
    return updated


async def prepare_run(bench, record: DiscussionSession) -> str:
    """DESIGN 基线确认后，Leader 才把 SPEC/DESIGN 展开成工作包与任务（第 6 步）。"""
    run_id = run_id_for(record.session_id)
    locks = bench._discussion_plan_locks
    async with locks.setdefault(run_id, asyncio.Lock()):
        existing = bench.runs.get(run_id)
        if existing is None:
            raise ValidationFailed("需先完成设计规格整理与确认")
        _ensure_binding(existing, record)
        if existing.artifacts.get("plan"):
            return run_id
        if any(
            gate.get("kind") == "文档检查失败"
            and gate.get("status") == "pending"
            and (gate.get("payload") or {}).get("retry") == "plan"
            for gate in existing.gates
        ):
            raise ValidationFailed("任务计划校验失败；请在工作台查看错误并确认重试")
        if "DESIGN" not in (getattr(existing, "approved_baseline_hashes", None) or {}):
            raise ValidationFailed("需先确认设计规格基线")
        await bench._generate_plan(existing)
        bench._persist_snapshot(existing)
    return run_id

"""Bridge a human-approved discussion to the existing planning gate."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from graphlib import CycleError, TopologicalSorter

from pydantic import BaseModel, Field, ValidationError

from app.discussion.driver import _call, _extract_json, _load_bot_context, _system_for
from app.discussion.models import DiscussionSession
from app.docs.checks import (
    _INITIAL_WORKSPACE_FILES,
    _closed_loop_covers_test,
    _normalize_rel_path,
    _path_covered,
    _referenced_acceptance_files,
    check_acceptance_file_reachability,
    check_design,
    check_spec,
    check_task_acceptance,
    check_task_graph,
    check_work_packages,
)
from app.errors import AgentOutputError, ValidationFailed
from app.llm.providers import ScriptedProvider
from app.schemas.docs import DesignDoc, SpecDoc, TaskCard, TaskGraph, WorkPackage
from app.tools.sandbox import split_simple_command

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


def _close_acceptance_file_deadlocks(tasks: list[TaskCard]) -> None:
    """If an earlier task's acceptance runs a file a later task creates, fold that file into the earlier task.

    The model often splits impl/test as L1 then L2, then makes L1's pytest call L2's
    test file. Package retries keep failing on that shape; closing the loop here
    keeps a usable plan without another human click.
    """
    index = {task.code: i for i, task in enumerate(tasks)}
    produced_by: dict[str, list[str]] = {}
    for task in tasks:
        for path in [*task.write_set, *task.outputs]:
            rel = _normalize_rel_path(path)
            if rel:
                produced_by.setdefault(rel, []).append(task.code)
    for task in tasks:
        own = {_normalize_rel_path(path) for path in [*task.write_set, *task.outputs] if path and path.strip()}
        needed: list[str] = []
        for item in task.acceptance:
            needed.extend(_referenced_acceptance_files(item.cmd or []))
        for raw in needed:
            ref = _normalize_rel_path(raw)
            if not ref or _path_covered(ref, own | set(_INITIAL_WORKSPACE_FILES)):
                continue
            later_creators = [
                code
                for code in produced_by.get(ref, [])
                if code != task.code and index.get(code, -1) > index.get(task.code, -1)
            ]
            if not later_creators:
                continue
            if ref not in task.write_set:
                task.write_set = [*task.write_set, ref]
            if ref not in task.outputs:
                task.outputs = [*task.outputs, ref]
            own.add(ref)
            for creator_code in later_creators:
                creator = next(item for item in tasks if item.code == creator_code)
                creator.write_set = [path for path in creator.write_set if _normalize_rel_path(path) != ref]
                creator.outputs = [path for path in creator.outputs if _normalize_rel_path(path) != ref]
                if task.code not in creator.depends_on and creator_code not in task.depends_on:
                    creator.depends_on = [*creator.depends_on, task.code]
            produced_by[ref] = [task.code]


def _prepare_package_tasks(
    package: WorkPackage,
    batch: PackageTaskBatch,
    target: int,
    spec: SpecDoc,
    design: DesignDoc,
    allowed_packages: set[str],
    *,
    prior_tasks: list[TaskCard] | None = None,
) -> tuple[list[str], list[TaskCard]]:
    tasks = [task.model_copy(deep=True) for task in batch.tasks]
    errors: list[str] = []
    if len(tasks) < target:
        errors.append(f"当前 {len(tasks)} 个任务，至少需要 {target} 个")
    codes = [task.code for task in tasks]
    if len(set(codes)) != len(codes):
        errors.append("本地任务编号重复")
    modules = {module.code for module in design.modules}
    local = set(codes)
    prior_list = list(prior_tasks or [])
    prior_files = {
        _normalize_rel_path(path)
        for prev in prior_list
        for path in [*prev.write_set, *prev.outputs]
        if path and path.strip()
    }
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
        if task.kind == "impl" and task.write_set and prior_list:
            task_writes = {_normalize_rel_path(p) for p in task.write_set if p and p.strip()}
            task_sources = set(task.sources)
            for prev in prior_list:
                if prev.kind != "impl" or not prev.write_set:
                    continue
                prev_writes = {_normalize_rel_path(p) for p in prev.write_set if p and p.strip()}
                prev_sources = set(prev.sources)
                if task_writes and task_writes <= prev_writes and (not task_sources or task_sources <= prev_sources):
                    errors.append(
                        f"{task.code} 与已完成规划的实现任务 {prev.code} 重复写入相同文件（{', '.join(sorted(task_writes))}）"
                        "且未覆盖新功能；请勿重复实现已有文件，改为增量修改新增文件或编写独立测试/集成验证任务"
                    )
                    break
    for dep in batch.depends_on_packages:
        if dep not in allowed_packages:
            errors.append(f"{package.code} 引用了不存在或自身的工作包 {dep}")
    _close_acceptance_file_deadlocks(tasks)
    if not errors:
        errors.extend(check_acceptance_file_reachability(tasks, intra_package=True, prior_files=prior_files))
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
    known_sources = (
        {item.code for item in spec.features + spec.nonfunc}
        | {module.code for module in design.modules}
        | {item.code for item in design.interfaces}
        | {str(item.get("code")) for item in design.decisions if item.get("code")}
        | set(package.sources)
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


def _link_acceptance_file_dependencies(tasks: list[TaskCard], package_order: list[str]) -> None:
    """Wire dependencies when a later task's acceptance references a file produced earlier."""
    rank = {code: index for index, code in enumerate(package_order)}
    ordered = sorted(tasks, key=lambda task: (rank.get(task.parent, len(rank)), task.code))
    by_code = {task.code: task for task in ordered}
    own_files = {
        task.code: {_normalize_rel_path(p) for p in [*task.write_set, *task.outputs] if p and p.strip()}
        for task in ordered
    }

    def ancestors(start: str) -> set[str]:
        seen: set[str] = set()
        stack = list(by_code[start].depends_on)
        while stack:
            code = stack.pop()
            if code in seen or code not in by_code or code == start:
                continue
            seen.add(code)
            stack.extend(by_code[code].depends_on)
        return seen

    for index, later in enumerate(ordered):
        available = set(_INITIAL_WORKSPACE_FILES) | own_files[later.code]
        anc = ancestors(later.code)
        for code in anc:
            available.update(own_files[code])
        for check in later.acceptance:
            for ref in _referenced_acceptance_files(check.cmd):
                if _path_covered(ref, available):
                    continue
                producer = next(
                    (
                        earlier
                        for earlier in reversed(ordered[:index])
                        if _path_covered(ref, own_files[earlier.code])
                        and later.code not in ancestors(earlier.code)
                    ),
                    None,
                )
                if producer is not None:
                    later.depends_on = sorted(set(later.depends_on) | {producer.code})
                    available.update(own_files[producer.code])


def _normalized_acceptance_cmds(task: TaskCard) -> set[tuple[str, ...]]:
    cmds: set[tuple[str, ...]] = set()
    for check in task.acceptance:
        parts = split_simple_command(check.cmd or [])
        if parts:
            cmds.add(tuple(parts))
    return cmds


def _prune_redundant_empty_tasks(
    tasks: list[TaskCard],
    packages: list[WorkPackage],
) -> tuple[list[TaskCard], list[WorkPackage]]:
    """Drop empty-write-set test tasks whose commands are already run by a covering ancestor."""
    remaining = list(tasks)
    while len(remaining) > 1:
        by_code = {task.code: task for task in remaining}

        def ancestors(start: str) -> set[str]:
            seen: set[str] = set()
            stack = list(by_code[start].depends_on)
            while stack:
                code = stack.pop()
                if code in seen or code not in by_code or code == start:
                    continue
                seen.add(code)
                stack.extend(by_code[code].depends_on)
            return seen

        pruned_code = ""
        for task in remaining:
            if task.kind not in {"test", "integration"}:
                continue
            if task.write_set or task.outputs:
                continue
            anc_codes = ancestors(task.code)
            if not anc_codes:
                continue
            anc_tasks = [by_code[code] for code in anc_codes]
            task_cmds = _normalized_acceptance_cmds(task)
            anc_cmds = set().union(*(_normalized_acceptance_cmds(item) for item in anc_tasks))
            if task_cmds and not (task_cmds <= anc_cmds):
                continue
            test_covers = [
                item for item in anc_tasks if item.kind == "test" or _closed_loop_covers_test(item)
            ]
            if not test_covers:
                continue
            cover = max(
                test_covers,
                key=lambda item: (len(task_cmds & _normalized_acceptance_cmds(item)), item.code in task.depends_on),
            )
            for src in task.sources:
                if src not in cover.sources:
                    cover.sources.append(src)
            for other in remaining:
                if task.code in other.depends_on:
                    replaced: list[str] = []
                    for dep in other.depends_on:
                        if dep == task.code:
                            replaced.extend(task.depends_on)
                        else:
                            replaced.append(dep)
                    other.depends_on = list(dict.fromkeys(dep for dep in replaced if dep != other.code))
            pruned_code = task.code
            break
        if not pruned_code:
            break
        remaining = [task for task in remaining if task.code != pruned_code]
    active_parents = {task.parent for task in remaining if task.parent}
    active_packages = [pkg for pkg in packages if pkg.code in active_parents] or list(packages)
    return remaining, active_packages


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


def _target_tasks_for_package(bench, spec: SpecDoc, *, package_count: int = 1) -> int:
    plan_limits = bench.limits.get("plan") or {}
    configured_min = int(plan_limits.get("min_tasks_per_package") or 1)
    configured_max = int(plan_limits.get("max_tasks_per_package") or max(configured_min, 5))
    feature_count = len([f for f in spec.features if f.priority in {"P0", "P1"}])
    if feature_count <= 4:
        # Small projects: one closed-loop task (source + tests) is enough.
        target = max(configured_min, 1)
    elif package_count <= 1:
        target = max(configured_min, 2)
    elif feature_count <= 8:
        target = max(configured_min, 2)
    else:
        target = max(configured_min, min(3, configured_max))
    return min(target, configured_max)


async def generate(bench, record: DiscussionSession, *, spec=None, design=None, rewrite=None, work_packages=None):
    package = record.decision_package
    if record.status != "approved" or package is None:
        raise ValidationFailed("需先确认需求规格")
    initial = spec is None
    capacity = int(bench.limits["plan"]["capacity_points"])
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
                + check_design(target_design, target_spec, [])
                + check_work_packages(sketch, target_spec, target_design)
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
        target = _target_tasks_for_package(bench, spec, package_count=len(packages))
        package_instructions = _system_for(bot, memory, files, "leader_package_tasks.md")
        package_codes = {current.code for current in packages}
        module_deps = {module.code: set(module.depends_on) for module in design.modules}
        packages_by_module: dict[str, set[str]] = {}
        for current in packages:
            packages_by_module.setdefault(current.module, set()).add(current.code)

        async def generate_package(
            current: WorkPackage,
            prior: list[TaskCard],
            graph_feedback: list[str] | None = None,
        ):
            errors = list(graph_feedback or [])
            prior_summary = [
                {
                    "code": item.code,
                    "parent": item.parent,
                    "kind": item.kind,
                    "title": item.title,
                    "sources": list(item.sources),
                    "write_set": list(item.write_set),
                    "outputs": list(item.outputs),
                }
                for item in prior
            ]
            for attempt in range(3):
                logger.info("plan package %s attempt %s", current.code, attempt + 1)
                material = {
                    "approved_specification": package.body_md,
                    "spec": spec.model_dump(),
                    "design": design.model_dump(),
                    "package": current.model_dump(),
                    "work_packages": [item.model_dump() for item in packages],
                    "prior_tasks": prior_summary,
                    "target_count": target,
                    "capacity_points": capacity,
                    "schema": PackageTaskBatch.model_json_schema(),
                }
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
                    prior_tasks=prior,
                )
                if not errors:
                    logger.info("plan package %s done with %s tasks", current.code, len(prepared))
                    return current.code, prepared, list(batch.depends_on_packages)
            raise ValidationFailed(
                f"工作包 {current.code} 未通过校验：" + "、".join(errors[:5])
            )

        graph_feedback: list[str] = []
        assembled: TaskGraph | None = None
        last_errors: list[str] = []
        for _graph_try in range(2):
            all_tasks: list[TaskCard] = []
            package_deps: dict[str, list[str]] = {}
            seen_by_module: dict[str, list[str]] = {}
            for current in packages:
                code, prepared, _declared = await generate_package(current, all_tasks, graph_feedback)
                all_tasks.extend(prepared)
                # Package order follows the approved module graph and earlier
                # packages on the same module. Free-form declared package edges
                # caused cross-package cycles in practice.
                deps: set[str] = set()
                for dep_module in module_deps.get(current.module, set()):
                    deps.update(packages_by_module.get(dep_module, set()))
                deps.update(seen_by_module.get(current.module, []))
                deps.discard(code)
                package_deps[code] = sorted(dep for dep in deps if dep in package_codes)
                seen_by_module.setdefault(current.module, []).append(code)
            package_order = [item.code for item in packages]
            _expand_package_dependencies(package_deps, all_tasks)
            _serialize_write_conflicts(all_tasks, package_order)
            _link_acceptance_file_dependencies(all_tasks, package_order)
            all_tasks, active_packages = _prune_redundant_empty_tasks(all_tasks, packages)
            graph = TaskGraph(tasks=all_tasks, work_packages=active_packages, capacity=capacity)
            modules = {module.code for module in design.modules}
            errors = [
                f"{task.code} 的所属模块无效或缺少来源"
                for task in graph.tasks
                if task.module not in modules or not task.sources
            ]
            errors += check_task_graph(graph, spec, design, capacity)
            if not errors:
                assembled = graph
                break
            last_errors = errors
            graph_feedback = errors
        else:
            raise ValidationFailed("Leader 的任务计划未通过校验：" + "、".join(last_errors[:5]))
        if initial:
            return LeaderPlan(spec=spec, design=design, plan=assembled)
        return assembled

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
    for _ in range(2):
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
            continue
        graph = TaskGraph(tasks=batch.tasks, work_packages=packages, capacity=capacity)
        modules = {module.code for module in design.modules}
        errors = [
            f"{task.code} 的所属模块无效或缺少来源"
            for task in graph.tasks
            if task.module not in modules or not task.sources
        ]
        errors += check_task_graph(graph, spec, design, capacity)
        if not errors:
            if initial:
                return LeaderPlan(spec=spec, design=design, plan=graph)
            return graph
    raise ValidationFailed("Leader 的任务计划未通过校验：" + "、".join(errors[:5]))


def _ensure_binding(existing, record: DiscussionSession) -> None:
    """A deterministic run_id is only reusable for the same project and session."""
    if getattr(existing, "project_id", "") != record.project_id:
        raise ValidationFailed("讨论会话与既有计划运行的所属项目不一致")
    linked = (getattr(existing, "artifacts", None) or {}).get("discussion_session_id")
    if linked and str(linked) != record.session_id:
        raise ValidationFailed("既有计划运行绑定了其它讨论会话")


async def structure_spec(bench, record: DiscussionSession) -> SpecDoc:
    """Leader structures the approved markdown specification into SPEC (no design)."""
    package = record.decision_package
    if record.status != "approved" or package is None:
        raise ValidationFailed("需先确认需求规格")
    bot, memory, files = await _load_bot_context(bench, record, record.leader_bot_id)
    instructions = _system_for(bot, memory, files, "leader_spec.md")
    errors: list[str] = []
    for _ in range(2):
        result = await _call(
            bench,
            record.session_id,
            bot,
            [
                {"role": "system", "content": instructions},
                {"role": "user", "content": json.dumps(
                    {
                        "approved_specification": package.body_md,
                        "schema": LeaderSpec.model_json_schema(),
                        "validation_feedback": errors,
                    }, ensure_ascii=False,
                )},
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
        errors = check_spec(spec, [])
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

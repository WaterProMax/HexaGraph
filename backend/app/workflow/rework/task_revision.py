"""Bounded task-card proposals. A proposal never adopts or executes a plan."""
from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.execution.baseline import hash_artifact
from app.schemas.common import AcceptanceCheck
from app.schemas.docs import TaskCard, TaskGraph
from app.tools.sandbox import command_allowed
from app.workflow.rework.test_drafts import PreparedTest, prepare_drafts


class ContractRepair(BaseModel):
    """A follow-up for a missing interface, without reopening completed work."""
    model_config = ConfigDict(extra="forbid")
    path: str
    test_file: str
    description: str = Field(min_length=12, max_length=4000)


class ProviderRepair(ContractRepair):
    interface: str


class TaskRevisionPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_code: str
    expected_card_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    description: str | None = Field(default=None, max_length=12000)
    write_set: list[str] | None = Field(default=None, max_length=40)
    input_file: str | None = None
    provider_repair: ProviderRepair | None = None
    contract_repair: ContractRepair | None = None
    wait_for_repair: str | None = None
    prepared_test: PreparedTest | None = None
    acceptance: list[AcceptanceCheck] | None = Field(default=None, max_length=12)


class TaskRevisionProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int
    expected_plan_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    problem_ids: list[str] = Field(min_length=1, max_length=10)
    patches: list[TaskRevisionPatch] = Field(min_length=1, max_length=10)
    selected_gap_tasks: list[str] = Field(default_factory=list, max_length=10)
    reason: str = Field(min_length=1, max_length=4000)


def carry_unchanged_credits(run: Any, old_plan: dict, new_plan: dict, *, confirmed: bool = False) -> None:
    old_hash, new_hash = hash_artifact(old_plan), hash_artifact(new_plan)
    old_cards = {card["code"]: card for card in old_plan.get("tasks", [])}
    new_cards = {card["code"]: card for card in new_plan.get("tasks", [])}
    credits: dict[str, int] = {}
    for item in run.artifacts.get("task_budget_extensions", []):
        if item.get("plan_hash") == old_hash:
            code = item["task_code"]
            credits[code] = credits.get(code, 0) + int(item.get("additional_tokens") or 0)
    for code, amount in credits.items():
        unchanged = old_cards.get(code) == new_cards.get(code)
        if amount and code in new_cards and code in old_cards and (unchanged or confirmed):
            run.artifacts.setdefault("task_budget_extensions", []).append({
                "task_code": code, "additional_tokens": amount, "plan_hash": new_hash,
                "actor": "owner", "carried_from_plan": old_hash,
                "reason": "任务卡未变，沿用原额度" if unchanged else "人工确认沿用同一任务原额度，累计消耗不变",
            })


def test_command(path: str) -> list[str]:
    if path.endswith(".py"):
        return ["python", "-m", "pytest", path]
    if path.endswith((".js", ".mjs", ".cjs")):
        return ["node", "--test", path]
    raise ValueError("请指定 JS 或 Python 测试文件")


def test_command_equivalent(existing: list[str], test_file: str) -> bool:
    """Match exact test commands or the known single ``-q`` pytest form.

    This is intentionally narrow: same executor, same single target, and only
    an optional ``-q`` immediately after ``pytest`` before the target.
    """
    canonical = test_command(test_file)
    if list(existing) == canonical:
        return True
    if test_file.endswith(".py"):
        return list(existing) == [*canonical[:3], "-q", canonical[3]]
    return False


def _unique_checks(checks: list[AcceptanceCheck]) -> list[AcceptanceCheck]:
    # Merge command repeats without losing distinct assertions or trace sources.
    groups: dict[tuple, list] = {}
    for check in checks:
        groups.setdefault(tuple(check.cmd), []).append(check)
    return [AcceptanceCheck(cmd=list(cmd),
                            pass_criteria="；".join(dict.fromkeys(c.pass_criteria for c in group)),
                            from_criterion="；".join(dict.fromkeys(c.from_criterion for c in group)))
            for cmd, group in groups.items()]


def _safe_file(raw: str, *, test: bool = False) -> None:
    path = PurePosixPath(raw)
    roots = {"test", "tests"} if test else {"src", "pages", "miniprogram", "components"}
    suffixes = {".js", ".mjs", ".cjs", ".py", ".ts"}
    if not test:
        suffixes.update({".tsx", ".jsx", ".vue", ".css", ".wxss", ".wxml"})
    if (path.as_posix() != raw or len(path.parts) < 2 or path.parts[0] not in roots
            or any(part.startswith(".") or part.lower() == "node_modules" or part.endswith((" ", ".")) for part in path.parts)
            or any(char in raw for char in "*?[]:\\\0") or path.suffix not in suffixes):
        raise ValueError(f"需要项目内明确的{'测试' if test else '源码'}文件：{raw}")


def _owner(run: Any, card: TaskCard, path: str, *, direct: bool) -> TaskCard:
    _safe_file(path)
    pending, seen, owners = list(card.depends_on), set(), []
    while pending:
        code = pending.pop()
        if code in seen:
            continue
        seen.add(code)
        task = run.tasks[code]
        upstream = TaskCard.model_validate(task["card"])
        if path in upstream.outputs and path in upstream.write_set and task["state"] == "done":
            owners.append(upstream)
        if not direct:
            pending.extend(upstream.depends_on)
    if len(owners) != 1:
        raise ValueError(f"{path} 必须由唯一已完成的上游任务交付")
    return owners[0]


def _provider_card(run: Any, graph: TaskGraph, card: TaskCard, spec: ProviderRepair) -> TaskCard:
    provider = _owner(run, card, spec.path, direct=False)
    contract = next((i for i in run.artifacts["design"]["interfaces"] if i["code"] == spec.interface), {})
    if (spec.interface not in card.sources or contract.get("provider") != provider.module
            or card.module not in contract.get("consumers", []) or provider.role != "coder"):
        raise ValueError("补修接口必须与设计中的提供方、消费方及当前任务来源一致")
    _safe_file(spec.test_file, test=True)
    if any(spec.test_file in other.write_set or (
            spec.interface in other.sources and other.module == provider.module and other.kind == "impl"
    ) for other in graph.tasks):
        raise ValueError("已有接口实现任务或测试文件负责人，请核实原任务，勿重复创建")
    code = provider.code + "-R1"
    if any(t.code == code for t in graph.tasks):
        raise ValueError("已有上游补修任务，请审查原补修结果")
    return TaskCard(code=code, parent=provider.parent, module=provider.module, role="coder", kind="impl",
                    sources=[provider.module, spec.interface], depends_on=[provider.code],
                    title=f"补齐 {provider.module} 的 {spec.interface} 接口，供 {card.code} 调用",
                    inputs=[spec.path], write_set=[spec.path, spec.test_file], outputs=[spec.path, spec.test_file],
                    description=spec.description, points=1, priority=card.priority, budget=provider.budget,
                    acceptance=[*provider.acceptance, AcceptanceCheck(cmd=test_command(spec.test_file),
                        pass_criteria="新增接口行为与原接口回归均通过", from_criterion=spec.interface)])


def _contract_card(run: Any, graph: TaskGraph, card: TaskCard, spec: ContractRepair) -> TaskCard:
    """Keep integration/test consumers read-only. Repair the actual producer."""
    if not card.acceptance:
        raise ValueError("集成任务缺少可验证的验收条件")
    if card.role not in {"tester", "coder"}:
        raise ValueError("接口纠偏只能由直接消费验证任务或编程任务提出")
    owner = _owner(run, card, spec.path, direct=True)
    shared = set(card.sources) & set(owner.sources)
    interfaces = {i["code"] for i in run.artifacts["design"]["interfaces"]}
    if owner.role != "coder" or owner.kind != "impl" or not (shared & (interfaces | {owner.module})):
        raise ValueError("需要能核实共同模块或接口的唯一开发任务")
    _safe_file(spec.test_file, test=True)
    code = owner.code + "-R1"
    existing = next((c for c in graph.tasks if c.code == code), None)
    if (existing and code not in run.tasks and existing.inputs == [spec.path]
            and existing.write_set == [spec.path, spec.test_file] and existing.description == spec.description
            and existing.sources == owner.sources):
        # Only an identical, uncommitted fix from this very draft can be shared.
        return existing
    if existing or any(spec.test_file in c.write_set for c in graph.tasks):
        raise ValueError("上游补修或回归测试已存在，请核对已有补修任务")
    if not owner.acceptance:
        raise ValueError("原任务缺少可回归的验收条件")
    check = AcceptanceCheck(cmd=test_command(spec.test_file), pass_criteria="接口兼容性与原有行为回归均通过",
                            from_criterion=card.acceptance[0].from_criterion)
    return TaskCard(code=code, parent=owner.parent, module=owner.module, role="coder", kind="impl",
                    sources=owner.sources, depends_on=[owner.code], inputs=[spec.path],
                    title=f"修复 {owner.code} 的接口兼容性，供 {card.code} 验证",
                    description=spec.description, write_set=[spec.path, spec.test_file], outputs=[spec.path, spec.test_file],
                    points=1, priority=card.priority, budget=owner.budget, acceptance=[*owner.acceptance, check])


def existing_repairs(run: Any, card: TaskCard) -> list[str]:
    """Only reuse an unfinished fix of a proven ancestor on the same feature and interface."""
    if card.role != "tester":
        return []
    ancestors, pending = set(), list(card.depends_on)
    while pending:
        code = pending.pop()
        if code in ancestors:
            continue
        ancestors.add(code)
        pending.extend(run.tasks.get(code, {}).get("card", {}).get("depends_on", []))
    contracts = {i["code"] for i in run.artifacts["design"]["interfaces"]}
    features = {i["code"] for i in run.artifacts.get("spec", {}).get("features", [])}
    result = []
    for code, task in run.tasks.items():
        candidate = task.get("card") or {}
        if code in ancestors or task.get("state") == "done" or candidate.get("role") != "coder":
            continue
        shared = set(card.sources) & set(candidate.get("sources", []))
        if not shared & contracts or not shared & features:
            continue
        for dep in candidate.get("depends_on", []):
            if (dep in ancestors and code == dep + "-R1"
                    and set(candidate["inputs"]) & set(candidate["write_set"]) & set(run.tasks[dep]["card"]["outputs"])):
                result.append(code)
    return result


def revise_card(bench: Any, card: TaskCard, patch: TaskRevisionPatch, *, run: Any = None, provider: TaskCard | None = None) -> tuple[TaskCard, list[dict]]:
    if patch.task_code != card.code or patch.expected_card_hash != hash_artifact(card.model_dump()):
        raise ValueError(f"{card.code} 任务卡已改变，请刷新后重新提出修订")
    changes = patch.model_dump(exclude={"task_code", "expected_card_hash", "input_file", "provider_repair", "contract_repair", "wait_for_repair", "prepared_test"}, exclude_none=True)
    if patch.wait_for_repair:
        if run is None or patch.wait_for_repair not in existing_repairs(run, card):
            raise ValueError("只能等待同一需求与接口下已批准的上游补修")
        changes["depends_on"] = [*card.depends_on, patch.wait_for_repair]
    if patch.input_file:
        if run is None or patch.input_file not in card.inputs or card.role != "coder":
            raise ValueError("只能申请当前开发任务直接依赖的输入文件")
        _owner(run, card, patch.input_file, direct=True)
        changes["write_set"] = list(dict.fromkeys([*changes.get("write_set", card.write_set), patch.input_file]))
    repair = patch.provider_repair or patch.contract_repair
    if repair:
        if not provider:
            raise ValueError("请在完整任务图中检查上游补修")
        changes["depends_on"] = [*card.depends_on, provider.code]
        changes["inputs"] = list(dict.fromkeys([*card.inputs, repair.path]))
    if patch.acceptance is not None or patch.input_file or repair:
        checks = card.acceptance if patch.acceptance is None else patch.acceptance
        changes["acceptance"] = [check.model_dump() for check in _unique_checks(checks)]
    if not changes or not str(changes.get("description", card.description)).strip():
        raise ValueError("必须提供具体的任务修订内容")
    if "write_set" in changes:
        if not set(card.write_set) <= set(changes["write_set"]):
            raise ValueError("局部修订不能删除原有产物的写入范围")
        for raw in sorted(set(changes["write_set"]) - set(card.write_set)):
            if raw != patch.input_file:
                _safe_file(raw, test=True)
                # Existing tests are often owned through acceptance + write_set only.
                # Order every completed writer and let the full graph reject cycles.
                if run is not None and any(raw in check.cmd for check in (patch.acceptance or card.acceptance)):
                    for code, task in run.tasks.items():
                        owner = task["card"]
                        if task.get("state") != "done" or raw not in owner["write_set"]:
                            continue
                        if raw in owner["outputs"] or any(raw in c["cmd"] for c in owner["acceptance"]):
                            deps = changes.setdefault("depends_on", list(card.depends_on))
                            if code not in deps:
                                deps.append(code)
    result = TaskCard.model_validate({**card.model_dump(), **changes})
    for check in result.acceptance:
        if not command_allowed(list(check.cmd), bench._whitelist(), bench._forbidden()):
            raise ValueError(f"修订后的验收命令仍不受支持：{check.cmd}")
        if list(check.cmd[:2]) == ["node", "--test"]:
            if len(check.cmd) < 3 or any(path not in result.write_set for path in check.cmd[2:]):
                raise ValueError("Node 行为测试必须指向明确获准的测试文件")
    if not result.acceptance:
        raise ValueError("任务必须保留可执行验收")
    diff = [{"field": key, "before": card.model_dump()[key], "after": result.model_dump()[key]}
            for key in changes if card.model_dump()[key] != result.model_dump()[key]]
    if not diff or (all(c["field"] == "acceptance" for c in diff)
                    and _unique_checks(card.acceptance) == result.acceptance):
        raise ValueError("任务卡没有发生实际修改")
    return result, diff


def build_revision(bench: Any, run: Any, graph: TaskGraph, patch: TaskRevisionPatch, reason: str) -> list[dict]:
    original = next((c for c in graph.tasks if c.code == patch.task_code), None)
    if not original:
        raise ValueError("目标任务不存在")
    if sum(item is not None for item in (patch.input_file, patch.provider_repair, patch.contract_repair, patch.wait_for_repair)) > 1:
        raise ValueError("一次只能指定一种上游修订方式")
    provider = _provider_card(run, graph, original, patch.provider_repair) if patch.provider_repair else None
    if patch.contract_repair:
        provider = _contract_card(run, graph, original, patch.contract_repair)
    revised, diff = revise_card(bench, original, patch, run=run, provider=provider)
    graph.tasks = [revised if c.code == revised.code else c for c in graph.tasks]
    changes = []
    if provider and not any(c.code == provider.code for c in graph.tasks):
        if not all(command_allowed(list(c.cmd), bench._whitelist(), bench._forbidden()) for c in provider.acceptance):
            raise ValueError("上游补修验收命令不受支持")
        graph.tasks.append(provider)
        changes.append({"task_code": provider.code, "title": provider.title, "before": [], "after": provider.depends_on,
                        "added": provider.depends_on, "removed": [], "reason": reason,
                        "field_changes": [{"field": "new_task", "before": "未安排兼容性补修" if patch.contract_repair else "未安排接口实现", "after": provider.model_dump()}]})
    changes.append({"task_code": revised.code, "title": revised.title, "before": original.depends_on,
                    "after": revised.depends_on, "added": [dep for dep in revised.depends_on if dep not in original.depends_on], "removed": [],
                    "reason": reason, "field_changes": diff})
    return changes


def current_issue(run: Any, problem: Any, code: str) -> bool:
    """Rebase only through approved, contract-preserving PLAN transitions."""
    from app.workflow.plan_lineage import approved_plan_path

    task = run.tasks.get(code) or {}
    if problem.source_attempt and problem.source_attempt != (task.get("attempt") or {}).get("attempt_id"):
        return False
    return approved_plan_path(run, dict(problem.baseline_hashes), code=code, unchanged=True) is not None


def _unstarted(task: dict) -> bool:
    return (task.get("state") in {"pending", "ready"} and not task.get("attempt")
            and not task.get("attempt_history") and not int(task.get("tokens_used") or 0))


def _preflight_missing_paths(bench: Any, run: Any, graph: TaskGraph) -> dict[str, list[str]]:
    from app.docs.checks import plan_preflight_diagnostics

    result: dict[str, list[str]] = {}
    for finding in plan_preflight_diagnostics(graph, bench.plan_preflight_root(run)):
        if finding.get("severity") != "error" or finding.get("code") != "missing_plan_output":
            continue
        code, path = str(finding.get("task") or ""), str(finding.get("path") or "")
        if not code or not path:
            continue
        paths = result.setdefault(code, [])
        if path not in paths:
            paths.append(path)
    return result


def revision_options(bench: Any, run: Any, problem: Any, graph: TaskGraph | None = None) -> dict[str, Any]:
    """Read-only context for the normal page's explicit revision editor."""
    if graph is None:
        graph = TaskGraph.model_validate(run.artifacts.get("plan") or {})
    missing = _preflight_missing_paths(bench, run, graph)
    focus = {ref.id for ref in problem.source_refs if ref.kind == "task" and ref.id in run.tasks}
    cards: dict[str, dict[str, Any]] = {}
    for code in sorted(focus | {code for code in missing if code in run.tasks}):
        task = run.tasks.get(code) or {}
        card = task.get("card")
        if isinstance(card, dict) and card:
            cards[code] = {
                "expected_card_hash": hash_artifact(card), "card": card,
                "missing_paths": list(missing.get(code) or []),
            }
    pending: list[dict[str, Any]] = []
    for code, task in run.tasks.items():
        if not _unstarted(task) or code not in missing:
            continue
        card = task.get("card")
        if not isinstance(card, dict) or not card:
            continue
        pending.append({
            "task_code": code, "title": str(card.get("title") or ""),
            "expected_card_hash": hash_artifact(card),
            "description": str(card.get("description") or ""),
            "write_set": list(card.get("write_set") or []),
            "acceptance": list(card.get("acceptance") or []),
            "missing_paths": list(missing[code]),
        })
    return {"cards": cards, "pending_gap_candidates": pending}


def _draft(bench: Any, run: Any, patches: list[TaskRevisionPatch], reasons: dict[str, str], *,
           selected_gap_tasks: list[str] | None = None) -> tuple[TaskGraph, list[dict]]:
    graph = TaskGraph.model_validate(run.artifacts["plan"])
    selected = list(selected_gap_tasks or [])
    if len(selected) != len(set(selected)):
        raise ValueError("同一待开始任务不能重复选择")
    if not set(selected) <= {patch.task_code for patch in patches}:
        raise ValueError("每个显式选择的待开始缺口任务都必须提供对应的修订项")
    selected_set = set(selected)
    gap_paths = _preflight_missing_paths(bench, run, graph)
    changes = []
    main_codes: list[str] = []
    for patch in patches:
        task = run.tasks.get(patch.task_code) or {}
        state = task.get("state")
        if state in {"failed", "needs_human"}:
            main_codes.append(patch.task_code)
        elif state in {"pending", "ready"}:
            if patch.task_code not in selected_set:
                raise ValueError("待开始任务只能按整计划预检缺口逐项显式选择后补充修订")
            if not _unstarted(task):
                raise ValueError("只能补充尚未开始的待执行任务")
            allowed_paths = set(gap_paths.get(patch.task_code) or [])
            if not allowed_paths:
                raise ValueError("该待开始任务不属于整计划预检指出的同级缺口")
            if (patch.acceptance is not None or patch.prepared_test is not None or patch.input_file
                    or patch.provider_repair is not None or patch.contract_repair is not None
                    or patch.wait_for_repair is not None):
                raise ValueError("待开始任务缺口只允许补充必要的测试文件写入范围和任务说明")
            card = TaskCard.model_validate(task.get("card") or {})
            if patch.write_set is None:
                raise ValueError("待开始任务缺口必须补充预检指出的测试文件")
            added = set(patch.write_set) - set(card.write_set)
            if not added or not added <= allowed_paths:
                raise ValueError("待开始任务缺口只能追加整计划预检指出的测试文件路径")
            for raw in sorted(added):
                _safe_file(raw, test=True)
            if not patch.description or patch.description.strip() == card.description.strip():
                raise ValueError("待开始任务缺口必须补充对应的任务说明")
        else:
            raise ValueError("此入口仅修订已停止的失败任务或显式选择的待开始缺口任务")
        changes.extend(build_revision(bench, run, graph, patch, reasons[patch.task_code]))
    if selected_set != (set(selected) & {p.task_code for p in patches}):
        raise ValueError("待开始缺口选择无效")
    if not main_codes:
        raise ValueError("局部修订必须从与问题关联的已停止失败任务开始")
    if selected_set - {p.task_code for p in patches if (run.tasks.get(p.task_code) or {}).get("state") in {"pending", "ready"}}:
        raise ValueError("selected_gap_tasks 只能列出待开始缺口任务")
    # Apply shared barriers after all optimistic card checks, irrespective of patch order.
    by_code = {c.code: c for c in graph.tasks}
    barriers = {p.task_code: by_code[next(dep for dep in by_code[p.task_code].depends_on if dep not in run.tasks)] for p in patches if p.contract_repair}
    for patch in patches:
        if not patch.contract_repair:
            continue
        path = patch.contract_repair.path
        repair = barriers[patch.task_code]
        for change in changes:
            card = by_code[change["task_code"]]
            if (card.code not in reasons or path not in card.inputs or repair.code in card.depends_on
                    or repair.depends_on[0] not in card.depends_on):
                continue
            before = list(card.depends_on)
            card.depends_on = [*before, repair.code]
            change["after"] = card.depends_on
            change["added"].append(repair.code)
            dep = next((field for field in change["field_changes"] if field["field"] == "depends_on"), None)
            if dep:
                dep["after"] = card.depends_on
            else:
                change["field_changes"].append({"field": "depends_on", "before": before, "after": card.depends_on})
    errors = bench._check_plan_doc(run, graph)
    if errors:
        raise ValueError("局部修订未通过计划检查：" + "；".join(errors[:5]))
    return graph, changes


async def _requests(bench: Any, run: Any):
    from app.workflow.rework.repository import ProblemRepository

    pending = [g["payload"] for g in run.gates if g["kind"] == "重排提案" and g["status"] == "pending"
               and (g.get("payload") or {}).get("problem_id") and g["payload"].get("local_revision_required")]
    if not pending:
        return []
    async with bench.db_session() as session:
        issues = {p.problem_id: p for p in await ProblemRepository(session).list(run.id, include_closed=False)}
    result = []
    for payload in pending:
        code = payload.get("task")
        issue = issues.get(payload["problem_id"])
        task = run.tasks.get(code) or {}
        request = task.get("revision_request") or {}
        if (not issue or issue.kind != "plan_gap" or issue.latest_execution_id
                or issue.workflow_state not in {"needs_decision", "planned"}
                or task.get("state") not in {"failed", "needs_human"} or not request.get("patch")
                or not any(ref.kind == "task" and ref.id == code for ref in issue.source_refs)
                or not current_issue(run, issue, code)):
            continue
        try:
            patch = TaskRevisionPatch.model_validate(request["patch"])
        except ValueError:
            continue
        if patch.task_code == code:
            result.append((issue.problem_id, patch, str(request.get("reason") or issue.detail)[:4000]))
    return result


async def stage_revision_batch(bench: Any, run: Any) -> dict | None:
    """Called at a scheduler boundary. Never approve, enqueue execution or edit the live PLAN."""
    from app.workflow.rework.service import ReworkInvalid

    if not any(g["status"] == "pending" and g["kind"] == "重排提案" for g in run.gates):
        return None
    async with bench._run_locks.write_scope(run.id):
        queue = getattr(bench, "_rework_decision_queue", None)
        if ((queue and queue.has_pending(run.id)) or run.status == "terminated"
                or any(t["state"] in {"running", "verifying"} for t in run.tasks.values())
                or any(c["status"] == "pending" for c in run.artifacts.get("workflow_candidates", {}).values())):
            return None
        requests = await _requests(bench, run)
        if len(requests) < 2 and not any(
            p.contract_repair or p.provider_repair or p.wait_for_repair
            or (run.tasks[p.task_code].get("revision_request") or {}).get("regression_tests")
            or (p.task_code.endswith("-R1") and p.write_set) for _, p, _ in requests
        ):
            return None
        for pid, patch, reason in requests:
            try:
                return await propose_revision(bench, run, TaskRevisionProposal(
                    expected_revision=run.revision, expected_plan_hash=hash_artifact(run.artifacts["plan"]),
                    problem_ids=[pid], patches=[patch], reason=reason), actor="system")
            except (ReworkInvalid, ValueError):
                continue
    return None


async def propose_revision(bench: Any, run: Any, body: TaskRevisionProposal, *, actor: str) -> dict[str, Any]:
    from app.workflow.rework.repository import ProblemRepository
    from app.workflow.rework.service import ReworkConflict, ReworkInvalid

    if any(key not in run.artifacts for key in ("plan", "spec", "design")):
        raise ReworkInvalid("局部修订需要完整的需求、设计与任务计划基线")
    if run.revision != body.expected_revision or hash_artifact(run.artifacts["plan"]) != body.expected_plan_hash:
        raise ReworkConflict("运行或计划已改变，请刷新后重新生成候选")
    if any(t.get("state") in {"running", "verifying"} for t in run.tasks.values()):
        raise ReworkConflict("本批任务尚未结束，请等待停止后生成局部候选")
    if any(c.get("status") == "pending" for c in (run.artifacts.get("workflow_candidates") or {}).values()):
        raise ReworkConflict("已有待确认候选，请先审查或驳回，再提出新的局部修订")
    codes = {patch.task_code for patch in body.patches}
    if len(codes) != len(body.patches):
        raise ReworkInvalid("同一任务不能重复修订")
    if len(body.selected_gap_tasks) != len(set(body.selected_gap_tasks)):
        raise ReworkInvalid("同一待开始缺口任务不能重复选择")
    if not set(body.selected_gap_tasks) <= codes:
        raise ReworkInvalid("每个显式选择的待开始缺口任务都必须提供对应的修订项")
    main_codes = {
        patch.task_code for patch in body.patches
        if (run.tasks.get(patch.task_code) or {}).get("state") in {"failed", "needs_human"}
    }
    pending_codes = codes - main_codes
    if not main_codes:
        raise ReworkInvalid("局部修订必须从与问题关联的已停止失败任务开始")
    if not set(body.selected_gap_tasks) <= pending_codes:
        raise ReworkInvalid("selected_gap_tasks 只能列出待开始缺口任务")
    async with bench.db_session() as session:
        problems = [await ProblemRepository(session).get(pid) for pid in body.problem_ids]
    covered = set()
    for problem in problems:
        refs = {ref.id for ref in problem.source_refs if ref.kind == "task"}
        if problem.run_id != run.id or problem.workflow_state in {"resolved", "rejected", "accepted_risk"} or not refs & main_codes:
            raise ReworkInvalid("问题必须属于本次运行且明确关联主修订任务")
        covered |= refs & main_codes
    if covered != main_codes:
        raise ReworkInvalid("每一项主修订都必须关联本次问题")
    for problem in problems:
        for ref in problem.source_refs:
            if ref.kind == "task" and ref.id in main_codes and not current_issue(run, problem, ref.id):
                raise ReworkConflict(f"{ref.id} 已更换尝试或上游契约，请基于当前任务重新诊断")
    patches, ids = list(body.patches), list(body.problem_ids)
    reasons = dict.fromkeys(codes, body.reason)
    try:
        graph, changes = _draft(bench, run, patches, reasons, selected_gap_tasks=body.selected_gap_tasks)
    except ValueError as exc:
        raise ReworkInvalid(str(exc)) from exc
    for pid, patch, reason in await _requests(bench, run):
        if pid in ids or patch.task_code in codes or max(len(ids), len(patches)) >= 10:
            continue
        try:
            graph, changes = _draft(bench, run, [*patches, patch], {**reasons, patch.task_code: reason},
                                    selected_gap_tasks=body.selected_gap_tasks)
        except ValueError:
            # Keep a conflicting request visible and never supersede its gate.
            continue
        patches.append(patch)
        reasons[patch.task_code] = reason
        codes.add(patch.task_code)
        ids.append(pid)
    try:
        drafts = prepare_drafts(bench.run_directory(run) / "wt", {c.code: c for c in graph.tasks}, patches, changes)
    except (ValueError, OSError) as exc:
        raise ReworkInvalid(str(exc)) from exc
    candidate = bench._create_candidate(run, {"plan": graph.model_dump()}, ["PLAN"], source_kind="rework", prepared_tests=drafts,
                                        mode="task_revision", affected={c["task_code"] for c in changes}, rework_problem_id=body.problem_ids[0])
    candidate.update(task_revision_changes=changes, related_problem_ids=ids, proposed_by=actor)
    for problem_id in ids:
        run.artifacts.setdefault("rework_candidate_links", {})[problem_id] = candidate["candidate_id"]
    for gate in run.gates:
        if (gate.get("payload") or {}).get("candidate_id") == candidate["candidate_id"]:
            gate["payload"].update(local_revision_required=True, problem_id=body.problem_ids[0],
                                   revision_tasks=[item["task_code"] for item in changes], related_problem_ids=ids)
        payload = gate.get("payload") or {}
        if (gate["kind"] == "重排提案" and gate["status"] == "pending" and payload.get("task") in codes
                and (not payload.get("problem_id") or payload["problem_id"] in ids)):
            gate.update(status="superseded", decision={"superseded_by": candidate["candidate_id"]})
    bench.emit(run, "rework.task_revision_proposed", candidate["candidate_id"], {"tasks": sorted(codes), "problems": ids}, actor)
    bench._persist_snapshot(run)
    return {"candidate_id": candidate["candidate_id"], "changes": changes, "adopted": False, "executed": False}

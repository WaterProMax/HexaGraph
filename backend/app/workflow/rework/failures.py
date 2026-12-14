"""Bridge real execution failures and historical failed runs into rework."""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any

from app.execution.run_profile import run_approved_baseline_hashes
from app.schemas.docs import DesignDoc, TaskGraph
from app.schemas.rework import ArtifactRef, ProblemCreate
from app.workflow.rework.plan_repair import repair_plan_dependencies
from app.workspace.atomic import write_text_atomic

_TIMEOUT_RECOVERY_PHASES = {"executing_tasks", "preparing_environment", "assigning_bots", "freezing_bot_pins"}


def _budget_diagnostic(bench: Any, run: Any, evidence: Path, phase: str, error_type: str) -> bool:
    """Only a trusted controller traceback proves a model-budget interruption."""
    if error_type not in {"LocalRunError", "AutomationError"} or phase not in {
        "executing_tasks", "preparing_environment", "assigning_bots", "freezing_bot_pins", "accepting",
    }:
        return False
    path = evidence.resolve()
    expected = (Path(bench.data_dir) / "diagnostics" / f"automation-{run.id}.log").resolve()
    frozen = (bench.run_directory(run) / "evidence" / "failures").resolve()
    if path != expected and not (path.parent == frozen and path.name.startswith("automation-budget-")):
        return False
    try:
        if path.stat().st_size > 1_000_000:
            return False
        content = path.read_text(encoding="utf-8")
        if path != expected and path.name != f"automation-budget-{hashlib.sha256(content.encode()).hexdigest()}.log":
            return False
        text = content.strip()
    except (OSError, UnicodeError):
        return False
    header, _, _ = text.partition("\n")
    if f"run={run.id} phase={phase} " not in header:
        return False
    last = text.splitlines()[-1]
    if error_type == "LocalRunError":
        return last == "app.workspace.local_run.LocalRunError: 环境配置已达到本次运行的模型预算" or last.startswith(
            "app.workspace.local_run.LocalRunError: 运行总模型预算已耗尽，已停止环境配置；")
    return last.startswith("app.workflow.automation.AutomationError: 运行总模型预算已耗尽；")


def _freeze_budget_diagnostic(bench: Any, run: Any, evidence: Path) -> Path:
    content = evidence.read_text(encoding="utf-8")
    frozen = bench.run_directory(run) / "evidence" / "failures" / f"automation-budget-{hashlib.sha256(content.encode()).hexdigest()}.log"
    write_text_atomic(frozen, content)
    return frozen


async def record_automation_failure(bench: Any, run: Any, *, phase: str, error_type: str, evidence: Path) -> None:
    """Unexpected driver exceptions need a visible, evidence-bound triage item."""
    from app.workflow.rework.service import ReworkService

    svc = ReworkService(bench)
    if _budget_diagnostic(bench, run, evidence, phase, error_type):
        evidence = _freeze_budget_diagnostic(bench, run, evidence)
    response = await svc.report(run.id, ProblemCreate(
        kind="unknown", title=f"自动执行中断：{phase}",
        detail=f"{phase} 发生 {error_type}；诊断日志已保存，需要核实后选择恢复范围。",
        source_refs=[ArtifactRef(kind="check", id=f"automation:{phase}")],
        evidence_refs=[str(evidence)],
        signature=f"automatic-session:{phase}:{error_type}:{run_approved_baseline_hashes(run).get('PLAN', '')}",
    ), actor="automation")
    if not response.get("duplicate"):
        await svc.submit_diagnosis(response["problem"]["problem_id"], {
            "candidate_kind": "unknown", "facts": [f"{phase}: {error_type}", str(evidence)],
            "unknowns": ["需要核实异常根因及受影响范围"],
        }, actor="automation")


async def record_failure(bench: Any, run: Any, task: dict[str, Any], kind: str, output: str) -> dict[str, Any]:
    from app.workflow.rework.service import ReworkService
    from app.workspace.environment_plan import project_secrets, safe_text

    code = str(task["code"])
    attempt = task.get("attempt") or {}
    category = {
        "环境故障": "environment_failure", "任务描述问题": "plan_gap",
        "代码缺陷": "implementation_defect", "合并冲突": "merge_conflict",
    }.get(kind, "unknown")
    if "token_budget" in output or bench._task_over_budget(run, task):
        category = "unknown"
    project = bench.projects.get(run.project_id) or {}
    secrets = project_secrets(Path(project["directory"])) if project.get("directory") else set()
    detail = safe_text(output or kind, secrets)[:8000]
    signature = hashlib.sha256(json.dumps([
        run.id, code, category, detail, run_approved_baseline_hashes(run),
    ], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    path = bench.run_directory(run) / "evidence" / "failures" / f"{signature}.json"
    record = {
        "run_id": run.id, "task_code": code, "attempt_id": attempt.get("attempt_id", ""),
        "kind": category, "error": detail, "baseline_hashes": run_approved_baseline_hashes(run),
        "acceptance": (task.get("card") or {}).get("acceptance", []),
        "review_issues": task.get("review_issues", []),
    }
    write_text_atomic(path, safe_text(json.dumps(record, ensure_ascii=False, indent=2), secrets))
    uri = str(path)
    if not any(item.get("path") == uri for item in task.get("evidence", []) if isinstance(item, dict)):
        task.setdefault("evidence", []).append({"kind": "failure", "path": uri, "summary": detail[:300]})
    svc = ReworkService(bench)
    response = await svc.report(run.id, ProblemCreate(
        kind=category, title=f"{code}：{kind}", detail=detail, task_code=code,
        source_refs=[ArtifactRef(kind="task", id=code)], source_attempt=str(attempt.get("attempt_id") or ""),
        evidence_refs=[uri], signature=f"automatic-failure:{signature}",
    ), actor="execution")
    problem = response["problem"]
    recovery = run.artifacts.get("recovery_session") or {}
    if problem["problem_id"] in recovery.get("problem_ids", []):
        # Repeating the same failure ends its recovery exemption. It must be
        # visible as a new human waiting condition, never hidden by the lease.
        recovery["problem_ids"].remove(problem["problem_id"])
        from app.workflow.rework.repository import ProblemRepository

        async with bench.db_session() as session:
            repository = ProblemRepository(session)
            current = await repository.get(problem["problem_id"])
            if current.workflow_state == "fixing":
                await repository.transition(current.problem_id, "dispatch_failed", expected_revision=current.revision)
                await session.commit()
    if not response.get("duplicate"):
        await svc.submit_diagnosis(problem["problem_id"], {
            "candidate_kind": category, "target_candidates": [{"kind": "task", "id": code}],
            "facts": [detail or kind],
            "unknowns": ["需要人工核实根因或预算，尚未授权重试"] if category == "unknown" else [],
        }, actor="execution")
    return {"problem_id": problem["problem_id"], "duplicate": response.get("duplicate", False)}


async def correct_reuse_misclassifications(bench: Any, run: Any) -> list[str]:
    """Reclassify the known old validator bug; never credit task completion."""
    from app.workflow.artifact_reuse import collect_existing_outputs
    from app.workflow.rework.repository import ProblemRepository
    from app.workflow.rework.service import ReworkService
    from app.workspace.projects import checked_git

    if any(t.get("state") in {"running", "verifying"} for t in run.tasks.values()):
        raise ValueError("执行中不能整理历史误判，请等待本批停止")
    async with bench.db_session() as session:
        problems = await ProblemRepository(session).list(run.id, include_closed=False)
    corrected = []
    for problem in problems:
        if (problem.detail.strip() != "没有真实文件产出" or not problem.signature.startswith("automatic-failure:")
                or problem.kind not in {"plan_gap", "environment_failure"}
                or problem.baseline_hashes != dict(run_approved_baseline_hashes(run))):
            continue
        task = run.tasks.get(problem.task_code or "") or {}
        attempt = task.get("attempt") or {}
        if task.get("state") not in {"needs_human", "failed"} or attempt.get("attempt_id") != problem.source_attempt:
            continue
        repo = bench.run_directory(run) / "repo"
        try:
            commit = checked_git(repo, "rev-parse", "--verify", f"refs/heads/{attempt['branch']}")
            if checked_git(repo, "diff", "--name-only", attempt["base_commit"], commit):
                continue
            artifacts = collect_existing_outputs(repo, bench.run_directory(run) / "wt" / task["code"], task["card"],
                                                 attempt["base_commit"], commit, checked_git(repo, "rev-parse", "HEAD"))
        except (ValueError, RuntimeError, KeyError):
            continue
        marker = task.get("artifact_reuse_recovery") or {}
        corrected.append(problem.problem_id)
        if marker.get("problem_id") == problem.problem_id and marker.get("attempt_id") == attempt["attempt_id"]:
            continue
        evidence = bench.run_directory(run) / "evidence" / "failures" / f"reuse-correction-{problem.problem_id}.json"
        write_text_atomic(evidence, json.dumps({
            "problem_id": problem.problem_id, "attempt_id": attempt["attempt_id"], "source_commit": attempt["base_commit"],
            "baseline_hashes": problem.baseline_hashes, "outputs": [{k: a[k] for k in ("path", "blob", "sha256")} for a in artifacts],
            "reason": "旧验收器将无新增 diff 误判为无产物；已有输出可证明，恢复后仍需新验收与独立评审", "executed": False,
        }, ensure_ascii=False, indent=2))
        if problem.kind == "plan_gap":
            async with bench.db_session() as session:
                repository = ProblemRepository(session)
                latest = await repository.get(problem.problem_id)
                if latest.workflow_state == "needs_decision":
                    await repository.transition(latest.problem_id, "request_evidence", expected_revision=latest.revision)
                await session.commit()
            await ReworkService(bench).submit_diagnosis(problem.problem_id, {
                "candidate_kind": "environment_failure", "facts": ["acceptance_rule:no_new_diff", str(evidence),
                    "产物已在任务基线和当前集成中存在；只纠正验收器误判，尚未确认任务通过"],
                "target_candidates": [{"kind": "task", "id": task["code"]}],
            }, actor="recovery-inspection")
        async with bench.db_session() as session:
            await ProblemRepository(session).update_fields(problem.problem_id,
                title=f"{task['code']}：验收误判已纠正，等待重新验收",
                evidence_refs=list(dict.fromkeys([*problem.evidence_refs, str(evidence)])))
            await session.commit()
        for gate in run.gates:
            if gate.get("status") == "pending" and gate.get("kind") == "重排提案" and gate.get("payload", {}).get("task") == task["code"]:
                gate.update(status="superseded", decision={"reason": "验收器误判已纠正，无需修改 PLAN", "problem_id": problem.problem_id})
        task["artifact_reuse_recovery"] = {"problem_id": problem.problem_id, "attempt_id": attempt["attempt_id"], "evidence": str(evidence)}
        task["last_error"] = "历史验收误判已纠正；等待页面确认后重新验收既有产物"
        run.revision += 1
        bench.emit(run, "rework.output_reuse_classification_corrected", task["code"], {"problem_id": problem.problem_id, "executed": False})
        run.pending_human = any(g.get("status") == "pending" for g in run.gates)
        bench._persist_snapshot(run)
    return corrected


def _inspect_attempt_id(task: dict[str, Any]) -> str:
    current = str((task.get("attempt") or {}).get("attempt_id") or "")
    if current:
        return current
    history = task.get("attempt_history") or []
    if history:
        return str((history[-1] or {}).get("attempt_id") or "")
    return ""


def _problem_bound_to_task_attempt(problem: Any, task: dict[str, Any]) -> bool:
    if str(problem.task_code or "") != str(task.get("code") or ""):
        return False
    return str(problem.source_attempt or "") == _inspect_attempt_id(task)


async def inspect_failed_run(bench: Any, run: Any) -> dict[str, Any]:
    """Explicit human command; no model calls, no execution or baseline edits."""
    from app.workflow.rework.repository import ProblemRepository
    from app.workflow.rework.service import ReworkService

    if any(task.get("state") in {"running", "verifying"} for task in run.tasks.values()):
        raise ValueError("请先暂停并核实正在执行的任务，再整理恢复建议")
    corrected = await correct_reuse_misclassifications(bench, run)
    async with bench.db_session() as session:
        open_problems = await ProblemRepository(session).list(run.id, include_closed=False)
    reports = []
    for task in run.tasks.values():
        if task.get("state") not in {"failed", "needs_human"}:
            continue
        if (task.get("artifact_reuse_recovery") or {}).get("problem_id") in corrected:
            continue
        bound = [item for item in open_problems if _problem_bound_to_task_attempt(item, task)]
        if bound:
            reports.extend({"problem_id": item.problem_id, "duplicate": True} for item in bound)
            continue
        error = str(task.get("last_error") or task.get("prev_output") or "执行未完成")
        kind = "环境故障" if "WinError" in error or "command_unavailable" in error else "代码缺陷"
        reports.append(await record_failure(bench, run, task, kind, error))
    changes = []
    if run.artifacts.get("plan") and run.artifacts.get("design"):
        _graph, changes = repair_plan_dependencies(
            TaskGraph.model_validate(run.artifacts["plan"]), DesignDoc.model_validate(run.artifacts["design"])
        )
    plan_problem = ""
    if changes:
        svc = ReworkService(bench)
        sources = [
            ArtifactRef(kind="task", id=code) for code, task in run.tasks.items()
            if task.get("state") in {"failed", "needs_human"}
            and (task.get("card") or {}).get("kind") in {"test", "integration"}
        ]
        if not sources:
            sources = [ArtifactRef(kind="task", id=changes[0]["task_code"])]
        response = await svc.report(run.id, ProblemCreate(
            kind="plan_gap", title="联调提前执行：修订 PLAN 依赖", severity="blocker",
            detail="验证工作包被当作基础模块提供者，业务任务反向等待联调；联调也未等待真实业务实现。先审查依赖差异，再批准新计划。",
            source_refs=sources,
            signature=f"plan-dependencies:{run_approved_baseline_hashes(run).get('PLAN', '')}",
        ), actor="recovery-inspection")
        plan_problem = response["problem"]["problem_id"]
        if not response.get("duplicate"):
            await svc.submit_diagnosis(plan_problem, {
                "candidate_kind": "plan_gap", "facts": ["依赖图检测到验证工作包的反向前置和缺失业务依赖"],
                "violations": ["集成检查须消费真实业务产物，不能只验证夹具"],
                "target_candidates": [{"kind": "task", "id": item["task_code"]} for item in changes],
            }, actor="recovery-inspection")
    bench._persist_snapshot(run)
    return {"run_id": run.id, "reported": reports, "corrected": corrected, "plan_problem_id": plan_problem, "changes": changes, "executed": False}


def _previously_confirmed_session(problem: Any, run: Any) -> bool:
    previous = run.artifacts.get("recovery_session") or {}
    old_hashes = previous.get("baseline_hashes") or {}
    current_hashes = dict(run_approved_baseline_hashes(run))
    if (problem.problem_id in previous.get("problem_ids", []) and problem.latest_decision_id
            and problem.workflow_state in {"fixing", "reverifying"}
            and old_hashes
            and all(old_hashes.get(k) == current_hashes.get(k) for k in set(old_hashes) - {"PLAN"})):
        from app.workflow.plan_lineage import approved_plan_path

        if old_hashes == current_hashes or approved_plan_path(run, old_hashes) is not None:
            return True
    return False


def _confirmed_timeout(problem: Any, run: Any, confirmed: bool) -> bool:
    record = run.artifacts.get("automation") or {}
    current_hashes = dict(run_approved_baseline_hashes(run))
    # Preserve the owner-confirmed scope after later PLAN-only revisions.
    signature = problem.signature.split(":")
    if (_previously_confirmed_session(problem, run) and len(signature) == 4
            and signature[0] == "automatic-session" and signature[1] in _TIMEOUT_RECOVERY_PHASES
            and signature[2] == "TimeoutError" and signature[3] == problem.baseline_hashes.get("PLAN", "")):
        return True
    phase = record.get("phase")
    source_hashes = dict(problem.baseline_hashes)
    baseline_matches = source_hashes == current_hashes
    if not baseline_matches and source_hashes.get("PLAN") and record.get("plan_hash") == source_hashes["PLAN"]:
        from app.workflow.plan_lineage import approved_plan_path

        # This is the first owner confirmation of a timeout recorded before a
        # PLAN correction, not a previously approved recovery session. Bind it
        # to the actual failed lease and an adopted PLAN-only lineage.
        baseline_matches = approved_plan_path(run, source_hashes) is not None
    return bool(confirmed and record.get("error_type") == "TimeoutError"
                and phase in _TIMEOUT_RECOVERY_PHASES
                and problem.signature == f"automatic-session:{phase}:TimeoutError:{source_hashes.get('PLAN', '')}"
                and baseline_matches
                and any(ref.kind == "check" and ref.id == f"automation:{phase}" for ref in problem.source_refs))


def _confirmed_budget(bench: Any, problem: Any, run: Any, confirmed: bool) -> bool:
    from app.workflow.plan_lineage import approved_plan_path

    previous = run.artifacts.get("recovery_session") or {}
    prior_confirmation = (_previously_confirmed_session(problem, run)
                          and bool((previous.get("resume_checks") or {}).get(problem.problem_id)))
    if (not confirmed and not prior_confirmation) or problem.kind != "unknown" or approved_plan_path(run, dict(problem.baseline_hashes)) is None:
        return False
    limit = int((run.limits.get("orchestrator") or {}).get("run_token_budget") or 0)
    if limit and run.tokens_used >= limit:
        return False
    for ref in problem.source_refs:
        if ref.kind != "check" or not ref.id.startswith("automation:"):
            continue
        phase = ref.id.removeprefix("automation:")
        for error_type in ("LocalRunError", "AutomationError"):
            if problem.signature != f"automatic-session:{phase}:{error_type}:{problem.baseline_hashes.get('PLAN', '')}":
                continue
            # Reusing a past owner decision requires its frozen, hash-bound
            # diagnostic. A mutable controller log only supports fresh consent.
            if any((confirmed or Path(uri).name.startswith("automation-budget-"))
                   and _budget_diagnostic(bench, run, Path(uri), phase, error_type) for uri in problem.evidence_refs):
                return True
    return False


async def authorize_recovery(bench: Any, run: Any, *, confirmed_interruption: bool = False) -> None:
    """Bind a human's fresh local-execution approval to existing failure IDs.

    This is a whole-run recovery lane. It does not close the problems; closure
    still requires verified coverage of the targets and original checks.
    """
    from app.schemas.rework import ReworkDecision
    from app.workflow.rework.acceptance_recovery import legacy_checkpoint
    from app.workflow.rework.events import EventOutbox
    from app.workflow.rework.repository import DecisionRepository, ProblemRepository
    from app.workflow.rework.service import ReworkService

    svc = ReworkService(bench)
    resume_checks: dict[str, list[str]] = {}
    confirmed_budgets: set[str] = set()
    checkpoints: dict[str, str] = {}
    previous = run.artifacts.get("recovery_session") or {}
    authorization_id = str(uuid.uuid4())
    async with bench.db_session() as session:
        repository = ProblemRepository(session)
        problems = await repository.list(run.id, include_closed=False)
        for problem in problems:
            timeout = _confirmed_timeout(problem, run, confirmed_interruption)
            budget = _confirmed_budget(bench, problem, run, confirmed_interruption)
            checkpoint = legacy_checkpoint(bench, run, problem)
            if _previously_confirmed_session(problem, run) and previous.get("baseline_hashes") == dict(run_approved_baseline_hashes(run)):
                checkpoint = (previous.get("acceptance_checkpoints") or {}).get(problem.problem_id) or checkpoint
            if checkpoint and not problem.latest_execution_id and problem.workflow_state in {"needs_decision", "fixing", "reverifying"}:
                checkpoints[problem.problem_id] = checkpoint
                resume_checks[problem.problem_id] = [checkpoint]
                continue
            if budget:
                confirmed_budgets.add(problem.problem_id)
            if (not timeout and not budget and not problem.signature.startswith(("automatic-failure:", "plan-dependencies:"))) or problem.latest_execution_id:
                raise ValueError(f"{problem.title}（{problem.problem_id}）尚未处理或仍有执行，请在返工详情中核实；不会自动忽略未知问题")
            if problem.workflow_state not in {"needs_triage", "needs_decision", "planned", "fixing", "reverifying"}:
                raise ValueError("存在暂缓或尚未完成诊断的问题，请先在返工详情中处理")
            if problem.kind == "plan_gap":
                if svc._adopted_baseline_candidate(run, problem.problem_id, "plan_rework") is None:
                    raise ValueError("请先审查并批准修订的 PLAN，再确认自动恢复")
            if problem.kind == "unknown" and "token_budget" not in problem.detail and not timeout and not budget:
                raise ValueError("存在根因未知的问题，请先补充诊断")
            if timeout or budget:
                resume_checks[problem.problem_id] = [code for code, task in run.tasks.items() if task.get("state") != "done"]
                if not resume_checks[problem.problem_id] and _previously_confirmed_session(problem, run):
                    resume_checks[problem.problem_id] = (previous.get("resume_checks") or {}).get(problem.problem_id, [])
                if not resume_checks[problem.problem_id]:
                    raise ValueError("此中断发生在最终验收阶段，请先核实验收结果")
        for problem in problems:
            if problem.problem_id in confirmed_budgets:
                # Upgrade the old mutable controller log only after the owner
                # confirms recovery, so a later unrelated failure cannot erase
                # this budget stop's provenance.
                phase, error_type = problem.signature.split(":")[1:3]
                frozen_refs = [str(_freeze_budget_diagnostic(bench, run, Path(uri))) for uri in problem.evidence_refs
                               if _budget_diagnostic(bench, run, Path(uri), phase, error_type)]
                problem = await repository.update_fields(problem.problem_id,
                    evidence_refs=list(dict.fromkeys([*problem.evidence_refs, *frozen_refs])))
            if problem.problem_id in resume_checks:
                decision = await DecisionRepository(session).add(ReworkDecision(
                    problem_id=problem.problem_id, route="manual_triage", target_refs=problem.source_refs,
                    decision="approve", actor="owner", actor_kind="human", expected_revision=problem.revision,
                    reason=("确认恢复最终验收，重新核实原中断检查点，不直接判定通过"
                            if problem.problem_id in checkpoints else
                            "人工确认运行总预算中断且当前额度可用，核实未完成范围后续跑；保留原证据与消耗，不宣告业务检查通过"
                            if problem.problem_id in confirmed_budgets else
                            "人工确认执行会话到期，核实未完成尝试后续跑；保留原证据与消耗，不宣告业务检查通过"),
                    approvals=["human_decision", "fresh_local_execution"],
                ), run_id=run.id)
                problem = await repository.update_fields(problem.problem_id, latest_decision_id=decision.decision_id)
            for event in (
                ["start_diagnosis", "decision_required", "decision_approved", "execute_started"]
                if problem.workflow_state == "needs_triage" else
                ["decision_approved", "execute_started"] if problem.workflow_state == "needs_decision" else
                ["execute_started"] if problem.workflow_state == "planned" else []
            ):
                problem = await repository.transition(problem.problem_id, event, expected_revision=problem.revision)
            await EventOutbox(session).enqueue(
                run.id, f"recovery.authorized:{authorization_id}:{problem.problem_id}", "rework.recovery_authorized",
                subject=problem.problem_id, actor="owner", payload={
                    "problem_id": problem.problem_id, "plan_hash": run_approved_baseline_hashes(run).get("PLAN"),
                    "reason": "人工重新确认本次计划的本机执行与失败任务恢复；旧证据和预算保留",
                    "resume_checks": resume_checks.get(problem.problem_id, []), "authorization_id": authorization_id,
                },
            )
        await session.commit()
    if run.artifacts.get("recovery_session"):
        run.artifacts.setdefault("recovery_history", []).append(dict(run.artifacts["recovery_session"]))
    run.artifacts["recovery_session"] = {
        "authorization_id": authorization_id,
        "problem_ids": [problem.problem_id for problem in problems],
        "baseline_hashes": dict(run_approved_baseline_hashes(run)),
        "started_at": bench.clock(), "status": "executing",
        "resume_checks": resume_checks,
        "acceptance_checkpoints": checkpoints,
    }
    await svc._commit_and_deliver(run, "", "", "", {}, "owner")


async def verify_recovered_run(bench: Any, run: Any, *, partial: bool = False) -> None:
    """Credit real proofs, optionally only completed same-baseline scopes.

    Partial verification is read-only with respect to execution: no commands,
    model calls or new attempts. It can settle earlier repairs before a human
    adopts another PLAN, rather than carrying stale proofs across baselines.
    """
    from app.execution.baseline import hash_artifact
    from app.schemas.rework import VerificationSubmit
    from app.workflow.automation import AutomationError
    from app.workflow.rework.acceptance_recovery import historical_check
    from app.workflow.rework.repository import ProblemRepository
    from app.workflow.rework.service import ReworkService

    if not partial:
        bench.automation.check(run)
    recovery = run.artifacts.get("recovery_session") or {}
    current_hashes = dict(run_approved_baseline_hashes(run))
    if recovery.get("baseline_hashes") != current_hashes:
        raise ValueError("恢复期间批准基线发生变化，不能沿用原恢复验证")
    svc = ReworkService(bench)
    incomplete = False
    historical = {}
    checkpoints = recovery.get("acceptance_checkpoints") or {}
    for problem_id in sorted(recovery.get("problem_ids", []), key=lambda key: key in checkpoints):
        async with bench.db_session() as session:
            problem = await ProblemRepository(session).get(problem_id)
        if problem.workflow_state == "resolved":
            continue
        refs = list(problem.source_refs) + [ArtifactRef.model_validate(ref) for ref in (problem.route_plan or {}).get("target_refs", [])]
        codes = list(dict.fromkeys(ref.id for ref in refs if ref.kind == "task"))
        timeout_codes = (recovery.get("resume_checks") or {}).get(problem_id)
        if timeout_codes:
            codes = timeout_codes
        proofs = []
        ready = True
        for code in codes:
            task = run.tasks.get(code) or {}
            attempt = task.get("attempt") or {}
            evidence = [str(item.get("path")) for item in task.get("evidence", []) if isinstance(item, dict) and item.get("kind") == "command" and item.get("path")]
            old_plan = attempt.get("baseline_hashes") != current_hashes
            if (task.get("state") != "done" or attempt.get("status") != "finished_ok"
                    or (partial and old_plan) or not evidence
                    or not any(item.get("kind") == "review" and item.get("summary") == "pass" for item in task.get("evidence", []) if isinstance(item, dict))):
                if not partial:
                    raise AutomationError(f"{code} 缺少成功尝试、验收或独立评审记录，请在返工详情中核实")
                ready = False
                break
            if old_plan:
                if code not in historical:
                    bench.automation.update(run, "accepting", task_code=code, phase="accepting")
                    historical[code] = await historical_check(bench, run, task, evidence)
                proofs.append(historical[code])
                continue
            proofs.append(VerificationSubmit(
                check_id=f"{code}:acceptance", task_code=code, attempt_id=attempt["attempt_id"],
                baseline_hashes=current_hashes, input_fingerprint=hash_artifact(task["card"]),
                integration_sha=str(attempt.get("integration_head") or attempt.get("commit") or ""),
                evidence_refs=evidence, result="passed", reviewer="automation-independent-checks", reviewer_kind="automation",
                detail="当前恢复尝试的验收、独立代码评审和集成通过；未复用失败或旧基线结果",
            ))
        if not ready or not proofs:
            if partial:
                incomplete = True
                continue
            raise AutomationError("恢复问题缺少可复验的检查点，请在返工详情中核实")
        if any(proof.task_code in historical for proof in proofs):
            # The service can close a problem once both target/source groups
            # are covered. Retain the full scope, including later checks.
            bench.automation.check(run)
            recovery.setdefault("verification_scopes", {})[problem_id] = [p.model_dump(mode="json") for p in proofs]
            bench._persist_snapshot(run)
        if timeout_codes:
            # An orchestration checkpoint covers the whole interrupted scope,
            # not just an arbitrary task that happened to finish first.
            all_evidence = list(dict.fromkeys(path for proof in proofs for path in proof.evidence_refs))
            proofs = [proofs[0].model_copy(update={
                "check_id": next(ref.id for ref in problem.source_refs if ref.kind == "check"),
                "evidence_refs": all_evidence,
                "detail": json.dumps({"reason": "中断范围验收、独立评审与集成记录已核实",
                                      "attempts": [{"task_code": p.task_code, "attempt_id": p.attempt_id,
                                                    "integration_sha": p.integration_sha} for p in proofs]}, ensure_ascii=False),
            })]
        for proof in proofs:
            result = await svc.verify(problem_id, proof, actor="automation", actor_kind="automation")
            if result["problem"]["workflow_state"] == "resolved":
                break
        else:
            if not partial:
                raise AutomationError("返工验证尚未覆盖全部检查点，请在返工详情中核实")
            incomplete = True
    if not incomplete:
        recovery["status"] = "verified"
    bench._persist_snapshot(run)

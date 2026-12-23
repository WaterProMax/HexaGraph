"""Bridge real execution failures and historical failed runs into rework."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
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


def _environment_timeout_metadata(run: Any, phase: str, error: BaseException | None) -> dict[str, Any] | None:
    """Only the platform installer can produce this structured timeout fact."""
    if error is None or phase != "preparing_environment":
        return None
    metadata = error.failure_metadata() if hasattr(error, "failure_metadata") else None
    if not isinstance(metadata, dict) or metadata.get("failure_kind") != "environment_install_timeout":
        return None
    if type(error).__name__ != "LocalRunError":
        return None
    try:
        timeout_s = float(metadata.get("timeout_s") or 0)
        attempt = int(metadata.get("install_attempt") or 0)
    except (TypeError, ValueError):
        return None
    stage = str(metadata.get("stage") or "")
    workspace = str(metadata.get("workspace") or "")
    if not (0 < timeout_s <= 86400) or not (1 <= attempt <= 10):
        return None
    if not stage or len(stage) > 64 or not workspace or len(workspace) > 512 or workspace.startswith("/"):
        return None
    hashes = dict(run_approved_baseline_hashes(run))
    return {
        "schema_version": 1,
        "run_id": run.id,
        "project_id": run.project_id,
        "plan_hash": hashes.get("PLAN", ""),
        "baseline_hashes": hashes,
        "phase": phase,
        "error_type": "LocalRunError",
        "failure_kind": "environment_install_timeout",
        "stage": stage,
        "timeout_s": timeout_s,
        "install_attempt": attempt,
        "workspace": workspace,
        "recorded_by": "platform-environment-installer",
    }


def _freeze_environment_timeout(bench: Any, run: Any, metadata: dict[str, Any]) -> Path:
    content = json.dumps(metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    frozen = bench.run_directory(run) / "evidence" / "failures" / f"environment-timeout-{digest}.json"
    write_text_atomic(frozen, content)
    return frozen


def _environment_plan_timeout_metadata(run: Any, phase: str, error: BaseException | None) -> dict[str, Any] | None:
    """Only the platform environment planner can produce this total-timeout fact."""
    from app.workspace.execution_environment import ENVIRONMENT_PLAN_TIMEOUT_SECONDS

    if error is None or phase != "preparing_environment":
        return None
    metadata = error.failure_metadata() if hasattr(error, "failure_metadata") else None
    if not isinstance(metadata, dict) or metadata.get("failure_kind") != "environment_plan_timeout":
        return None
    if type(error).__name__ != "LocalRunError":
        return None
    try:
        timeout_s = float(metadata.get("timeout_s") or 0)
    except (TypeError, ValueError):
        return None
    stage = str(metadata.get("stage") or "")
    workspace = str(metadata.get("workspace") or "")
    failure_id = str(metadata.get("failure_id") or "")
    if stage != "environment_planning" or timeout_s != float(ENVIRONMENT_PLAN_TIMEOUT_SECONDS) or timeout_s <= 0:
        return None
    if workspace != f"runs/{run.id}/repo":
        return None
    try:
        uuid.UUID(failure_id)
    except (ValueError, AttributeError, TypeError):
        return None
    hashes = dict(run_approved_baseline_hashes(run))
    if not hashes.get("PLAN"):
        return None
    return {
        "schema_version": 1,
        "run_id": run.id,
        "project_id": run.project_id,
        "plan_hash": hashes.get("PLAN", ""),
        "baseline_hashes": hashes,
        "phase": phase,
        "error_type": "LocalRunError",
        "failure_kind": "environment_plan_timeout",
        "stage": stage,
        "timeout_s": timeout_s,
        "workspace": workspace,
        "failure_id": failure_id,
        "recorded_by": "platform-environment-planner",
    }


def _freeze_environment_plan_timeout(bench: Any, run: Any, metadata: dict[str, Any]) -> Path:
    content = json.dumps(metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    frozen = bench.run_directory(run) / "evidence" / "failures" / f"environment-plan-timeout-{digest}.json"
    write_text_atomic(frozen, content)
    return frozen


async def record_automation_failure(
    bench: Any, run: Any, *, phase: str, error_type: str, evidence: Path,
    error: BaseException | None = None,
) -> None:
    """Unexpected driver exceptions need a visible, evidence-bound triage item."""
    from app.workflow.rework.service import ReworkService

    svc = ReworkService(bench)
    evidence_refs = [str(evidence)]
    frozen_refs: list[str] = []
    if _budget_diagnostic(bench, run, evidence, phase, error_type):
        evidence = _freeze_budget_diagnostic(bench, run, evidence)
        evidence_refs = [str(evidence)]
    timeout_metadata = _environment_timeout_metadata(run, phase, error)
    if timeout_metadata is not None:
        frozen_refs.append(str(_freeze_environment_timeout(bench, run, timeout_metadata)))
    plan_timeout_metadata = _environment_plan_timeout_metadata(run, phase, error)
    if plan_timeout_metadata is not None:
        frozen_refs.append(str(_freeze_environment_plan_timeout(bench, run, plan_timeout_metadata)))
    evidence_refs.extend(frozen_refs)
    response = await svc.report(run.id, ProblemCreate(
        kind="unknown", title=f"自动执行中断：{phase}",
        detail=f"{phase} 发生 {error_type}；诊断日志已保存，需要核实后选择恢复范围。",
        source_refs=[ArtifactRef(kind="check", id=f"automation:{phase}")],
        evidence_refs=evidence_refs,
        signature=f"automatic-session:{phase}:{error_type}:{run_approved_baseline_hashes(run).get('PLAN', '')}",
    ), actor="automation")
    if response.get("duplicate") and frozen_refs:
        from app.workflow.rework.repository import ProblemRepository

        problem_id = response["problem"]["problem_id"]
        async with bench.db_session() as session:
            repository = ProblemRepository(session)
            current = await repository.get(problem_id)
            merged = list(dict.fromkeys([*current.evidence_refs, *frozen_refs]))
            if merged != list(current.evidence_refs):
                updated = await repository.update_fields(problem_id, evidence_refs=merged)
                response["problem"] = updated.model_dump(mode="json")
            await session.commit()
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
    context = task.get("failure_context") if isinstance(task.get("failure_context"), dict) else {}
    from app.workflow.rework.failure_context import classify_record, normalize_issue
    from app.orchestrator.classify import failure_signature

    diagnostic = str(context.get("diagnostic_signature") or "")
    if not diagnostic:
        normalized = failure_signature(detail)
        diagnostic = hashlib.sha256(json.dumps([
            run.id, code, category, normalized, run_approved_baseline_hashes(run),
        ], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    signature = diagnostic[:24] if context else hashlib.sha256(json.dumps([
        run.id, code, category, failure_signature(detail), run_approved_baseline_hashes(run),
    ], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    path = bench.run_directory(run) / "evidence" / "failures" / f"{signature}.json"
    issues = [normalize_issue(item) for item in (context.get("issues") or task.get("review_issues") or [])]
    record = {
        "run_id": run.id, "task_code": code, "attempt_id": attempt.get("attempt_id", ""),
        "kind": category, "error": detail, "baseline_hashes": run_approved_baseline_hashes(run),
        "acceptance": (task.get("card") or {}).get("acceptance", []),
        "review_issues": issues,
        "failure_context": {
            key: context.get(key) for key in (
                "failure_id", "round", "stage", "exit_code", "exit_code_ran",
                "review_status", "zero_tests", "all_skipped", "insufficient_evidence",
                "diagnostic_signature", "candidate_commit", "integration_sha",
            ) if key in context
        },
        "failure_history": list(task.get("failure_history") or [])[-12:],
    }
    if not path.exists():
        # Append-only evidence: an identical diagnosed failure reuses the first
        # frozen record instead of overwriting it with later timestamps/logs.
        write_text_atomic(path, safe_text(json.dumps(record, ensure_ascii=False, indent=2), secrets))
    uri = str(path)
    if not any(item.get("path") == uri for item in task.get("evidence", []) if isinstance(item, dict)):
        task.setdefault("evidence", []).append({"kind": "failure", "path": uri, "summary": detail[:300]})
    repair_context = task.get("rework_context") if isinstance(task.get("rework_context"), dict) else {}
    repair_problem_id = str(repair_context.get("problem_id") or "")
    if repair_problem_id:
        # A failure while repairing an existing problem is a new immutable
        # failure round for that same problem chain, not permission to open a
        # competing blocker problem for the same task.
        return {"problem_id": repair_problem_id, "duplicate": True, "repair_failure": True}
    svc = ReworkService(bench)
    first_line = next((line.strip() for line in detail.splitlines() if line.strip()), kind)[:120]
    response = await svc.report(run.id, ProblemCreate(
        kind=category, title=f"{code}：{kind}｜{first_line}", detail=detail, task_code=code,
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


def _environment_timeout_evidence(bench: Any, run: Any, problem: Any) -> bool:
    """Verify controller/installer facts, never the model's summary wording."""
    from app.workflow.plan_lineage import approved_plan_path

    source_hashes = dict(problem.baseline_hashes or {})
    plan_hash = str(source_hashes.get("PLAN") or "")
    if (problem.kind != "unknown" or not plan_hash
            or problem.signature != f"automatic-session:preparing_environment:LocalRunError:{plan_hash}"):
        return False
    if not any(ref.kind == "check" and ref.id == "automation:preparing_environment" for ref in problem.source_refs):
        return False
    automation = run.artifacts.get("automation") or {}
    if (automation.get("error") == "环境配置超过十分钟时限，已停止"
            and automation.get("phase") == "preparing_environment"
            and automation.get("error_type") == "LocalRunError"):
        return False
    if approved_plan_path(run, source_hashes) is None:
        return False
    frozen_dir = (Path(bench.run_directory(run)) / "evidence" / "failures").resolve()
    diagnostic_path = (Path(bench.data_dir) / "diagnostics" / f"automation-{run.id}.log").resolve()
    legacy_diagnostic = False
    for uri in problem.evidence_refs:
        try:
            path = Path(uri).resolve()
            if path.stat().st_size > 1_000_000:
                continue
        except (OSError, ValueError):
            continue
        if path.parent == frozen_dir and path.name.startswith("environment-timeout-") and path.suffix == ".json":
            try:
                raw = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            if path.name != f"environment-timeout-{digest}.json":
                continue
            try:
                record = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(record, dict):
                continue
            if (record.get("schema_version") != 1
                    or record.get("run_id") != run.id
                    or record.get("project_id") != run.project_id
                    or record.get("plan_hash") != plan_hash
                    or record.get("baseline_hashes") != source_hashes
                    or record.get("phase") != "preparing_environment"
                    or record.get("error_type") != "LocalRunError"
                    or record.get("failure_kind") != "environment_install_timeout"
                    or record.get("recorded_by") != "platform-environment-installer"
                    or not isinstance(record.get("stage"), str) or not record.get("stage")
                    or len(record.get("stage", "")) > 64
                    or not isinstance(record.get("workspace"), str) or not record.get("workspace")
                    or record["workspace"].startswith("/")
                    or not isinstance(record.get("timeout_s"), (int, float))
                    or not (0 < record["timeout_s"] <= 86400)
                    or type(record.get("install_attempt")) is not int
                    or not (1 <= record["install_attempt"] <= 10)):
                continue
            return True
        if path == diagnostic_path:
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            if len(text) > 1_000_000:
                continue
            entry = text.strip().rsplit("\ntime=", 1)[-1]
            lines = entry.splitlines()
            if (lines and f"run={run.id} phase=preparing_environment " in lines[0]
                    and any(" in prepare" in line for line in lines)
                    and lines[-1].startswith(
                        "app.workspace.local_run.LocalRunError: 环境规划 Agent 未完成真实环境验证："
                    )):
                legacy_diagnostic = True
    if not legacy_diagnostic:
        return False
    # Historical records predate structured metadata.  Their platform-written
    # LLM request record still proves the installer returned the old timeout
    # error to the prepare_environment tool call; model prose is ignored.
    folder = Path(bench.data_dir) / "llm"
    if not folder.is_dir():
        return False
    try:
        files = sorted(path for path in folder.glob("*.json") if path.is_file())
    except OSError:
        return False
    workspace_marker = f"runs/{run.id}/repo"
    for path in files[-2000:]:
        try:
            if path.stat().st_size > 8_000_000:
                continue
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        messages = record.get("messages") if isinstance(record, dict) else None
        if not isinstance(messages, list):
            continue
        bound = any(
            isinstance(message, dict) and message.get("role") == "user"
            and isinstance(message.get("content"), str)
            and '"workspace"' in message["content"] and workspace_marker in message["content"]
            for message in messages
        )
        if not bound:
            continue
        calls: set[str] = set()
        for message in messages:
            if not isinstance(message, dict):
                continue
            if message.get("role") == "assistant":
                for call in message.get("tool_calls") or []:
                    function = call.get("function") if isinstance(call, dict) else None
                    if (isinstance(call, dict) and isinstance(call.get("id"), str)
                            and isinstance(function, dict) and function.get("name") == "prepare_environment"):
                        calls.add(call["id"])
            if message.get("role") != "tool" or message.get("tool_call_id") not in calls:
                continue
            content = message.get("content")
            if not isinstance(content, str):
                continue
            try:
                payload = json.loads(content)
            except json.JSONDecodeError:
                continue
            error = payload.get("error") if isinstance(payload, dict) else None
            if (isinstance(payload, dict) and payload.get("ok") is False and isinstance(error, str)
                    and error.startswith("environment 依赖安装超时，请检查网络和依赖源")):
                return True
    return False


def _event_epoch(event: dict[str, Any]) -> float | None:
    try:
        parsed = datetime.fromisoformat(str(event.get("ts") or ""))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()



def _plan_timeout_session_start(
    events: list[dict[str, Any]], blocked_index: int, workspace: str,
) -> tuple[int, float] | None:
    """First planner event in the latest preparation session.

    The environment tool emits environment_agent again for later repair turns,
    so elapsed time must be measured from the automation session start, not
    from the last model tool call.
    """
    session_index = -1
    for index in range(blocked_index):
        event = events[index]
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        if (event.get("kind") == "automation.state_changed"
                and payload.get("status") in {"preparing", "executing"}):
            session_index = index
    if session_index < 0:
        for index in range(blocked_index):
            event = events[index]
            payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
            if (event.get("kind") == "automation.state_changed"
                    and payload.get("status") == "blocked"):
                session_index = index
    for index in range(session_index + 1, blocked_index):
        event = events[index]
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        if (event.get("kind") == "automation.environment_agent"
                and payload.get("role") == "environment_planner"
                and payload.get("workspace") == workspace):
            ts = _event_epoch(event)
            if ts is not None:
                return index, ts
    return None


def _approved_plan_timeout_chain(run: Any, source_hashes: dict[str, str]) -> list[dict[str, Any]] | None:
    """Return the adopted PLAN-only path whose candidates were each gate-approved."""
    from app.workflow.plan_lineage import approved_plan_path

    path = approved_plan_path(run, source_hashes)
    if path is None:
        return None
    candidates = run.artifacts.get("workflow_candidates") or {}
    gates = [gate for gate in (getattr(run, "gates", None) or []) if isinstance(gate, dict)]
    for item in path:
        candidate_id = str(item.get("candidate_id") or "")
        candidate = candidates.get(candidate_id) or item
        if candidate.get("status") != "adopted" or candidate.get("mode") not in {"dependency_repair", "task_revision"}:
            return None
        if set(candidate.get("changed_keys") or []) != {"PLAN"}:
            return None
        hashes = candidate.get("hashes") or {}
        if set(hashes) != {"PLAN"} or not hashes.get("PLAN"):
            return None
        gate = next((
            gate for gate in reversed(gates)
            if gate.get("kind") == "PLAN基线确认"
            and gate.get("status") == "approved"
            and str((gate.get("payload") or {}).get("candidate_id") or "") == candidate_id
        ), None)
        if gate is None:
            return None
        payload = gate.get("payload") or {}
        if (payload.get("candidate_hash") != candidate.get("candidate_hash")
                or set(payload.get("changed_keys") or []) != {"PLAN"}):
            return None
    return path


def _problem_rejection_evidence_present(bench: Any, run: Any, problem: Any) -> bool:
    """Require at least one existing, non-empty evidence file tied to this run."""
    try:
        run_root = Path(bench.run_directory(run)).resolve()
        data_root = Path(bench.data_dir).resolve()
    except (OSError, ValueError, TypeError):
        return False
    roots = [(run_root / "evidence").resolve(), (data_root / "diagnostics").resolve()]
    for uri in problem.evidence_refs:
        try:
            path = Path(str(uri)).resolve()
            if not path.is_file() or path.stat().st_size <= 0:
                continue
        except (OSError, ValueError):
            continue
        if any(path == root or root in path.parents for root in roots):
            return True
    return False


async def _verified_rejected_problem_ids(
    bench: Any, run: Any, problem_ids: set[str] | frozenset[str],
) -> frozenset[str]:
    """Return rejected IDs backed by a real human decision, evidence, and projection."""
    if not problem_ids:
        return frozenset()
    from app.workflow.rework.repository import DecisionRepository, ProblemRepository

    events = [event for event in (getattr(run, "events", None) or []) if isinstance(event, dict)]
    verified: set[str] = set()
    async with bench.db_session() as session:
        problems_repo = ProblemRepository(session)
        decisions_repo = DecisionRepository(session)
        for pid in sorted({str(item) for item in problem_ids if str(item)}):
            problem = await problems_repo.get(pid)
            if (problem is None or problem.run_id != run.id
                    or problem.project_id != getattr(run, "project_id", problem.project_id)
                    or problem.workflow_state != "rejected"
                    or not problem.latest_decision_id or problem.latest_execution_id):
                continue
            decision = await decisions_repo.latest(pid)
            if (decision is None or decision.decision_id != problem.latest_decision_id
                    or decision.problem_id != pid or decision.decision != "reject"
                    or decision.actor_kind != "human"
                    or not str(decision.actor or "").strip()
                    or not str(decision.reason or "").strip()
                    or int(decision.expected_revision or 0) != int(problem.revision or 0) - 1):
                continue
            if not _problem_rejection_evidence_present(bench, run, problem):
                continue
            basis = f"decision:{decision.decision_id}"
            projected = any(
                event.get("kind") == "rework.projection_reconciled"
                and str(event.get("subject") or "") == pid
                and isinstance(event.get("payload"), dict)
                and event["payload"].get("trigger") == "problem_rejected"
                and event["payload"].get("actor") == decision.actor
                and event["payload"].get("basis") == basis
                for event in events
            )
            if projected:
                verified.add(pid)
    return frozenset(verified)


def _post_lineage_timeout_session_ok(
    run: Any, problem: Any, *, source_hashes: dict[str, str],
    plan_hash: str, blocked_index: int, automation: dict[str, Any],
    verified_rejected_problem_ids: frozenset[str] = frozenset(),
) -> bool:
    """A previously confirmed timeout can remain open after a PLAN-only revision.

    The old confirmation is reused only when the recovery session was rebound
    to the current baseline with the timeout still explicitly listed and the
    old PLAN is provably connected to the current PLAN through owner-approved
    PLAN-only candidates. The old failure evidence remains mandatory.
    """
    if problem.workflow_state not in {"fixing", "reverifying"}:
        return False
    if problem.latest_execution_id:
        return False
    previous = run.artifacts.get("recovery_session") or {}
    current_hashes = dict(run_approved_baseline_hashes(run))
    if (previous.get("baseline_hashes") != current_hashes
            or current_hashes.get("PLAN") == source_hashes.get("PLAN")
            or problem.problem_id not in (previous.get("problem_ids") or [])
            or not (previous.get("resume_checks") or {}).get(problem.problem_id)):
        return False
    path = _approved_plan_timeout_chain(run, source_hashes)
    if not path:
        return False
    if automation.get("status") != "waiting_decision" or automation.get("error") not in {"", None}:
        return False
    if automation.get("plan_hash") != current_hashes.get("PLAN") or automation.get("task_code") not in {"", None}:
        return False
    problems = automation.get("problems")
    if not isinstance(problems, list) or not problems:
        return False
    previous_ids = set(previous.get("problem_ids") or [])
    for item in problems:
        if not isinstance(item, dict):
            return False
        if item.get("problem_id") == problem.problem_id:
            if item.get("state") not in {"fixing", "reverifying"}:
                return False
            continue
        if item.get("state") not in {"planned", "resolved"}:
            if (item.get("state") == "rejected"
                    and str(item.get("problem_id") or "") in verified_rejected_problem_ids):
                continue
            # Other open problems already rebound in this recovery session are
            # validated individually by authorize_recovery; they must not hide
            # the old timeout's own confirmation. Rejected terminal problems
            # are accepted only after their real decision/evidence was verified.
            if item.get("state") not in {"fixing", "reverifying"} or str(item.get("problem_id") or "") not in previous_ids:
                return False
    events = [event for event in (getattr(run, "events", None) or []) if isinstance(event, dict)]
    later_states = [
        event for index, event in enumerate(events)
        if index > blocked_index and event.get("kind") == "automation.state_changed"
        and isinstance(event.get("payload"), dict)
    ]
    if not later_states:
        return False
    last_state = later_states[-1]["payload"]
    if last_state.get("status") != "waiting_decision" or last_state.get("error") not in {"", None}:
        return False
    candidates = run.artifacts.get("workflow_candidates") or {}
    linked_problems: set[str] = set()
    gate_ids: set[str] = set()
    for item in path:
        candidate = candidates.get(str(item.get("candidate_id") or "")) or item
        for key in ("rework_problem_id",):
            if candidate.get(key):
                linked_problems.add(str(candidate[key]))
        linked_problems.update(str(value) for value in (candidate.get("related_problem_ids") or []) if value)
        gate = next((
            gate for gate in reversed(getattr(run, "gates", None) or [])
            if isinstance(gate, dict) and gate.get("kind") == "PLAN基线确认"
            and gate.get("status") == "approved"
            and str((gate.get("payload") or {}).get("candidate_id") or "") == str(item.get("candidate_id") or "")
        ), None)
        if gate:
            gate_ids.add(str(gate.get("id") or ""))
            payload = gate.get("payload") or {}
            if payload.get("problem_id"):
                linked_problems.add(str(payload["problem_id"]))
            linked_problems.update(str(value) for value in (payload.get("related_problem_ids") or []) if value)
    if not linked_problems and not gate_ids:
        return False
    for index, event in enumerate(events):
        if index <= blocked_index or event.get("kind") != "rework.projection_reconciled":
            continue
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        if not isinstance(payload, dict) or payload.get("trigger") != "decision_approved":
            continue
        if not isinstance(payload.get("basis"), str) or not str(payload.get("basis")).startswith("decision:"):
            continue
        if not isinstance(payload.get("actor"), str) or not payload.get("actor").strip():
            continue
        subject = str(event.get("subject") or "")
        if linked_problems and subject not in linked_problems:
            continue
        return True
    return False


def _confirmed_timeout_current_state_ok(
    run: Any, problem: Any, *, source_hashes: dict[str, str], plan_hash: str,
    blocked_index: int, automation: dict[str, Any],
    verified_rejected_problem_ids: frozenset[str] = frozenset(),
) -> bool:
    """Verify the current automation state still matches the timeout evidence.

    A fresh timeout must still be the active blocked state. An already-confirmed
    fixing problem may instead be in waiting_decision only when the later state
    is explained by a projected, approved PLAN-only revision.
    """
    if _post_lineage_timeout_session_ok(
        run, problem, source_hashes=source_hashes, plan_hash=plan_hash,
        blocked_index=blocked_index, automation=automation,
        verified_rejected_problem_ids=verified_rejected_problem_ids,
    ):
        return True
    if (automation.get("status") == "blocked"
            and automation.get("error") == "环境配置超过十分钟时限，已停止"
            and automation.get("error_type") == "LocalRunError"
            and automation.get("phase") == "preparing_environment"
            and automation.get("plan_hash") == plan_hash
            and automation.get("task_code") in {"", None}):
        return True
    if problem.workflow_state not in {"fixing", "reverifying"}:
        return False
    if automation.get("status") != "waiting_decision":
        return False
    if automation.get("error") not in {"", None}:
        return False
    if automation.get("plan_hash") != plan_hash or automation.get("task_code") not in {"", None}:
        return False
    problems = automation.get("problems")
    if not isinstance(problems, list):
        return False
    own = next((item for item in problems if isinstance(item, dict)
                and item.get("problem_id") == problem.problem_id), None)
    if own is None or own.get("state") not in {"fixing", "reverifying"}:
        return False
    for item in problems:
        if not isinstance(item, dict):
            return False
        if item.get("problem_id") == problem.problem_id:
            continue
        if item.get("state") not in {"planned", "resolved"} and not (
            item.get("state") == "rejected"
            and str(item.get("problem_id") or "") in verified_rejected_problem_ids
        ):
            return False
    events = [event for event in (getattr(run, "events", None) or []) if isinstance(event, dict)]
    later_states = [
        event for index, event in enumerate(events)
        if index > blocked_index and event.get("kind") == "automation.state_changed"
        and isinstance(event.get("payload"), dict)
    ]
    if not later_states:
        return False
    last_state = later_states[-1]["payload"]
    if last_state.get("status") != "waiting_decision" or last_state.get("error") not in {"", None}:
        return False
    reconciled = automation.get("reconciled")
    if not isinstance(reconciled, dict):
        return False
    basis = reconciled.get("basis")
    actor = reconciled.get("actor")
    if (reconciled.get("trigger") != "decision_approved"
            or not isinstance(basis, str) or not basis.startswith("decision:")
            or not isinstance(actor, str) or not actor.strip()):
        return False
    path = _approved_plan_timeout_chain(run, source_hashes)
    if not path:
        return False
    candidates = run.artifacts.get("workflow_candidates") or {}
    linked_problems: set[str] = set()
    for item in path:
        candidate = candidates.get(str(item.get("candidate_id") or "")) or item
        for key in ("rework_problem_id",):
            if candidate.get(key):
                linked_problems.add(str(candidate[key]))
        linked_problems.update(str(value) for value in (candidate.get("related_problem_ids") or []) if value)
        gate = next((
            gate for gate in reversed(getattr(run, "gates", None) or [])
            if isinstance(gate, dict) and gate.get("kind") == "PLAN基线确认"
            and gate.get("status") == "approved"
            and str((gate.get("payload") or {}).get("candidate_id") or "") == str(item.get("candidate_id") or "")
        ), None)
        payload = (gate or {}).get("payload") or {}
        if payload.get("problem_id"):
            linked_problems.add(str(payload["problem_id"]))
        linked_problems.update(str(value) for value in (payload.get("related_problem_ids") or []) if value)
    for index, event in enumerate(events):
        if index <= blocked_index or event.get("kind") != "rework.projection_reconciled":
            continue
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        if (payload.get("trigger") != "decision_approved"
                or payload.get("actor") != actor or payload.get("basis") != basis):
            continue
        subject = str(event.get("subject") or "")
        if linked_problems and subject not in linked_problems:
            continue
        return True
    return False


def _plan_timeout_event_binding(
    run: Any, problem: Any, *, source_hashes: dict[str, str], plan_hash: str,
    verified_rejected_problem_ids: frozenset[str] = frozenset(),
) -> tuple[int, dict[str, Any], float] | None:
    events = [event for event in (getattr(run, "events", None) or []) if isinstance(event, dict)]
    blocked: tuple[int, dict[str, Any], dict[str, Any]] | None = None
    for index, event in enumerate(events):
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        if event.get("kind") == "automation.state_changed" and payload.get("status") == "blocked":
            blocked = (index, event, payload)
    if blocked is None:
        return None
    blocked_index, blocked_event, payload = blocked
    if (payload.get("error") != "环境配置超过十分钟时限，已停止"
            or payload.get("error_type") != "LocalRunError"
            or payload.get("phase") != "preparing_environment"
            or payload.get("task_code") not in {"", None}):
        return None
    blocked_ts = _event_epoch(blocked_event)
    if blocked_ts is None:
        return None
    automation = run.artifacts.get("automation") or {}
    if problem.workflow_state in {"fixing", "reverifying"}:
        if not _previously_confirmed_session(problem, run):
            return None
        previous = run.artifacts.get("recovery_session") or {}
        current_hashes = dict(run_approved_baseline_hashes(run))
        previous_baseline = previous.get("baseline_hashes")
        if previous_baseline != source_hashes:
            if not (
                previous_baseline == current_hashes
                and current_hashes.get("PLAN") != source_hashes.get("PLAN")
                and _approved_plan_timeout_chain(run, source_hashes) is not None
            ):
                return None
        if problem.problem_id not in (previous.get("problem_ids") or []):
            return None
        if not (previous.get("resume_checks") or {}).get(problem.problem_id):
            return None
        if problem.latest_execution_id:
            return None
    elif automation.get("status") != "blocked":
        # A fresh timeout must still be the current blocked interruption.
        return None
    if not _confirmed_timeout_current_state_ok(
        run, problem, source_hashes=source_hashes, plan_hash=plan_hash,
        blocked_index=blocked_index, automation=automation,
        verified_rejected_problem_ids=verified_rejected_problem_ids,
    ):
        return None
    return blocked_index, blocked_event, blocked_ts


def _plan_timeout_structured_record(
    path: Path, *, run: Any, source_hashes: dict[str, str], plan_hash: str,
) -> dict[str, Any] | None:
    from app.workspace.execution_environment import ENVIRONMENT_PLAN_TIMEOUT_SECONDS

    try:
        if path.stat().st_size > 1_000_000:
            return None
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    if path.name != f"environment-plan-timeout-{digest}.json":
        return None
    try:
        record = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(record, dict):
        return None
    expected_timeout = float(ENVIRONMENT_PLAN_TIMEOUT_SECONDS)
    if (record.get("schema_version") != 1
            or record.get("run_id") != run.id
            or record.get("project_id") != run.project_id
            or record.get("plan_hash") != plan_hash
            or record.get("baseline_hashes") != source_hashes
            or record.get("phase") != "preparing_environment"
            or record.get("error_type") != "LocalRunError"
            or record.get("failure_kind") != "environment_plan_timeout"
            or record.get("recorded_by") != "platform-environment-planner"
            or record.get("stage") != "environment_planning"
            or record.get("workspace") != f"runs/{run.id}/repo"
            or record.get("timeout_s") != expected_timeout
            or expected_timeout <= 0):
        return None
    failure_id = record.get("failure_id")
    if not isinstance(failure_id, str):
        return None
    try:
        uuid.UUID(failure_id)
    except (ValueError, AttributeError, TypeError):
        return None
    return record


def _plan_timeout_new_event_binding(
    run: Any, record: dict[str, Any], *, blocked_index: int, blocked_ts: float,
    source_hashes: dict[str, str], plan_hash: str,
) -> bool:
    events = [event for event in (getattr(run, "events", None) or []) if isinstance(event, dict)]
    timed: tuple[int, dict[str, Any], dict[str, Any]] | None = None
    for index, event in enumerate(events):
        if event.get("kind") == "automation.environment_plan_timeout":
            payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
            timed = (index, event, payload)
    if timed is None:
        return False
    timeout_index, timeout_event, payload = timed
    if timeout_index >= blocked_index:
        return False
    if (payload.get("failure_id") != record.get("failure_id")
            or payload.get("workspace") != record.get("workspace")
            or payload.get("timeout_s") != record.get("timeout_s")
            or payload.get("phase") != "preparing_environment"
            or payload.get("plan_hash") != plan_hash
            or payload.get("baseline_hashes") != source_hashes):
        return False
    timeout_ts = _event_epoch(timeout_event)
    if timeout_ts is None or timeout_ts > blocked_ts + 5:
        return False
    agent = _plan_timeout_session_start(events, timeout_index, str(record.get("workspace") or ""))
    if agent is None:
        return False
    elapsed = timeout_ts - agent[1]
    limit = float(record["timeout_s"])
    if not (limit * 0.8 <= elapsed <= limit + 300):
        return False
    if any(event.get("kind") == "automation.environment_ready"
           for event in events[timeout_index + 1:blocked_index]):
        return False
    return True


def _plan_timeout_historical_diagnostic(
    bench: Any, run: Any, problem: Any, *,
    blocked_ts: float, blocked_index: int,
) -> tuple[bool, float | None]:
    diagnostic_path = (Path(bench.data_dir) / "diagnostics" / f"automation-{run.id}.log").resolve()
    if not any(
        isinstance(uri, str) and Path(uri).resolve() == diagnostic_path
        for uri in problem.evidence_refs
    ):
        return False, None
    try:
        if diagnostic_path.stat().st_size > 1_000_000:
            return False, None
        text = diagnostic_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False, None
    lines = text.strip().splitlines()
    starts = [index for index, line in enumerate(lines) if line.startswith("time=")]
    if not starts:
        return False, None
    body = lines[starts[-1]:]
    header = body[0]
    if f"run={run.id} phase=preparing_environment " not in header:
        return False, None
    try:
        diagnostic_ts = float(header.split()[0].removeprefix("time="))
    except (IndexError, ValueError):
        return False, None
    if not any(" in prepare" in line for line in body):
        return False, None
    if not any('raise LocalRunError("环境配置超过十分钟时限，已停止") from None' in line for line in body):
        return False, None
    if body[-1] != "app.workspace.local_run.LocalRunError: 环境配置超过十分钟时限，已停止":
        return False, None
    events = [event for event in (getattr(run, "events", None) or []) if isinstance(event, dict)]
    planning = _plan_timeout_session_start(events, blocked_index, f"runs/{run.id}/repo")
    if planning is None:
        return False, None
    if not (-5 <= blocked_ts - diagnostic_ts <= 120):
        return False, None
    elapsed = diagnostic_ts - planning[1]
    if not (570 <= elapsed <= 900):
        return False, None
    return True, diagnostic_ts


def _environment_plan_timeout_evidence(
    bench: Any, run: Any, problem: Any, *,
    verified_rejected_problem_ids: frozenset[str] = frozenset(),
) -> bool:
    """Verify either the platform's own frozen fact or a corroborated C history."""
    from app.workflow.plan_lineage import approved_plan_path

    source_hashes = dict(problem.baseline_hashes or {})
    plan_hash = str(source_hashes.get("PLAN") or "")
    if (problem.kind != "unknown" or not plan_hash
            or problem.signature != f"automatic-session:preparing_environment:LocalRunError:{plan_hash}"):
        return False
    if not any(ref.kind == "check" and ref.id == "automation:preparing_environment" for ref in problem.source_refs):
        return False
    if approved_plan_path(run, source_hashes) is None:
        return False
    binding = _plan_timeout_event_binding(
        run, problem, source_hashes=source_hashes, plan_hash=plan_hash,
        verified_rejected_problem_ids=verified_rejected_problem_ids,
    )
    if binding is None:
        return False
    blocked_index, _blocked_event, blocked_ts = binding
    frozen_dir = (Path(bench.run_directory(run)) / "evidence" / "failures").resolve()
    candidates: list[Path] = []
    for uri in problem.evidence_refs:
        try:
            path = Path(uri).resolve()
        except (OSError, ValueError):
            continue
        if path.parent == frozen_dir and path.name.startswith("environment-plan-timeout-") and path.suffix == ".json":
            candidates.append(path)
    if candidates:
        for path in candidates:
            record = _plan_timeout_structured_record(
                path, run=run, source_hashes=source_hashes, plan_hash=plan_hash,
            )
            if record is None:
                continue
            if _plan_timeout_new_event_binding(
                run, record, blocked_index=blocked_index, blocked_ts=blocked_ts,
                source_hashes=source_hashes, plan_hash=plan_hash,
            ):
                return True
        return False
    ok, _diagnostic_ts = _plan_timeout_historical_diagnostic(
        bench, run, problem, blocked_ts=blocked_ts, blocked_index=blocked_index,
    )
    return ok


def _confirmed_environment_plan_timeout(
    bench: Any, problem: Any, run: Any, confirmed: bool, *,
    verified_rejected_problem_ids: frozenset[str] = frozenset(),
) -> bool:
    # A new failure round always needs the owner's fresh confirmation; the
    # previous recovery decision cannot silently cover a second failure.
    if not confirmed:
        return False
    limit = int((run.limits.get("orchestrator") or {}).get("run_token_budget") or 0)
    if limit and run.tokens_used >= limit:
        return False
    return _environment_plan_timeout_evidence(
        bench, run, problem, verified_rejected_problem_ids=verified_rejected_problem_ids,
    )


def _confirmed_environment_timeout(bench: Any, problem: Any, run: Any, confirmed: bool) -> bool:
    previous = run.artifacts.get("recovery_session") or {}
    prior_confirmation = (_previously_confirmed_session(problem, run)
                          and bool((previous.get("resume_checks") or {}).get(problem.problem_id)))
    if not confirmed and not prior_confirmation:
        return False
    limit = int((run.limits.get("orchestrator") or {}).get("run_token_budget") or 0)
    if limit and run.tokens_used >= limit:
        return False
    return _environment_timeout_evidence(bench, run, problem)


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
    confirmed_environment_timeouts: set[str] = set()
    confirmed_environment_plan_timeouts: set[str] = set()
    checkpoints: dict[str, str] = {}
    previous = run.artifacts.get("recovery_session") or {}
    authorization_id = str(uuid.uuid4())
    automation_problems = (run.artifacts.get("automation") or {}).get("problems") or []
    rejected_ids = {
        str(item.get("problem_id") or "")
        for item in automation_problems
        if isinstance(item, dict) and item.get("state") == "rejected" and item.get("problem_id")
    }
    verified_rejected_problem_ids = await _verified_rejected_problem_ids(bench, run, rejected_ids)
    async with bench.db_session() as session:
        repository = ProblemRepository(session)
        problems = await repository.list(run.id, include_closed=False)
        for problem in problems:
            timeout = _confirmed_timeout(problem, run, confirmed_interruption)
            environment_timeout = _confirmed_environment_timeout(bench, problem, run, confirmed_interruption)
            environment_plan_timeout = _confirmed_environment_plan_timeout(
                bench, problem, run, confirmed_interruption,
                verified_rejected_problem_ids=verified_rejected_problem_ids,
            )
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
            if environment_timeout:
                confirmed_environment_timeouts.add(problem.problem_id)
            if environment_plan_timeout:
                confirmed_environment_plan_timeouts.add(problem.problem_id)
            if (not timeout and not environment_timeout and not environment_plan_timeout and not budget
                    and not problem.signature.startswith(("automatic-failure:", "plan-dependencies:"))) or problem.latest_execution_id:
                raise ValueError(f"{problem.title}（{problem.problem_id}）尚未处理或仍有执行，请在返工详情中核实；不会自动忽略未知问题")
            if problem.workflow_state not in {"needs_triage", "needs_decision", "planned", "fixing", "reverifying"}:
                raise ValueError("存在暂缓或尚未完成诊断的问题，请先在返工详情中处理")
            if problem.kind == "plan_gap":
                if svc._adopted_baseline_candidate(run, problem.problem_id, "plan_rework") is None:
                    raise ValueError("请先审查并批准修订的 PLAN，再确认自动恢复")
            if (problem.kind == "unknown" and "token_budget" not in problem.detail
                    and not timeout and not environment_timeout and not environment_plan_timeout and not budget):
                raise ValueError("存在根因未知的问题，请先补充诊断")
            if timeout or environment_timeout or environment_plan_timeout or budget:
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
                            "人工确认已核实的依赖安装超时且当前可继续，核实未完成范围后续跑；保留原证据与消耗，不宣告业务检查通过"
                            if problem.problem_id in confirmed_environment_timeouts else
                            "人工确认已核实的600秒环境规划总超时且当前可继续，核实未完成范围后续跑；保留原证据与消耗，不宣告业务检查通过"
                            if problem.problem_id in confirmed_environment_plan_timeouts else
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

"""Explicit, plan-bound local execution for trusted projects.

The lease exists only in this process and its driver context. Neither an old
snapshot nor an unrelated HTTP execution request can borrow its authority.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import time
import traceback
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from app.bots.snapshot import freeze_bot_pins
from app.errors import GrantRejected, ValidationFailed
from app.execution.baseline import hash_artifact
from app.execution.run_profile import PROFILE_LEGACY, run_execution_profile
from app.schemas.docs import TaskGraph
from app.tools.sandbox import command_allowed
from app.workflow.invalidation import baseline_drift
from app.workspace.local_run import ACTIVE, LocalRunError

_DRIVER: ContextVar[str | None] = ContextVar("local_automation_driver", default=None)
ACTIVE_STATES = {"preparing", "executing", "accepting", "starting", "paused", "waiting_rework"}
logger = logging.getLogger(__name__)


def interrupted_task_codes(run: Any) -> list[str]:
    stopped = (run.artifacts.get("automation") or {}).get("status") in {"blocked", "interrupted"}
    return [code for code, task in run.tasks.items()
            if task.get("needs_reconciliation") or (stopped and task.get("state") in {"running", "verifying"})]


class AutomationError(ValueError):
    pass


def _legacy_rework_schema_missing(exc: BaseException) -> bool:
    text = " ".join(str(part) for part in (exc, *getattr(exc, "args", ()))).lower()
    return "no such table" in text


def automation_wait_state(
    problem_states: list[str],
    *,
    pending_gates: int = 0,
    task_states: list[str] | None = None,
) -> str:
    """Classify a wait without ending the automation session.

    Active repair/verification is ``waiting_rework``; a human decision (problem
    or gate) is ``waiting_decision``.  A genuinely dead task still raises in
    the driver, so this function returns ``""`` for it.
    """
    if any(state in {"fixing", "reverifying"} for state in problem_states):
        return "waiting_rework"
    if any(state not in {"resolved", "rejected", "accepted_risk"} for state in problem_states):
        return "waiting_decision"
    if pending_gates:
        return "waiting_decision"
    return ""


class ProjectAutomation:
    timeout_s = 3600

    def __init__(self, bench: Any) -> None:
        self.bench = bench
        self.tasks: dict[str, asyncio.Task] = {}
        self.leases: dict[str, dict[str, Any]] = {}
        self.lock = asyncio.Lock()
        for run in bench.runs.values():
            record = run.artifacts.get("automation")
            if record and record.get("status") in ACTIVE_STATES:
                record.update(status="interrupted", error="工作台已重启，请重新确认自动执行")
                bench._persist_snapshot(run)
            if record and record.get("status") in {"blocked", "interrupted"}:
                self._mark_interrupted_tasks(run)

    def _mark_interrupted_tasks(self, run: Any) -> None:
        pending = {code: task["state"] for code, task in run.tasks.items()
                   if task.get("state") in {"running", "verifying"}}
        if not pending:
            return
        self.bench._mark_unknown_executions(run, pending)
        for code in pending:
            self.bench._set_state(run, run.tasks[code], "interrupted", reason="自动执行已停止，等待人工确认未完成尝试", actor="system")
        self.bench._persist_snapshot(run)

    def authorized(self, run: Any) -> bool:
        lease = self.leases.get(run.id)
        if not lease or _DRIVER.get() != run.id:
            return False
        return (
            run_execution_profile(run) == PROFILE_LEGACY
            and time.monotonic() < lease["deadline"]
            and run.project_id == lease["project_id"]
            and not self.bench.projects[run.project_id].get("archived")
            and run.status != "terminated"
            and not baseline_drift(run)
            and hash_artifact(run.artifacts.get("plan") or {}) == lease["plan_hash"]
            and dict(run.approved_baseline_hashes) == lease["baselines"]
            and set(run.tasks) == lease["task_codes"]
            and all(
                hash_artifact(task["card"]) == lease["cards"].get(code)
                for code, task in run.tasks.items()
            )
        )

    def check(self, run: Any) -> None:
        if not self.authorized(run):
            raise GrantRejected("automation_authorization_expired", "自动执行授权已失效，请重新确认", status_code=409)

    def state(self, run: Any) -> dict[str, Any] | None:
        return copy.deepcopy(run.artifacts.get("automation"))

    def update(self, run: Any, status: str, **fields: Any) -> None:
        record = run.artifacts["automation"]
        record.update(status=status, **fields)
        self.bench.emit(run, "automation.state_changed", run.id, {"status": status, **fields})
        self.bench._persist_snapshot(run)

    async def start(
        self, run: Any, *, gate_id: str, plan_hash: str, expected_revision: int,
        resume_failed_tasks: bool = False, additional_task_tokens: dict[str, int] | None = None,
        reconcile_obsolete_attempts: bool = False,
    ) -> dict[str, Any]:
        bench = self.bench
        async with self.lock:
            existing = self.tasks.get(run.id)
            if existing and not existing.done():
                if (run.artifacts.get("automation") or {}).get("status") not in ACTIVE_STATES:
                    raise AutomationError("上次执行正在收尾，请稍后刷新重试")
                if plan_hash != self.leases[run.id]["plan_hash"]:
                    raise AutomationError("计划已改变，请刷新后重新确认")
                return self.state(run)
            bench._reject_retired(run)
            bench._local_project(run.project_id)
            if run_execution_profile(run) != PROFILE_LEGACY:
                raise AutomationError("此入口仅用于显式授权的可信项目本机执行，不替代隔离执行授权")
            if run.revision != expected_revision:
                raise AutomationError("运行已改变，请刷新后重新确认")
            if not run.artifacts.get("spec") or not run.artifacts.get("plan"):
                raise AutomationError("需要完整的需求规格和任务计划")
            if plan_hash != hash_artifact(run.artifacts["plan"]):
                raise AutomationError("计划已改变，请刷新后重新确认")
            graph = TaskGraph.model_validate(run.artifacts["plan"])
            if not graph.tasks or any(
                not card.acceptance or any(
                    not command_allowed(list(check.cmd), bench._whitelist(), bench._forbidden())
                    for check in card.acceptance
                ) for card in graph.tasks
            ):
                raise AutomationError("任务必须包含可执行的白名单验收命令")
            if baseline_drift(run):
                raise AutomationError("批准的基线已改变，请先重新审批")
            if run.status in {"done", "terminated"}:
                raise AutomationError("此运行已结束")
            gate = next((g for g in reversed(run.gates) if g["kind"] == "PLAN基线确认"), None)
            if not gate or gate["id"] != gate_id or gate["status"] not in {"pending", "approved"}:
                raise AutomationError("请先确认当前任务计划")
            candidate = bench._candidate_gate_binding(run, gate)
            if candidate is not None and (gate["status"] != "approved" or candidate.get("status") != "adopted"):
                raise AutomationError("请先完成候选基线的审批，再授权自动执行")
            pending_others = [g for g in run.gates if g["status"] == "pending" and g["id"] != gate_id]
            if pending_others:
                all_done = bool(run.tasks) and all(task.get("state") == "done" for task in run.tasks.values())
                # A pending passing acceptance gate may coexist with stale tasks
                # from an approved rework round; those tasks must run again
                # before the gate can be resolved.
                all_finished = bool(run.tasks) and all(
                    task.get("state") in {"done", "stale"} for task in run.tasks.values()
                )
                if not (
                    len(pending_others) == 1
                    and (all_done or all_finished)
                    and str(run.engine.current) == "8"
                    and pending_others[0].get("kind") == "验收确认"
                    and bool((pending_others[0].get("payload") or {}).get("pass"))
                ):
                    raise AutomationError("请先处理其他待确认事项")
            if any(
                other.project_id == run.project_id and other.id != run.id
                and (other.artifacts.get("automation") or {}).get("status") in ACTIVE_STATES
                for other in bench.runs.values()
            ):
                raise AutomationError("该项目已有自动执行会话")
            if bench.local_runner.snapshot(run.project_id)["status"] in ACTIVE:
                raise AutomationError("请先停止项目应用，避免开发过程中修改运行中的依赖")
            names = await bench.member_display_names(run.project_id)
            if not names:
                raise AutomationError("请先为项目添加可执行任务的 Bot")
            if gate["status"] == "pending":
                if run.artifacts.get("design_input"):
                    raise AutomationError("请先单独确认任务计划；批准计划与授权执行是两个操作")
                await bench.resolve_gate(
                    run, gate_id, "approve",
                    {"reason": "批准当前计划并授权本机自动执行"},
                    expected_revision=expected_revision,
                )
            interrupted = interrupted_task_codes(run)
            if not run.tasks or (interrupted and not (resume_failed_tasks and reconcile_obsolete_attempts)):
                raise AutomationError("没有可执行任务，或上次任务需要人工核实")
            additions = additional_task_tokens or {}
            if not resume_failed_tasks and any(task.get("state") in {"failed", "needs_human"} for task in run.tasks.values()):
                raise AutomationError("存在失败任务，请明确确认恢复范围后重试")
            for code, amount in additions.items():
                if (
                    not resume_failed_tasks or code not in run.tasks or type(amount) is not int
                    or amount < 0 or amount > 1_000_000_000_000
                ):
                    raise AutomationError("额外任务预算必须绑定本次恢复的有效任务和非负整数")
            global_limit = int((run.limits.get("orchestrator") or {}).get("run_token_budget") or 0)
            if global_limit and (run.tokens_used >= global_limit or sum(additions.values()) > global_limit - run.tokens_used):
                raise AutomationError("运行总预算不足，未扩大总预算或清除历史消耗")
            if (candidate and candidate.get("source_kind") == "delivery") or (
                run.tasks and all(t["state"] == "done" for t in run.tasks.values()) and run.engine.current == "8"
            ):
                resume_failed_tasks = True
            if resume_failed_tasks:
                recoverable = {
                    code for code, task in run.tasks.items()
                    if task.get("state") in {"failed", "needs_human"}
                }
                blocked_subjects = []
                for code, task in run.tasks.items():
                    if task.get("state") != "blocked":
                        continue
                    waiting_on_recoverable = bool(task.get("blocked_by")) and set(task.get("blocked_by") or []) <= recoverable
                    if (
                        waiting_on_recoverable
                        and not task.get("needs_reconciliation")
                        and not task.get("rework_blocked_by")
                        and not task.get("paused")
                    ):
                        continue
                    blocked_subjects.append(code)
                if blocked_subjects:
                    raise AutomationError(
                        f"{blocked_subjects[0]} 仍被阻塞，请先走返工或解除阻塞流程；不能通过整次运行恢复直接重调度"
                    )
                for code, task in run.tasks.items():
                    if task.get("state") not in {"failed", "needs_human"}:
                        continue
                    if task.get("paused") and not (task.get("needs_reconciliation") and reconcile_obsolete_attempts):
                        raise AutomationError(f"{code} 仍被人工暂停，请先处理")
                    if int(task.get("tokens_used") or 0) >= bench.task_token_limit(run, task) + additions.get(code, 0):
                        raise AutomationError(f"{code} 任务预算不足，请明确批准额外任务预算；原消耗保留")
                from app.workflow.rework.failures import authorize_recovery

                try:
                    self._mark_interrupted_tasks(run)
                    if reconcile_obsolete_attempts:
                        from app.workflow.reconciliation import preflight_retry_reconciliation

                        issues = preflight_retry_reconciliation(bench, run)
                        if issues:
                            raise AutomationError("恢复预检查未通过：" + "；".join(issues) + "。尚未核实任何旧尝试，请处理后重新确认恢复。")
                        for code, task in run.tasks.items():
                            if not task.get("needs_reconciliation"):
                                continue
                            for attempt in list(bench._unresolved_attempts(run, code, task)):
                                same_baseline = dict(attempt.get("baseline_hashes") or {}) == dict(run.approved_baseline_hashes)
                                await bench.resolve_reconciliation(
                                    run, code, "mark_failed_safe_retry" if same_baseline else "mark_obsolete_safe_retry", task["revision"], actor="owner",
                                    attempt_id=attempt["attempt_id"], reason="人工确认旧尝试未完成，按已批准的局部任务计划重新执行",
                                    verified_safe_scope="保留原分支、代码和消耗；只重试已批准候选覆盖的任务写入范围：" + ", ".join(task["card"].get("write_set", [])),
                                    risk_accepted=True,
                                )
                    await authorize_recovery(bench, run, confirmed_interruption=reconcile_obsolete_attempts)
                except ValueError as exc:
                    raise AutomationError(str(exc)) from exc
                for code, amount in additions.items():
                    if amount:
                        run.artifacts.setdefault("task_budget_extensions", []).append({
                            "task_code": code, "additional_tokens": amount, "plan_hash": plan_hash,
                            "actor": "owner", "approved_at": bench.clock(),
                        })
                for task in run.tasks.values():
                    if task["state"] in {"failed", "needs_human"}:
                        bench._set_state(run, task, "recovery_approved", reason="人工确认本次恢复范围；历史预算保留", actor="owner")
            run.paused = False
            record = {
                "status": "preparing", "plan_hash": plan_hash, "gate_id": gate_id,
                "execution": "trusted_local", "error": "", "services": [],
                "approved_at": bench.clock(),
            }
            run.artifacts["automation"] = record
            self.leases[run.id] = {
                "deadline": time.monotonic() + self.timeout_s, "project_id": run.project_id,
                "plan_hash": plan_hash, "baselines": dict(run.approved_baseline_hashes),
                "task_codes": set(run.tasks),
                "cards": {code: hash_artifact(task["card"]) for code, task in run.tasks.items()},
            }
            self.update(run, "preparing")
            self.tasks[run.id] = asyncio.create_task(self._drive(run))
            return self.state(run)

    async def _rework_waiting(self, run: Any) -> dict[str, Any]:
        """Active problems are a waiting condition, not an automation failure."""
        try:
            from app.workflow.rework.repository import ProblemRepository

            async with self.bench.db_session() as session:
                problems = await ProblemRepository(session).list(run.id, include_closed=False)
            recovery = run.artifacts.get("recovery_session") or {}
            owned = set(recovery.get("problem_ids", [])) if (
                recovery.get("status") == "executing" and self.authorized(run)
                and recovery.get("baseline_hashes") == dict(run.approved_baseline_hashes)
            ) else set()
            return {
                "problems": [
                    {"problem_id": item.problem_id, "state": item.workflow_state}
                    for item in problems
                    if item.problem_id not in owned
                ]
            }
        except Exception as exc:  # noqa: BLE001 - only missing legacy fixture tables are empty
            if _legacy_rework_schema_missing(exc):
                return {"problems": []}
            from app.workspace.environment_plan import project_secrets, safe_text

            secrets: set[str] = set()
            project = self.bench.projects.get(run.project_id) or {}
            if project.get("directory"):
                secrets = project_secrets(Path(project["directory"]))
            logger.error(
                "Rework problem query failed for run %s: %s",
                run.id,
                safe_text(str(exc), secrets)[:500],
            )
            raise AutomationError("返工问题查询失败，已停止调度") from exc

    async def _wait_unpaused(self, run: Any, status: str) -> None:
        while run.paused and run.status != "terminated":
            budget = self.bench.budget(run)
            if budget["limit"] and budget["used"] >= budget["limit"]:
                raise AutomationError("运行总模型预算已耗尽；请在额度管理中人工追加后重新确认恢复")
            if (run.artifacts["automation"]).get("status") != "paused":
                self.update(run, "paused")
            await asyncio.sleep(.1)
        self.check(run)
        if run.artifacts["automation"]["status"] == "paused":
            self.update(run, status)

    async def _drive(self, run: Any) -> None:
        bench = self.bench
        token = _DRIVER.set(run.id)
        owns_app = False
        phase = "preparing_environment"
        task_code = ""
        try:
            async with asyncio.timeout(self.timeout_s):
                self.check(run)
                # Older approved plans may predate producer/verification edge
                # validation. Stop before spending model tokens on an invalid
                # execution order; expose a reviewable PLAN recovery instead.
                from app.schemas.docs import DesignDoc
                from app.workflow.rework.plan_repair import repair_plan_dependencies

                if run.artifacts.get("design"):
                    _, dependency_changes = repair_plan_dependencies(
                        TaskGraph.model_validate(run.artifacts["plan"]), DesignDoc.model_validate(run.artifacts["design"])
                    )
                    if dependency_changes:
                        from app.workflow.rework.failures import inspect_failed_run

                        await inspect_failed_run(bench, run)
                        self.update(run, "waiting_decision", error="计划存在联调依赖问题，请审查退回建议并批准修订计划")
                        return
                repo = bench._ensure_run_repo(run)
                if run.artifacts.get("workflow_adopted_candidates"):
                    from app.workspace.gitops import sync_approved_plan

                    await asyncio.to_thread(sync_approved_plan, repo, run.id, run.artifacts["plan"], run.approved_baseline_hashes["PLAN"])
                if any(t["state"] != "done" for t in run.tasks.values()):
                    await bench.prepare_automation_environment(run, repo, initial=True)
                    phase = "assigning_bots"
                    for code in run.tasks:
                        task_code = code
                        await bench._auto_assign_task(run, code)
                        if not (run.tasks[code].get("assignment") or {}).get("assignee_bot_id"):
                            raise AutomationError(f"{code} 没有可用的项目 Bot")
                    phase = "freezing_bot_pins"
                    task_code = ""
                    await freeze_bot_pins(
                        run.id,
                        sorted({t["assignment"]["assignee_bot_id"] for t in run.tasks.values()}),
                        db_path=bench.db_path,
                    )
                    self.update(run, "executing")
                    phase = "executing_tasks"
                while any(t["state"] != "done" for t in run.tasks.values()):
                    await self._wait_unpaused(run, "executing")
                    started = await bench.schedule_once(run)
                    self.check(run)
                    queue = getattr(bench, "_rework_decision_queue", None)
                    from app.workflow.rework.task_revision import stage_revision_batch

                    await stage_revision_batch(bench, run)
                    pending_local_candidate = any(candidate.get("status") == "pending" and candidate.get("mode") == "task_revision"
                                                  for candidate in (run.artifacts.get("workflow_candidates") or {}).values())
                    if (queue and queue.has_pending(run.id)) or pending_local_candidate:
                        self.update(run, "waiting_decision", error="", pending_local_revision=True)
                        return
                    if run.artifacts.get("recovery_session"):
                        from app.workflow.rework.failures import verify_recovered_run

                        await verify_recovered_run(bench, run, partial=True)
                    process_auto_rework = getattr(bench, "process_auto_rework", None)
                    auto_outcomes = await process_auto_rework(run) if process_auto_rework else []
                    if run.paused:
                        await self._wait_unpaused(run, "executing")
                        continue
                    if auto_outcomes:
                        self.check(run)
                        if any(
                            item.get("status") in {"resolved", "verification_pending", "execution_failed"}
                            for item in auto_outcomes
                        ):
                            continue
                    waiting = await self._rework_waiting(run)
                    pending_gates = [g for g in run.gates if g["status"] == "pending"]
                    wait_state = automation_wait_state(
                        [str(item["state"]) for item in waiting["problems"]],
                        task_states=[str(t["state"]) for t in run.tasks.values()],
                    )
                    if wait_state == "waiting_rework":
                        from app.workflow.rework.service import ReworkService

                        await ReworkService(bench).process_pending_verifications(run, actor="automation")
                        self.check(run)
                        waiting = await self._rework_waiting(run)
                        wait_state = automation_wait_state(
                            [str(item["state"]) for item in waiting["problems"]],
                            task_states=[str(t["state"]) for t in run.tasks.values()],
                        )
                    if wait_state:
                        self.update(
                            run,
                            wait_state,
                            problems=waiting["problems"],
                            gates=[g["id"] for g in pending_gates],
                        )
                        if wait_state == "waiting_decision":
                            # A human decision can take arbitrarily long.  Do not
                            # keep a background worker/lease alive for an hour;
                            # persist the result and end this automation session.
                            return
                        await asyncio.sleep(.2)
                        continue
                    if pending_gates:
                        # A pending passing acceptance gate may still be on the
                        # board when approved rework left stale tasks to rerun.
                        # Keep it pending while those tasks run; accepting will
                        # reuse it after independent product verification.
                        only_pending_acceptance = (
                            len(pending_gates) == 1
                            and pending_gates[0].get("kind") == "验收确认"
                            and bool((pending_gates[0].get("payload") or {}).get("pass"))
                            and str(run.engine.current) == "8"
                        )
                        if not only_pending_acceptance:
                            # No active rework problem owns this gate: the legacy
                            # semantics remain "blocked, human must look", not an
                            # indefinitely waiting automation worker.
                            raise AutomationError("任务产生了需要人工确认的问题")
                    blocked_by_rework = any(t.get("rework_blocked_by") for t in run.tasks.values())
                    if blocked_by_rework:
                        self.update(run, "waiting_rework")
                        await asyncio.sleep(.2)
                        continue
                    if not started or any(
                        t["state"] in {"needs_human", "budget_or_stuck", "blocked", "failed"}
                        for t in run.tasks.values()
                    ):
                        raise AutomationError("任务执行受阻，请查看任务错误与日志")
                phase = "accepting"
                self.update(run, "accepting", phase=phase, task_code="")
                await self._wait_unpaused(run, "accepting")
                if run.artifacts.get("recovery_session"):
                    from app.workflow.rework.failures import verify_recovered_run

                    await verify_recovered_run(bench, run)
                if run.artifacts["automation"].get("task_code"):
                    self.update(run, "accepting", task_code="")
                await self._wait_unpaused(run, "accepting")
                try:
                    result = await bench.accept(run)
                except ValidationFailed as exc:
                    raise AutomationError(str(exc)) from exc
                if result["status"] == "delivery_repair":
                    self.update(run, "waiting_decision", error="交付入口检查未通过，已生成局部返工计划。请核对新增任务并批准。")
                    return
                gate = result["gate"]
                report = gate.get("payload", {}).get("report") or {}
                if any(item.get("manual") for item in [*report.get("features", []), *report.get("nonfunc", [])]):
                    raise AutomationError("包含人工验收项，已完成自动检查，等待人工核实")
                if not gate.get("payload", {}).get("pass"):
                    raise AutomationError("集成验收未通过，未自动批准或启动应用")
                if run.artifacts.get("design_input") and getattr(bench, "simulated_executor", None) is None:
                    from app.workflow.delivery import inspect_delivery

                    integrated_root = bench.run_directory(run) / "repo"
                    delivery_info = await asyncio.to_thread(inspect_delivery, integrated_root)
                    if delivery_info.get("kind") == "service":
                        product = await bench.verify_run_product(run)
                        if product.get("status") != "passed":
                            reason = "；".join((product.get("errors") or [])[:4]) or product.get("reason") or "业务验收未通过"
                            raise AutomationError(f"产品真实验收未通过：{reason}")
                self.check(run)
                await bench.resolve_gate(run, gate["id"], "approve", {"reason": "已授权自动验收，真实验收通过"}, actor="automation")
                await self._wait_unpaused(run, "starting")
                phase = "starting_application"
                self.update(run, "starting")
                from app.workspace.projects import checked_git

                project_root = Path(bench.projects[run.project_id]["directory"])
                integrated = checked_git(bench.run_directory(run) / "repo", "rev-parse", "HEAD")
                try:
                    checked_git(project_root, "merge-base", "--is-ancestor", integrated, "HEAD")
                except RuntimeError as exc:
                    raise AutomationError("验收已通过，但代码尚未汇入项目分支，未启动旧代码") from exc
                state = await bench.project_local_status(run.project_id)
                delivery = state.get("delivery")
                if delivery:
                    if delivery["issues"]:
                        raise AutomationError("项目交付检查未通过：" + "；".join(delivery["issues"][:4]))
                    self.update(run, "completed", phase="external_preview", delivery=delivery, services=[])
                    return
                if state["status"] in ACTIVE:
                    raise AutomationError("已有应用会话，未接管或替换")
                await bench.start_project_local(run.project_id, state["config_hash"], state["source_hash"])
                owns_app = True
                while True:
                    self.check(run)
                    state = await bench.project_local_status(run.project_id)
                    if state["status"] == "running":
                        self.update(run, "completed", services=state["services"])
                        owns_app = False
                        return
                    if state["status"] in {"failed", "stopped", "interrupted"}:
                        raise AutomationError(state.get("error") or "应用未能启动")
                    await asyncio.sleep(.1)
        except asyncio.CancelledError:
            self._mark_interrupted_tasks(run)
            self.update(run, "interrupted", error="自动执行已停止；不会自动重放未确认的操作")
            raise
        except Exception as exc:
            self._mark_interrupted_tasks(run)
            from app.workspace.environment_plan import project_secrets, safe_text

            error = (
                "自动执行超过时限，已停止" if isinstance(exc, TimeoutError) else
                str(exc) if isinstance(exc, (AutomationError, LocalRunError, GrantRejected)) else
                "自动执行失败，请检查任务和运行日志"
            )
            root = Path(bench.projects[run.project_id]["directory"])
            secrets = project_secrets(root)
            diagnostic = safe_text(
                f"time={time.time()} run={run.id} phase={phase} task={task_code}\n"
                + "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
                secrets,
            )
            # Format before logging: exc_info would expose the unredacted exception.
            logger.error("Automation failure\n%s", diagnostic)
            diagnostic_path = Path(bench.data_dir) / "diagnostics" / f"automation-{run.id}.log"
            try:
                diagnostic_path.parent.mkdir(parents=True, exist_ok=True)
                with diagnostic_path.open("a", encoding="utf-8") as handle:
                    handle.write(diagnostic + "\n")
            except OSError:
                logger.warning("Could not save automation diagnostic for run %s", run.id)
            if not isinstance(exc, (AutomationError, GrantRejected)):
                from app.workflow.rework.failures import record_automation_failure

                try:
                    await record_automation_failure(
                        bench, run, phase=phase, error_type=type(exc).__name__,
                        evidence=diagnostic_path, error=exc,
                    )
                except Exception:
                    # Do not use logger.exception: the chained original error may still
                    # contain project secrets that the diagnostic above already redacted.
                    logger.warning("Could not register automation failure for run %s", run.id)
            self.update(
                run, "blocked", error=safe_text(error, secrets)[:1200],
                error_type=type(exc).__name__, phase=phase, task_code=task_code,
            )
        finally:
            if owns_app:
                await bench.local_runner.stop(run.project_id)
            self.leases.pop(run.id, None)
            _DRIVER.reset(token)

    async def close(self) -> None:
        tasks = [task for task in self.tasks.values() if not task.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def stop(self, run: Any) -> dict[str, Any] | None:
        task = self.tasks.get(run.id)
        if task and not task.done():
            run.paused = True
            self.bench._generations.new_id(run.id)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            for item in run.tasks.values():
                if item["state"] in {"running", "verifying"}:
                    item["needs_reconciliation"] = True
            self.bench._persist_snapshot(run)
        return self.state(run)

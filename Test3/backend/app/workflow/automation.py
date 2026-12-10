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
from app.errors import GrantRejected
from app.execution.baseline import hash_artifact
from app.execution.run_profile import PROFILE_LEGACY, run_execution_profile
from app.schemas.docs import TaskGraph
from app.tools.sandbox import command_allowed
from app.workflow.invalidation import baseline_drift
from app.workspace.local_run import ACTIVE, LocalRunError

_DRIVER: ContextVar[str | None] = ContextVar("local_automation_driver", default=None)
ACTIVE_STATES = {"preparing", "executing", "accepting", "starting", "paused", "waiting_rework"}
logger = logging.getLogger(__name__)


class AutomationError(ValueError):
    pass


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

    async def start(self, run: Any, *, gate_id: str, plan_hash: str, expected_revision: int) -> dict[str, Any]:
        bench = self.bench
        async with self.lock:
            existing = self.tasks.get(run.id)
            if existing and not existing.done():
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
            if bench._candidate_gate_binding(run, gate) is not None:
                raise AutomationError("请先完成候选基线的审批，再授权自动执行")
            if any(g["status"] == "pending" and g["id"] != gate_id for g in run.gates):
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
                await bench.resolve_gate(
                    run, gate_id, "approve",
                    {"reason": "批准当前计划并授权本机自动执行"},
                    expected_revision=expected_revision,
                )
            if not run.tasks or any(t.get("needs_reconciliation") for t in run.tasks.values()):
                raise AutomationError("没有可执行任务，或上次任务需要人工核实")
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
            return {
                "problems": [
                    {"problem_id": item.problem_id, "state": item.workflow_state}
                    for item in problems
                ]
            }
        except Exception:  # noqa: BLE001 - legacy fixture DBs may not be ready
            return {"problems": []}

    async def _wait_unpaused(self, run: Any, status: str) -> None:
        while run.paused and run.status != "terminated":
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
                await bench.prepare_automation_environment(run, bench._ensure_run_repo(run), initial=True)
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
                    if run.paused:
                        await self._wait_unpaused(run, "executing")
                        continue
                    waiting = await self._rework_waiting(run)
                    pending_gates = [g for g in run.gates if g["status"] == "pending"]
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
                self.update(run, "accepting")
                await self._wait_unpaused(run, "accepting")
                result = await bench.accept(run)
                gate = result["gate"]
                report = gate.get("payload", {}).get("report") or {}
                if any(item.get("manual") for item in [*report.get("features", []), *report.get("nonfunc", [])]):
                    raise AutomationError("包含人工验收项，已完成自动检查，等待人工核实")
                if not gate.get("payload", {}).get("pass"):
                    raise AutomationError("集成验收未通过，未自动批准或启动应用")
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
            self.update(run, "interrupted", error="自动执行已停止；不会自动重放未确认的操作")
            raise
        except Exception as exc:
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

"""Explicit, plan-bound local execution for trusted projects.

The lease exists only in this process and its driver context. Neither an old
snapshot nor an unrelated HTTP execution request can borrow its authority.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from app.bots.snapshot import freeze_bot_pins
from app.docs.checks import check_task_acceptance
from app.errors import GrantRejected
from app.execution.baseline import hash_artifact
from app.execution.run_profile import PROFILE_LEGACY, run_execution_profile
from app.schemas.docs import TaskGraph
from app.workflow.invalidation import baseline_drift
from app.workspace.local_run import ACTIVE, LocalRunError

_DRIVER: ContextVar[str | None] = ContextVar("local_automation_driver", default=None)
logger = logging.getLogger(__name__)
ACTIVE_STATES = {"preparing", "executing", "accepting", "starting", "paused"}


class AutomationError(ValueError):
    pass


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

    def refresh_lease_cards(self, run: Any, *, reason: str, task_codes: list[str]) -> None:
        """Refresh the live lease after a local replan.

        SPEC/DESIGN approvals stay pinned to the human baseline. The PLAN digest
        moves with the replanned plan so the scheduler and the lease describe
        the same cards. Callers must already be inside the active driver; this
        refuses a drifted non-PLAN baseline or a missing driver context.
        """
        from app.execution.run_profile import store_approved_baseline_hash

        lease = self.leases.get(run.id)
        if lease is None or _DRIVER.get() != run.id:
            raise GrantRejected("automation_authorization_expired", "自动执行授权已失效，请重新确认", status_code=409)
        if run_execution_profile(run) != PROFILE_LEGACY or run.status == "terminated":
            raise GrantRejected("automation_authorization_expired", "自动执行授权已失效，请重新确认", status_code=409)
        if time.monotonic() >= float(lease.get("deadline") or 0):
            raise GrantRejected("automation_authorization_expired", "自动执行授权已失效，请重新确认", status_code=409)
        if run.project_id != lease.get("project_id"):
            raise GrantRejected("automation_authorization_expired", "自动执行授权已失效，请重新确认", status_code=409)
        pinned = dict(lease.get("baselines") or {})
        current = dict(run.approved_baseline_hashes)
        for key, value in pinned.items():
            if key == "PLAN":
                continue
            if current.get(key) != value:
                raise GrantRejected("automation_authorization_expired", "批准的基线已改变，请先重新审批", status_code=409)
        for key, value in current.items():
            if key == "PLAN":
                continue
            if pinned.get(key) != value:
                raise GrantRejected("automation_authorization_expired", "批准的基线已改变，请先重新审批", status_code=409)
        if baseline_drift(run):
            drifted = set(baseline_drift(run))
            if drifted - {"PLAN"}:
                raise GrantRejected("automation_authorization_expired", "批准的基线已改变，请先重新审批", status_code=409)
        plan_hash = hash_artifact(run.artifacts.get("plan") or {})
        if "PLAN" in pinned or "PLAN" in current:
            store_approved_baseline_hash(run, "PLAN", plan_hash)
        lease["baselines"] = dict(run.approved_baseline_hashes)
        lease["plan_hash"] = plan_hash
        lease["task_codes"] = set(run.tasks)
        lease["cards"] = {code: hash_artifact(task["card"]) for code, task in run.tasks.items()}
        self.bench.emit(
            run,
            "automation.local_replanned",
            run.id,
            {"reason": reason, "task_codes": list(task_codes)},
        )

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
            if not graph.tasks or any(check_task_acceptance(card) for card in graph.tasks):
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

    async def _wait_unpaused(self, run: Any, status: str) -> None:
        while run.paused and run.status != "terminated":
            if (run.artifacts["automation"]).get("status") != "paused":
                self.update(run, "paused")
            await asyncio.sleep(.1)
        self.check(run)
        if run.artifacts["automation"]["status"] == "paused":
            self.update(run, status)

    async def _complete_delivery(self, run: Any, owned: list[bool], **fields: Any) -> None:
        """Start the integrated app after acceptance. Does not approve any gate."""
        bench = self.bench
        self.check(run)
        await self._wait_unpaused(run, "starting")
        starting_fields = {}
        if "delivery_warnings" in fields:
            starting_fields["delivery_warnings"] = fields["delivery_warnings"]
        self.update(run, "starting", **starting_fields)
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
        owned[0] = True
        while True:
            self.check(run)
            state = await bench.project_local_status(run.project_id)
            if state["status"] == "running":
                self.update(run, "completed", services=state["services"], **fields)
                owned[0] = False
                return
            if state["status"] in {"failed", "stopped", "interrupted"}:
                analysis = state.get("analysis") or {}
                error_text = str(state.get("error") or "")
                no_web_entry = state["status"] == "failed" and (
                    (analysis.get("source") == "model" and analysis.get("config_digest") is None)
                    or (
                        state.get("config") is None
                        and "模型环境规划失败" not in error_text
                    )
                )
                if no_web_entry:
                    note = error_text or "验收已通过；当前项目无浏览器预览入口，代码已交付至项目仓库"
                    self.update(run, "completed", services=[], note=note, **fields)
                    owned[0] = False
                    return
                raise AutomationError(error_text or "应用未能启动")
            await asyncio.sleep(.1)

    def _blocked_reason(self, run: Any, blocked: list[dict[str, Any]]) -> str:
        done = sum(1 for task in run.tasks.values() if task.get("state") == "done")
        codes = ", ".join(str(task.get("code") or "") for task in blocked)
        notes = len(run.artifacts.get("team_messages") or [])
        return (
            f"任务执行受阻：已完成 {done} 个任务，受阻 {codes}。"
            f"协作记录 {notes} 条。请查看任务错误与团队对话，这次运行没有完成。"
        )

    async def _drive(self, run: Any) -> None:
        bench = self.bench
        token = _DRIVER.set(run.id)
        owned = [False]
        try:
            async with asyncio.timeout(self.timeout_s):
                self.check(run)
                await bench.prepare_automation_environment(run, bench._ensure_run_repo(run), initial=True)
                for code in run.tasks:
                    await bench._auto_assign_task(run, code)
                    if not (run.tasks[code].get("assignment") or {}).get("assignee_bot_id"):
                        raise AutomationError(f"{code} 没有可用的项目 Bot")
                assignee_ids = {t["assignment"]["assignee_bot_id"] for t in run.tasks.values()}
                active_ids = set(await bench.active_project_bot_ids(run.project_id))
                await freeze_bot_pins(
                    run.id,
                    sorted(assignee_ids | active_ids),
                    db_path=bench.db_path,
                )
                self.update(run, "executing")

                def _task_settled(task: dict[str, Any]) -> bool:
                    state = task.get("state")
                    if state == "done":
                        return True
                    return state == "skipped" and task.get("code") in run.skip_continue

                while any(not _task_settled(t) for t in run.tasks.values()):
                    await self._wait_unpaused(run, "executing")
                    started = await bench.schedule_once(run)
                    self.check(run)
                    if run.paused:
                        await self._wait_unpaused(run, "executing")
                        continue
                    if any(g["status"] == "pending" for g in run.gates):
                        raise AutomationError("任务产生了需要人工确认的问题")
                    blocked = [t for t in run.tasks.values() if t["state"] in {"needs_human", "budget_or_stuck", "blocked", "failed"}]
                    if blocked:
                        raise AutomationError(self._blocked_reason(run, blocked))
                    if not started and any(not _task_settled(t) for t in run.tasks.values()):
                        waiting = [t for t in run.tasks.values() if not _task_settled(t)]
                        raise AutomationError(self._blocked_reason(run, waiting))
                self.update(run, "accepting")
                await self._wait_unpaused(run, "accepting")
                result = await bench.accept(run, spawn_cr=False)
                max_cycles = int((run.limits.get("acceptance") or {}).get("max_fix_cycles") or 2)
                for _ in range(max_cycles):
                    gate = result["gate"]
                    report = gate.get("payload", {}).get("report") or {}
                    items = [*report.get("features", []), *report.get("nonfunc", [])]
                    if any(item.get("manual") for item in items):
                        break
                    if gate.get("payload", {}).get("pass"):
                        break
                    if not any(task.get("state") == "done" for task in run.tasks.values()):
                        break
                    codes = await bench._run_acceptance_fix_cycle(run, report)
                    if not codes:
                        break
                    for pending in run.gates:
                        if pending.get("kind") == "验收确认" and pending.get("status") == "pending":
                            pending["status"] = "rejected"
                            pending["payload"] = {
                                **(pending.get("payload") or {}),
                                "retired_reason": "自动修复后将重新验收，本次结果未批准",
                            }
                    result = await bench.accept(run, spawn_cr=False)
                gate = result["gate"]
                report = gate.get("payload", {}).get("report") or {}
                items = [*report.get("features", []), *report.get("nonfunc", [])]
                if any(item.get("manual") for item in items):
                    raise AutomationError("包含人工验收项，已完成自动检查，等待人工核实")
                if gate.get("payload", {}).get("pass"):
                    self.check(run)
                    await bench.resolve_gate(
                        run, gate["id"], "approve", {"reason": "已授权自动验收，真实验收通过"}, actor="automation",
                    )
                    await self._complete_delivery(run, owned)
                    return
                if not any(task.get("state") == "done" for task in run.tasks.values()):
                    raise AutomationError("集成验收未通过，未自动批准或启动应用")
                warnings = ["部分功能尚未通过验收，已保留确认关卡，并尝试打开已完成部分的预览"]
                await self._complete_delivery(
                    run, owned, delivery_warnings=warnings, preview_ready=True,
                )
                return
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
            self.update(run, "blocked", error=safe_text(error, project_secrets(root))[:1200])
            logger.exception("automation drive failed")
        finally:
            if owned[0]:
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

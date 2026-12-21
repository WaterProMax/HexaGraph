from __future__ import annotations

import asyncio
import json
import time
import uuid
from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, StrictInt, ValidationError

from app.api.routes_local_run import LocalRunStart, _local_write, local_run_prepare
from app.docs.checks import plan_schedule as compute_plan_schedule
from app.errors import (
    AgentOutputError,
    DeepSeekRetired,
    GrantRejected,
    IllegalTransition,
    ImportInProgress,
    RevisionConflict,
    ValidationFailed,
)
from app.events.bus import BUS
from app.execution.run_lock import RunLockBusy
from app.execution.run_profile import run_approved_baseline_hashes, run_execution_profile
from app.execution.trace_log import build_execution_trace, last_step_summary, step_count
from app.schemas.design_input import DesignRunCreate
from app.schemas.docs import TaskGraph
from app.schemas.execution_grant import ExecutionGrant, ExecutionGrantCreate
from app.services.runtime import (
    AssigneeNotMember,
    AssignmentBotNotFound,
    AssignmentForbidden,
    AssignmentRunReadOnly,
    Workbench,
)
from app.settings import load_limits
from app.workflow.evidence import evidence_for_run
from app.workspace.local_run import LocalRunError
from app.workspace.storage import browse_storage

router = APIRouter()

SSE_HEARTBEAT_SECONDS = 15.0


class CreateProject(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    profile: str = "python-pytest"
    abbreviation: str = Field(default="", pattern=r"^$|^[A-Za-z][A-Za-z0-9]{1,15}$")
    storage_directory: str = Field(default="", max_length=4096)


class CreateRun(BaseModel):
    idea: str


class GateResolve(BaseModel):
    decision: str
    payload: dict[str, Any] = {}
    expected_revision: int | None = None


class ControlBody(BaseModel):
    expected_revision: int
    reason: str = ""
    payload: dict[str, Any] = {}


class ConfirmBody(BaseModel):
    confirm: bool = False


class ScheduleRequest(BaseModel):
    task_codes: list[str] | None = None


_TOKEN_CREDIT = Annotated[StrictInt, Field(ge=0, le=1_000_000_000_000)]


class AutomationStart(BaseModel):
    gate_id: str
    plan_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_revision: int
    confirm_local_execution: bool = False
    resume_failed_tasks: bool = False
    additional_task_tokens: dict[str, _TOKEN_CREDIT] = Field(
        default_factory=dict,
        description="兼容恢复入口的任务额度追加；正式审批请使用 /budget/approvals",
    )
    reconcile_obsolete_attempts: bool = False


class BudgetApproval(BaseModel):
    request_id: str = Field(min_length=8, max_length=100)
    plan_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_revision: StrictInt
    expected_run_limit: Annotated[StrictInt, Field(ge=0)]
    additional_run_tokens: _TOKEN_CREDIT = 0
    additional_task_tokens: dict[str, _TOKEN_CREDIT] = Field(default_factory=dict)
    reason: str = Field(default="", max_length=2000)
    confirm_budget_increase: bool = False


class AssignmentBody(BaseModel):
    """A1 dispatch overlay write.  ``assignee_bot_id=None`` clears the overlay.

    ``expected_revision`` is the task-level revision (the same CAS source as
    the task control routes); the client reads it from the task/monitor row.
    """

    assignee_bot_id: str | None
    expected_revision: int


class EnableExecutionProfileBody(BaseModel):
    execution_profile: Literal["granted_v1"]
    approved_baseline_hashes: dict[str, str]
    approved_plan_hash: str = ""
    allowed_tool_refs: list[str] = []


def wb(request: Request) -> Workbench:
    return request.app.state.workbench


async def _assignee_names(bench: Workbench, project_id: str) -> dict[str, str]:
    """Read-time assignee display names.

    Tolerates minimal/test workbenches without a bot directory: the overlay
    then falls back to bot ids instead of failing the whole read endpoint.
    """

    lookup = getattr(bench, "member_display_names", None)
    if lookup is None:
        return {}
    return await lookup(project_id)


def _retired(exc: DeepSeekRetired) -> HTTPException:
    """Controlled 410: the retired entry never started a request or changed state."""
    return HTTPException(
        status_code=410,
        detail={
            "category": "deepseek_retired",
            "summary": exc.message,
            "message": exc.message,
        },
    )


@router.get("/health")
async def health(request: Request) -> dict[str, str]:
    bench = getattr(request.app.state, "workbench", None)
    mode = getattr(bench, "schedule_mode", None) if bench is not None else None
    return {"status": "ok", "schedule_mode": mode if mode in {"auto", "manual"} else "manual"}


@router.get("/health/limits")
async def health_limits() -> dict[str, Any]:
    limits = load_limits()
    orchestrator = limits["orchestrator"]
    acceptance = limits["acceptance"]
    return {
        "concurrency": orchestrator["concurrency"],
        "max_repair_rounds": orchestrator["max_repair_rounds"],
        "tokens_per_point": orchestrator["tokens_per_point"],
        "p1_pass_ratio": acceptance["p1_pass_ratio"],
    }


@router.post("/projects")
async def create_project(body: CreateProject, request: Request) -> dict[str, Any]:
    try:
        return wb(request).create_project(body.name, body.profile, body.abbreviation, body.storage_directory)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(400, "无法创建项目文件夹，请检查保存位置和写入权限") from exc


@router.get("/project-storage")
async def project_storage(request: Request, path: str = Query("", max_length=4096)) -> dict[str, Any]:
    root = wb(request).projects_root
    if root is None:
        raise HTTPException(409, "当前工作区未启用独立项目存储")
    try:
        return await asyncio.to_thread(browse_storage, root, path)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/projects")
async def list_projects(request: Request, include_archived: bool = False) -> list[dict[str, Any]]:
    projects = list(wb(request).projects.values())
    if include_archived:
        return projects
    return [project for project in projects if not project.get("archived")]


@router.get("/projects/{project_id}/repository")
async def project_repository(project_id: str, request: Request, limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(wb(request).project_repository, project_id, limit)
    except KeyError as exc:
        raise HTTPException(404, "project not found") from exc


class ProjectSync(BaseModel):
    revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    confirm_commit: bool = False


@router.post("/projects/{project_id}/repository/review")
async def review_project_repository(project_id: str, request: Request):
    from app.workspace.project_review import review_changes
    _local_write(request)
    try:
        project = wb(request)._local_project(project_id)
        return await asyncio.to_thread(review_changes, project)
    except KeyError as exc:
        raise HTTPException(404, "project not found") from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/projects/{project_id}/repository/sync")
async def sync_project_repository(project_id: str, request: Request, body: ProjectSync | None = None) -> dict[str, Any]:
    _local_write(request)
    if body and bool(body.revision) != body.confirm_commit:
        raise HTTPException(403, "请核对当前文件差异并明确确认提交")
    try:
        return await wb(request).sync_project_repository(project_id, body.revision if body else None)
    except KeyError as exc:
        raise HTTPException(404, "project not found") from exc
    except ValidationFailed as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/projects/{project_id}/environment/prepare")
async def prepare_project_environment(project_id: str, request: Request, body: LocalRunStart | None = None) -> dict[str, Any]:
    if project_id not in wb(request).projects:
        raise HTTPException(404, "project not found")
    if body is None:
        raise HTTPException(403, "需要明确确认模型分析并安装项目依赖，请使用项目本地运行面板")
    return await local_run_prepare(project_id, body, request)


@router.post("/projects/{project_id}/archive")
async def archive_project(project_id: str, request: Request) -> dict[str, Any]:
    try:
        return wb(request).set_project_archived(project_id, True)
    except KeyError as exc:
        raise HTTPException(404, "project not found") from exc


@router.post("/projects/{project_id}/restore")
async def restore_project(project_id: str, request: Request) -> dict[str, Any]:
    try:
        return wb(request).set_project_archived(project_id, False)
    except KeyError as exc:
        raise HTTPException(404, "project not found") from exc


@router.post("/projects/{project_id}/runs")
async def create_run(project_id: str, body: CreateRun, request: Request) -> dict[str, Any]:
    bench = wb(request)
    if project_id not in bench.projects:
        raise HTTPException(404, "project not found")
    run = bench.create_run(project_id, body.idea)
    try:
        started = await bench.start_idea(run)
    except (AgentOutputError, RuntimeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"run": _run_view(run), "result": started, "workflow": bench.workflow_projection(run)}


@router.post("/projects/{project_id}/design-runs")
async def create_design_run(project_id: str, body: DesignRunCreate, request: Request) -> dict[str, Any]:
    """从设计规格原文创建运行：整理、检查并停在 DESIGN 确认关卡，不生成任务。"""
    bench = wb(request)
    if project_id not in bench.projects:
        raise HTTPException(404, "project not found")
    try:
        return await bench.create_design_run(project_id, body.text, body.source, body.title, body.provider)
    except DeepSeekRetired as exc:
        raise _retired(exc) from exc
    except ImportInProgress as exc:
        raise HTTPException(
            status_code=409,
            detail={"category": exc.category, "summary": exc.message, "run_id": exc.run_id},
        ) from exc
    except ValidationFailed as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/runs")
async def list_runs(request: Request) -> list[dict[str, Any]]:
    return [_run_view(r) for r in wb(request).runs.values()]


@router.get("/runs/{run_id}")
async def get_run(run_id: str, request: Request) -> dict[str, Any]:
    run = _run(request, run_id)
    return {**_run_view(run), "workflow": wb(request).workflow_projection(run)}


@router.post("/runs/{run_id}/automation/start")
async def start_automation(run_id: str, body: AutomationStart, request: Request) -> dict[str, Any]:
    from app.workflow.automation import AutomationError

    _local_write(request)
    if not body.confirm_local_execution:
        raise HTTPException(403, "需要明确授权模型调用、依赖安装、Bot 执行、自动验收及本机启动；仅适用于可信项目")
    bench = wb(request)
    run = _run(request, run_id)
    try:
        state = await bench.automation.start(
            run, gate_id=body.gate_id, plan_hash=body.plan_hash, expected_revision=body.expected_revision,
            resume_failed_tasks=body.resume_failed_tasks, additional_task_tokens=body.additional_task_tokens,
            reconcile_obsolete_attempts=body.reconcile_obsolete_attempts,
        )
        return {"run_id": run.id, "automation": state}
    except DeepSeekRetired as exc:
        raise _retired(exc) from exc
    except (AutomationError, LocalRunError, RevisionConflict, ValidationFailed) as exc:
        raise HTTPException(409, str(exc)) from exc


class ProductVerifyStart(BaseModel):
    suite_path: str = Field(default="", max_length=4096)
    spec_hash: str = Field(default="", max_length=128)
    output_root: str = Field(default="", max_length=4096)
    confirm_browser_verification: bool = False


@router.post("/runs/{run_id}/product-verification")
async def verify_product_route(run_id: str, body: ProductVerifyStart, request: Request) -> dict[str, Any]:
    _local_write(request)
    if not body.confirm_browser_verification:
        raise HTTPException(403, "需要明确确认在隔离副本上启动产品并执行真实浏览器业务验收")
    bench = wb(request)
    run = _run(request, run_id)
    try:
        return await bench.verify_run_product(
            run, suite_path=body.suite_path, spec_hash=body.spec_hash,
            output_root=body.output_root,
        )
    except ValidationFailed as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/runs/{run_id}/product-verification")
async def product_verification_route(run_id: str, request: Request) -> dict[str, Any]:
    return _run(request, run_id).artifacts.get("product_verification") or {
        "status": "unrun",
        "checks": {"build": "unrun", "start": "unrun", "probe": "unrun",
                   "business": "unrun", "persistence": "unrun", "evidence": "unrun", "cleanup": "unrun"},
    }


@router.post("/runs/{run_id}/automation/stop")
async def stop_automation(run_id: str, request: Request) -> dict[str, Any]:
    _local_write(request)
    bench = wb(request)
    run = _run(request, run_id)
    return {"run_id": run.id, "automation": await bench.automation.stop(run)}


@router.post("/runs/{run_id}/budget/approvals")
async def approve_run_budget(run_id: str, body: BudgetApproval, request: Request) -> dict[str, Any]:
    from app.workflow.budget_approval import approve_budget

    _local_write(request)
    if request.headers.get("X-Actor") != "owner" or request.headers.get("X-Bot-Id") or not body.confirm_budget_increase:
        raise HTTPException(403, "仅项目所有者可明确确认追加额度；Bot 不能自批")
    bench = wb(request)
    run = _run(request, run_id)
    try:
        async with bench.automation.lock:
            approval = approve_budget(bench, run, body)
        return {"approval": approval, "run": _run_view(run), "executed": False}
    except DeepSeekRetired as exc:
        raise _retired(exc) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/runs/{run_id}/monitor")
async def monitor(run_id: str, request: Request) -> dict[str, Any]:
    bench = wb(request)
    run = _run(request, run_id)
    names = await _assignee_names(bench, run.project_id)
    return bench.monitor_snapshot(run, assignee_names=names)


@router.post("/runs/{run_id}/reconcile")
async def reconcile_run(run_id: str, request: Request) -> dict[str, Any]:
    """Report interrupted tasks; never replays them automatically."""
    return wb(request).reconcile_run(_run(request, run_id))


class ReconciliationBody(BaseModel):
    decision: str
    expected_revision: int
    reason: str = ""
    verified_safe_scope: str = ""
    risk_accepted: bool = False
    attempt_id: str = ""


@router.post("/runs/{run_id}/reconcile/{task_code}")
async def resolve_reconciliation(run_id: str, task_code: str, body: ReconciliationBody, request: Request) -> Any:
    actor = (request.headers.get("X-Bot-Id") or "").strip()
    if not actor:
        raise HTTPException(400, "X-Bot-Id header is required")
    run = _run(request, run_id)
    try:
        return await wb(request).resolve_reconciliation(
            run,
            task_code,
            body.decision,
            body.expected_revision,
            actor=actor,
            reason=body.reason,
            verified_safe_scope=body.verified_safe_scope,
            risk_accepted=body.risk_accepted,
            attempt_id=body.attempt_id,
        )
    except RevisionConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValidationFailed as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/runs/{run_id}/stages")
async def stages(run_id: str, request: Request) -> dict[str, Any]:
    run = _run(request, run_id)
    return {"current": run.engine.current, "history": run.engine.history}


@router.get("/runs/{run_id}/artifacts")
async def artifacts(run_id: str, request: Request) -> dict[str, Any]:
    return _run(request, run_id).artifacts


@router.get("/runs/{run_id}/plan-schedule")
async def plan_schedule(run_id: str, request: Request) -> dict[str, Any]:
    """Read-only CPM of the current ``artifacts.plan`` (points, not hours).

    Missing or empty plans return an empty 200 so the task tab can render a
    quiet empty state. Cancelled historical tasks on the runtime list are
    ignored; only the current plan cards are scheduled.
    """

    empty: dict[str, Any] = {"span": 0, "unit": "points", "critical_path": [], "tasks": []}
    plan = _run(request, run_id).artifacts.get("plan")
    if not isinstance(plan, dict) or not plan.get("tasks"):
        return empty
    try:
        graph = TaskGraph.model_validate(plan)
    except ValidationError:
        return empty
    if not graph.tasks:
        return empty
    return compute_plan_schedule(graph)


@router.get("/runs/{run_id}/discussion")
async def discussion(run_id: str, request: Request) -> dict[str, Any]:
    run = _run(request, run_id)
    return {
        "questions": run.artifacts.get("questions", []),
        "merge": run.artifacts.get("merge_rows", []),
        "utterances": run.artifacts.get("utterances", []),
        "issues": run.artifacts.get("issues", []),
    }


@router.get("/runs/{run_id}/todos")
async def todos(run_id: str, request: Request) -> list[dict[str, Any]]:
    return wb(request).todos(_run(request, run_id))


@router.post("/gates/{gate_id}/resolve")
async def resolve_gate(gate_id: str, body: GateResolve, request: Request) -> dict[str, Any]:
    bench = wb(request)
    run = next((r for r in bench.runs.values() if any(g["id"] == gate_id for g in r.gates)), None)
    if not run:
        raise HTTPException(404, "gate not found")
    gate = next(g for g in run.gates if g["id"] == gate_id)
    candidate = bench._candidate_gate_binding(run, gate)
    if candidate and candidate.get("mode") == "task_revision" and request.headers.get("X-Bot-Id"):
        raise HTTPException(403, "Agent 只能提出局部修订，必须由人工批准候选")
    try:
        return await bench.resolve_gate(run, gate_id, body.decision, body.payload, expected_revision=body.expected_revision)
    except DeepSeekRetired as exc:
        raise _retired(exc) from exc
    except RevisionConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except (AgentOutputError, RuntimeError, ValidationFailed) as exc:
        raise HTTPException(400, str(exc)) from exc


def _public_attempt(attempt: dict[str, Any]) -> dict[str, Any]:
    """Attempt view without the step bodies, plus a list-safe step summary."""

    view = {key: value for key, value in attempt.items() if key != "execution_steps"}
    view["execution_step_count"] = step_count(attempt)
    view["last_execution_step"] = last_step_summary(attempt)
    return view


def _public_task(task: dict[str, Any], assignee_names: dict[str, str] | None = None) -> dict[str, Any]:
    """Task API view without task-scoped memory data or full trace text.

    Task/role memory is served by the membership-checked role-memory routes;
    raw task endpoints must not bypass that read ACL.  Step-level execution
    output lives behind the dedicated execution-trace route so a task list
    response cannot carry large model/tool payloads.

    The A1 assignment overlay is public (reaching the run is the permission):
    it is normalized to ``None`` when unassigned and the display name is
    filled at read time from the current member/bot directory.
    """

    public = dict(task)
    public.pop("role_memory", None)
    attempt = public.get("attempt")
    if isinstance(attempt, dict):
        public["attempt"] = _public_attempt(attempt)
    history = public.get("attempt_history")
    if isinstance(history, list):
        public["attempt_history"] = [
            _public_attempt(item) if isinstance(item, dict) else item for item in history
        ]
    assignment = public.get("assignment")
    if isinstance(assignment, dict) and assignment.get("assignee_bot_id"):
        bot_id = str(assignment["assignee_bot_id"])
        public["assignment"] = {
            "assignee_bot_id": bot_id,
            "assignee_display_name": str(
                (assignee_names or {}).get(bot_id) or assignment.get("assignee_display_name") or bot_id
            ),
            "assigned_by_bot_id": str(assignment.get("assigned_by_bot_id") or ""),
            "assigned_at": str(assignment.get("assigned_at") or ""),
            "revision": int(assignment.get("revision") or 0),
            "source": str(assignment.get("source") or "manual"),
        }
    else:
        public["assignment"] = None
    return public


@router.get("/runs/{run_id}/tasks")
async def tasks(run_id: str, request: Request) -> list[dict[str, Any]]:
    bench = wb(request)
    run = _run(request, run_id)
    names = await _assignee_names(bench, run.project_id)
    return [_public_task(task, assignee_names=names) for task in run.tasks.values()]


@router.put("/runs/{run_id}/tasks/{task_code}/assignment")
async def put_task_assignment(run_id: str, task_code: str, request: Request) -> Any:
    """A1: Leader-only dispatch overlay write (single task, CAS guarded).

    The overlay only annotates who is responsible in class; execution and
    role memory stay role-scoped and the scheduler is unchanged.  Terminated
    or done runs are read-only here.
    """

    bench = wb(request)
    actor = (request.headers.get("X-Bot-Id") or "").strip()
    if not actor:
        return _json_error(400, "validation_error", "X-Bot-Id header is required")
    try:
        payload = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return _json_error(400, "validation_error", "request body must be a JSON object")
    if not isinstance(payload, dict):
        return _json_error(400, "validation_error", "request body must be a JSON object")
    try:
        body = AssignmentBody.model_validate(payload)
    except ValidationError as exc:
        return _json_error(400, "validation_error", str(exc))
    run = bench.runs.get(run_id)
    if run is None:
        return _json_error(404, "run_not_found", f"run not found: {run_id}")
    if task_code not in run.tasks:
        return _json_error(404, "task_not_found", f"task not found: {task_code}")
    try:
        updated = await bench.assign_task(
            run, task_code, body.assignee_bot_id, body.expected_revision, actor=actor
        )
    except AssignmentBotNotFound as exc:
        return _json_error(404, "bot_not_found", str(exc))
    except AssignmentForbidden as exc:
        return _json_error(403, "forbidden", str(exc))
    except AssignmentRunReadOnly as exc:
        return _json_error(409, "run_read_only", str(exc))
    except AssigneeNotMember as exc:
        return _json_error(400, "assignee_not_member", str(exc))
    except RevisionConflict as exc:
        return _json_error(409, "revision_conflict", str(exc))
    except RunLockBusy:
        return _json_error(409, "run_busy", "run_busy")
    except ValidationFailed as exc:
        return _json_error(400, "validation_error", str(exc))
    names = await _assignee_names(bench, run.project_id)
    return _public_task(updated, assignee_names=names)


@router.get("/runs/{run_id}/tasks/{task_code}/execution-trace")
async def execution_trace(run_id: str, task_code: str, request: Request) -> dict[str, Any]:
    """Step-level observation for one task's attempts.

    Read-only and membership-free like ``GET /runs/{run_id}/tasks``: reaching the
    run is the permission.  A task that exists but has not run returns
    ``attempts: []`` rather than 404.
    """

    task = _run(request, run_id).tasks.get(task_code)
    if task is None:
        raise HTTPException(404, "task not found")
    return build_execution_trace(run_id, task_code, task)


@router.get("/tasks/{task_id}")
async def task_detail(task_id: str, request: Request) -> dict[str, Any]:
    bench = wb(request)
    for run in bench.runs.values():
        for task in run.tasks.values():
            if task["id"] == task_id or task["code"] == task_id:
                names = await _assignee_names(bench, run.project_id)
                return _public_task(task, assignee_names=names)
    raise HTTPException(404, "task not found")


@router.post("/tasks/{task_id}/{action}")
async def task_control(task_id: str, action: str, body: ControlBody, request: Request) -> dict[str, Any]:
    bench = wb(request)
    for run in bench.runs.values():
        for code, task in run.tasks.items():
            if task["id"] == task_id or code == task_id:
                try:
                    updated = await bench.control_task(
                        run, code, action, body.expected_revision, body.reason, payload=body.payload
                    )
                    if isinstance(updated, dict):
                        names = await _assignee_names(bench, run.project_id)
                        return _public_task(updated, assignee_names=names)
                    return updated
                except DeepSeekRetired as exc:
                    raise _retired(exc) from exc
                except RevisionConflict as exc:
                    raise HTTPException(409, str(exc)) from exc
                except GrantRejected as exc:
                    return _json_error(exc.status_code, exc.category, exc.message)
                except (IllegalTransition, ValidationFailed) as exc:
                    raise HTTPException(400, str(exc)) from exc
    raise HTTPException(404, "task not found")


@router.post("/runs/{run_id}/pause")
async def pause_run(run_id: str, request: Request) -> dict[str, Any]:
    return _run_view(wb(request).set_run_control(_run(request, run_id), "pause"))


@router.post("/runs/{run_id}/resume")
async def resume_run(run_id: str, request: Request) -> dict[str, Any]:
    try:
        return _run_view(wb(request).set_run_control(_run(request, run_id), "resume"))
    except DeepSeekRetired as exc:
        raise _retired(exc) from exc
    except ValidationFailed as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/runs/{run_id}/terminate")
async def terminate_run(run_id: str, body: ConfirmBody, request: Request) -> dict[str, Any]:
    if not body.confirm:
        raise HTTPException(400, "终止运行需二次确认")
    try:
        bench = wb(request)
        run = bench.set_run_control(_run(request, run_id), "terminate", confirm=True)
        if run.artifacts.get("automation"):
            await bench.automation.stop(run)
        return _run_view(run)
    except ValidationFailed as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/runs/{run_id}/budget")
async def budget(run_id: str, request: Request) -> dict[str, Any]:
    return wb(request).budget(_run(request, run_id))


@router.patch("/runs/{run_id}/limits")
async def patch_limits(run_id: str, body: dict[str, Any], request: Request) -> dict[str, Any]:
    try:
        return wb(request).patch_limits(_run(request, run_id), body)
    except ValidationFailed as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/runs/{run_id}/trace")
async def trace(run_id: str, request: Request) -> list[dict[str, str]]:
    return _run(request, run_id).trace.matrix()


@router.get("/runs/{run_id}/trace/impact")
async def trace_impact(run_id: str, codes: str, request: Request) -> dict[str, Any]:
    return _run(request, run_id).trace.impact(codes.split(","))


@router.post("/runs/{run_id}/crs")
async def submit_cr(run_id: str, body: dict[str, Any], request: Request) -> dict[str, Any]:
    flags = {k: v for k, v in body.items() if k not in {"description", "codes"}}
    try:
        return await wb(request).submit_cr(
            _run(request, run_id),
            body.get("description", ""),
            body.get("codes") or [],
            **flags,
        )
    except DeepSeekRetired as exc:
        raise _retired(exc) from exc


@router.get("/runs/{run_id}/crs")
async def list_crs(run_id: str, request: Request) -> list[dict[str, Any]]:
    return _run(request, run_id).crs


@router.post("/crs/{code}/decision")
async def cr_decision(code: str, body: dict[str, Any], request: Request) -> dict[str, Any]:
    bench = wb(request)
    run = next((r for r in bench.runs.values() if any(c["code"] == code for c in r.crs)), None)
    if run is None:
        raise HTTPException(404, "change request not found")
    body["code"] = code
    try:
        return await bench.decide_cr(run, body)
    except DeepSeekRetired as exc:
        raise _retired(exc) from exc
    except RevisionConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except (IllegalTransition, ValidationFailed) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/runs/{run_id}/feedback/import")
async def import_feedback(run_id: str, body: dict[str, Any], request: Request) -> list[dict[str, Any]]:
    from app.settings import get_settings

    key = get_settings().feedback_hash_key
    if not key:
        raise HTTPException(400, "FEEDBACK_HASH_KEY required")
    try:
        return await wb(request).import_feedback(_run(request, run_id), body.get("rows") or [], key)
    except DeepSeekRetired as exc:
        raise _retired(exc) from exc


@router.get("/runs/{run_id}/feedback")
async def list_feedback(run_id: str, request: Request) -> dict[str, Any]:
    run = _run(request, run_id)
    return {"raw": run.raw_feedback, "items": run.feedback}


@router.get("/runs/{run_id}/events/history")
async def event_history(run_id: str, after: int = 0, request: Request = None) -> list[dict[str, Any]]:
    run = _run(request, run_id)
    return [e for e in run.events if e["seq"] > after]


@router.get("/runs/{run_id}/events")
async def event_sse(run_id: str, request: Request, last_event_id: str | None = Header(default=None, alias="Last-Event-ID")):
    run = _run(request, run_id)
    after = _parse_last_event_id(last_event_id)

    async def gen():
        # 先订阅再扫描，避免回放与订阅之间的事件丢失；以 seq 游标去重并保序。
        queue = BUS.subscribe(run_id)
        last = after

        def pending() -> list[str]:
            nonlocal last
            frames = []
            for event in list(run.events):
                if event["seq"] > last:
                    last = event["seq"]
                    frames.append(f"id: {event['seq']}\nevent: message\ndata: {json.dumps(event, ensure_ascii=False)}\n\n")
            return frames

        try:
            for frame in pending():
                yield frame
            yield ": ping\n\n"
            deadline = time.monotonic() + SSE_HEARTBEAT_SECONDS
            while True:
                try:
                    await asyncio.wait_for(queue.get(), max(deadline - time.monotonic(), 0))
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    deadline = time.monotonic() + SSE_HEARTBEAT_SECONDS
                    continue
                while not queue.empty():
                    queue.get_nowait()
                for frame in pending():
                    yield frame
        finally:
            BUS.unsubscribe(run_id, queue)

    return StreamingResponse(gen(), media_type="text/event-stream")


def _parse_last_event_id(value: str | None) -> int:
    try:
        return max(int((value or "0").strip() or 0), 0)
    except ValueError:
        return 0


@router.get("/config/models")
async def get_models(request: Request) -> dict[str, Any]:
    return wb(request).models.model_dump()


@router.put("/config/models")
async def put_models(body: dict[str, Any], request: Request) -> dict[str, Any]:
    from app.settings import ModelsFile

    new_models = ModelsFile.model_validate(body)
    # 更新 Workbench
    wb(request).models = new_models
    # 【修改点】关键：同步更新 Gateway，确保 PUT 后的配置立即生效
    wb(request).gateway.models = new_models
    return {"ok": True}


@router.post("/config/models/test")
async def test_models() -> dict[str, Any]:
    # 【修改点】不再返回假成功，真实检查密钥
    import os

    from app.settings import get_settings
    
    if not os.getenv("DASHSCOPE_API_KEY") and not get_settings().dashscope_api_key:
        raise HTTPException(status_code=400, detail="DASHSCOPE_API_KEY is not set. Cannot run live probe.")
    return {"ok": True, "note": "API key found. Use 'make check-models' to execute the live probe."}


def _json_error(status_code: int, category: str, detail: str) -> JSONResponse:
    """contracts C.5 error body: {"error_category": ..., "detail": ...}."""
    return JSONResponse(status_code=status_code, content={"error_category": category, "detail": detail})


@router.post("/runs/{run_id}/execution-grants", status_code=201)
async def create_execution_grant(run_id: str, request: Request) -> JSONResponse:
    try:
        payload = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return _json_error(400, "validation_error", "request body must be a JSON object")
    if not isinstance(payload, dict):
        return _json_error(400, "validation_error", "request body must be a JSON object")
    try:
        body = ExecutionGrantCreate.model_validate(payload)
    except ValidationError as exc:
        return _json_error(400, "validation_error", str(exc))
    bench = wb(request)
    run = bench.runs.get(run_id)
    if run is None:
        return _json_error(404, "run_not_found", f"run not found: {run_id}")
    # execution_profile is server-owned. A legacy run cannot opt into grants via
    # this endpoint, and there is no route that downgrades granted_v1 to legacy.
    if run_execution_profile(run) != "granted_v1":
        return _json_error(403, "profile_not_granted_v1", "run is not granted_v1")
    if body.approved_baseline_hashes != run_approved_baseline_hashes(run):
        return _json_error(409, "baseline_stale", "approved_baseline_hashes do not match the run baseline")
    grant = ExecutionGrant(
        grant_id=str(uuid.uuid4()),
        run_id=run_id,
        status="active",
        created_at=datetime.now(timezone.utc).isoformat(),
        **body.model_dump(),
    )
    await bench.add_grant(grant)
    return JSONResponse(status_code=201, content=grant.model_dump())


@router.get("/runs/{run_id}/execution-grants")
async def list_execution_grants(run_id: str, request: Request) -> Any:
    bench = wb(request)
    if run_id not in bench.runs:
        return _json_error(404, "run_not_found", f"run not found: {run_id}")
    grants = await bench.grants_for_run(run_id)
    return {"items": [grant.model_dump() for grant in grants]}


@router.post("/runs/{run_id}/execution-profile")
async def enable_execution_profile(run_id: str, request: Request) -> JSONResponse:
    """Server-owned enable path: granted_v1 only, never a legacy downgrade."""
    try:
        payload = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return _json_error(400, "validation_error", "request body must be a JSON object")
    if not isinstance(payload, dict):
        return _json_error(400, "validation_error", "request body must be a JSON object")
    try:
        body = EnableExecutionProfileBody.model_validate(payload)
    except ValidationError as exc:
        return _json_error(400, "validation_error", str(exc))
    bench = wb(request)
    run = bench.runs.get(run_id)
    if run is None:
        return _json_error(404, "run_not_found", f"run not found: {run_id}")
    try:
        result = await bench.enable_granted_execution(
            run_id,
            body.approved_baseline_hashes,
            approved_plan_hash=body.approved_plan_hash,
            allowed_tool_refs=body.allowed_tool_refs,
        )
    except GrantRejected as exc:
        return _json_error(exc.status_code, exc.category, exc.message)
    except ValidationFailed as exc:
        return _json_error(400, "validation_error", str(exc))
    return JSONResponse(status_code=200, content=result)


@router.get("/runs/{run_id}/execution-profile")
async def get_execution_profile(run_id: str, request: Request) -> Any:
    bench = wb(request)
    run = bench.runs.get(run_id)
    if run is None:
        return _json_error(404, "run_not_found", f"run not found: {run_id}")
    return {
        "run_id": run_id,
        "execution_profile": run_execution_profile(run),
        "approved_baseline_hashes": run_approved_baseline_hashes(run),
        "execution_safety_ready": bool(getattr(bench, "execution_safety_ready", False)),
        "evidence": evidence_for_run(bench, run),
    }


@router.post("/runs/{run_id}/schedule")
async def schedule(run_id: str, request: Request, body: ScheduleRequest | None = None) -> Any:
    run = _run(request, run_id)
    requested = None if body is None or body.task_codes is None else set(body.task_codes)
    try:
        started = await wb(request).schedule_once(run, task_codes=requested)
    except DeepSeekRetired as exc:
        raise _retired(exc) from exc
    except GrantRejected as exc:
        return _json_error(exc.status_code, exc.category, exc.message)
    return {"started": started}


@router.post("/runs/{run_id}/accept")
async def accept_run(run_id: str, request: Request) -> dict[str, Any]:
    run = _run(request, run_id)
    if "spec" not in run.artifacts:
        raise HTTPException(409, "SPEC not ready; run has no spec artifact yet")
    bench = wb(request)
    try:
        result = await bench.accept(run)
    except DeepSeekRetired as exc:
        raise _retired(exc) from exc
    except GrantRejected as exc:
        return _json_error(exc.status_code, exc.category, exc.message)
    except (IllegalTransition, ValidationFailed) as exc:
        raise HTTPException(400, str(exc)) from exc
    from app.workflow.evidence import evidence_for_run

    return {
        **result,
        "evidence": evidence_for_run(bench, run),
        "workflow": bench.workflow_projection(run),
    }


def _run(request: Request, run_id: str):
    run = wb(request).runs.get(run_id)
    if not run:
        raise HTTPException(404, "run not found")
    return run


def _task_budget_view(run, code: str, task: dict[str, Any]) -> dict[str, Any]:
    from app.execution.baseline import hash_artifact

    base = int(task["card"].get("points") or 1) * int((run.limits.get("orchestrator") or {}).get("tokens_per_point") or 1_500_000)
    plan_hash = hash_artifact(run.artifacts.get("plan") or {})
    extra = sum(int(item.get("additional_tokens") or 0) for item in run.artifacts.get("task_budget_extensions", [])
                if item.get("task_code") == code and item.get("plan_hash") == plan_hash)
    return {"task_code": code, "title": task["card"].get("title", ""), "state": task.get("state"),
            "used": int(task.get("tokens_used") or 0), "base_limit": base,
            "approved_extra": extra, "effective_limit": base + extra}


def _run_view(run) -> dict[str, Any]:
    from app.execution.baseline import hash_artifact
    from app.workflow.automation import interrupted_task_codes

    provenance = run.artifacts.get("provenance") or {}
    retired = provenance.get("mode") == "deepseek"
    return {
        "id": run.id,
        "project_id": run.project_id,
        "status": run.status,
        "stage": run.engine.current,
        "revision": run.revision,
        "paused": run.paused,
        "idea": run.idea,
        "gates": run.gates,
        "event_count": len(run.events),
        "origin": "design_spec" if run.artifacts.get("design_input") else "idea",
        "provenance": provenance,
        "plan_hash": hash_artifact(run.artifacts["plan"]) if run.artifacts.get("plan") else "",
        "automation": run.artifacts.get("automation"),
        "recoverable_tasks": [code for code, task in run.tasks.items() if task.get("state") in {"failed", "needs_human"}],
        "reconciliation_tasks": interrupted_task_codes(run),
        "recovery_pending": (run.artifacts.get("recovery_session") or {}).get("status") == "executing",
        "execution_budget": {"used": run.tokens_used, "limit": int((run.limits.get("orchestrator") or {}).get("run_token_budget") or 0)},
        "task_budget_usage": [
            _task_budget_view(run, code, task)
            for code, task in run.tasks.items()
        ],
        "budget_approvals": [{k: v for k, v in item.items() if k != "request"} for item in run.artifacts.get("budget_approvals", [])],
        # Read-only compatibility for snapshots captured by the retired DeepSeek
        # entry. ``provenance.mode`` is returned unchanged; this flag only marks it.
        "read_only": retired,
        "retired_mode": "deepseek" if retired else "",
        "retired_message": (
            "DeepSeek 专用入口已下线，该历史运行仅支持只读查看，不支持继续调用。" if retired else ""
        ),
    }

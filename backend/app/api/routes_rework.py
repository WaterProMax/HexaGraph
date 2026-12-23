"""HTTP contract for the rework closed loop (RW-10)."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy import select

from app.schemas.rework import (
    DecisionSubmit,
    DiagnosisSubmit,
    ExecuteSubmit,
    ExecutionReconcileSubmit,
    ProblemCreate,
    ReverifyAuthorizationSubmit,
    ReverifySubmit,
    RoutePreviewRequest,
    SingleTaskAuthorizationSubmit,
    SingleTaskExecutionSubmit,
    SingleTaskRevokeSubmit,
    VerificationSubmit,
)
from app.storage.models import ProjectMembershipRow
from app.workflow.rework.diagnosis import role_for_kind
from app.workflow.rework.service import (
    ReworkConflict,
    ReworkForbidden,
    ReworkInvalid,
    ReworkNotFound,
    ReworkService,
)

router = APIRouter()


class ProblemBody(ProblemCreate):
    pass


class DiagnosisBody(DiagnosisSubmit):
    # Explicit opt-in to run the registered diagnosis role.  An empty JSON body
    # also means "diagnose with the model"; a structured body is still accepted
    # for scripted/replay tests and external callers.
    use_model: bool = False


class DecisionBody(DecisionSubmit):
    pass


class ExecuteBody(ExecuteSubmit):
    pass


class ReconcileBody(ExecutionReconcileSubmit):
    pass


class ReverifyBody(ReverifySubmit):
    pass


class ReverifyAuthorizationBody(ReverifyAuthorizationSubmit):
    pass


class VerificationBody(VerificationSubmit):
    pass


class SingleTaskAuthorizationBody(SingleTaskAuthorizationSubmit):
    pass


class SingleTaskExecutionBody(SingleTaskExecutionSubmit):
    pass


class SingleTaskRevokeBody(SingleTaskRevokeSubmit):
    pass


def _error(status_code: int, category: str, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error_category": category, "detail": detail})


def _actor(request: Request) -> tuple[str, str] | None:
    """Local identity declaration, not strong authentication.

    ``X-Actor`` is a human/owner action; ``X-Bot-Id`` is a Bot report or review.
    Servers never trust a request body claiming ``system`` or ``policy``.
    """
    human = (request.headers.get("X-Actor") or "").strip()
    bot = (request.headers.get("X-Bot-Id") or "").strip()
    if human:
        return human, "human"
    if bot:
        return bot, "bot"
    return None


async def _body(request: Request) -> dict[str, Any] | None:
    try:
        payload = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _service(request: Request) -> ReworkService:
    return ReworkService(request.app.state.workbench)


async def _bot_is_member(bench: Any, project_id: str, bot_id: str) -> bool:
    """Local Bot membership check.

    Legacy fixture databases have no membership rows at all; in that local mode
    the declared Bot id is accepted (there is no directory to check against).
    Once a project has memberships, a Bot outside it is rejected.
    """
    async with bench.db_session() as session:
        rows = (
            await session.execute(
                select(ProjectMembershipRow).where(ProjectMembershipRow.project_id == project_id)
            )
        ).scalars().all()
    if not rows:
        return True
    return any(row.bot_id == bot_id for row in rows)


async def _bot_role(bench: Any, project_id: str, bot_id: str) -> str:
    async with bench.db_session() as session:
        row = (
            await session.execute(
                select(ProjectMembershipRow).where(
                    ProjectMembershipRow.project_id == project_id,
                    ProjectMembershipRow.bot_id == bot_id,
                )
            )
        ).scalars().first()
    return str(getattr(row, "role_in_project", "") or "")


async def _check_bot_member(bench: Any, run: Any, actor: str, actor_kind: str) -> JSONResponse | None:
    if actor_kind != "bot":
        return None
    if await _bot_is_member(bench, str(getattr(run, "project_id", "")), actor):
        return None
    return _error(403, "forbidden", f"bot is not a member of project {getattr(run, 'project_id', '')}")


async def _check_diagnosis_role(
    bench: Any, run: Any, actor: str, actor_kind: str, candidate_kind: str
) -> JSONResponse | None:
    if actor_kind != "bot":
        return None
    role = await _bot_role(bench, str(getattr(run, "project_id", "")), actor)
    if not role:
        # Legacy fixture/project without membership rows: local mode is allowed;
        # once memberships exist an unknown Bot is already rejected above.
        return None
    if candidate_kind == "unknown":
        # Model-driven diagnosis does not know the candidate kind yet; still
        # require a diagnostic-capable project role, not an arbitrary Bot.
        if role in {"coder", "tester", "architect", "planner", "product_owner", "owner", "leader", "reviewer"}:
            return None
        return _error(403, "forbidden", f"bot role {role} cannot run model diagnosis")
    needed = role_for_kind(candidate_kind)
    if role in {needed, "owner", "leader", "reviewer"}:
        return None
    return _error(
        403,
        "forbidden",
        f"bot role {role} cannot diagnose {candidate_kind}; required role {needed}",
    )


def _map_error(exc: Exception) -> JSONResponse:
    from app.execution.run_lock import RunLockBusy

    if isinstance(exc, RunLockBusy):
        return _error(409, "run_busy", "运行正在更新，请稍后刷新重试")
    if isinstance(exc, ReworkNotFound):
        return _error(404, "not_found", str(exc))
    if isinstance(exc, ReworkForbidden):
        return _error(403, "forbidden", str(exc))
    if isinstance(exc, ReworkConflict):
        return _error(409, "revision_conflict", str(exc))
    if isinstance(exc, ReworkInvalid):
        return _error(422, "invalid_target", str(exc))
    return _error(400, "validation_error", str(exc))


@router.post("/runs/{run_id}/problems", status_code=201)
async def report_problem(run_id: str, request: Request) -> Any:
    bench = request.app.state.workbench
    if run_id not in bench.runs:
        return _error(404, "run_not_found", f"run not found: {run_id}")
    identity = _actor(request)
    if identity is None:
        return _error(400, "validation_error", "X-Actor or X-Bot-Id header is required")
    actor, actor_kind = identity
    run = bench.runs[run_id]
    denied = await _check_bot_member(bench, run, actor, actor_kind)
    if denied is not None:
        return denied
    payload = await _body(request)
    if payload is None:
        return _error(400, "validation_error", "request body must be a JSON object")
    try:
        body = ProblemBody.model_validate(payload)
    except ValidationError as exc:
        return _error(400, "validation_error", str(exc))
    try:
        result = await _service(request).report(run_id, body, actor=actor)
    except Exception as exc:  # noqa: BLE001 - mapped explicitly below
        return _map_error(exc)
    return JSONResponse(status_code=201, content=result)


@router.post("/problems/{problem_id}/diagnoses", status_code=201)
async def submit_diagnosis(problem_id: str, request: Request) -> Any:
    identity = _actor(request)
    if identity is None:
        return _error(400, "validation_error", "X-Actor or X-Bot-Id header is required")
    actor, actor_kind = identity
    _svc = _service(request)
    try:
        detail = await _svc.get(problem_id)
    except Exception as exc:  # noqa: BLE001
        return _map_error(exc)
    run = request.app.state.workbench.runs.get(str(detail["problem"]["run_id"]))
    denied = await _check_bot_member(request.app.state.workbench, run, actor, actor_kind)
    if denied is not None:
        return denied
    payload = await _body(request)
    if payload is None:
        return _error(400, "validation_error", "request body must be a JSON object")
    try:
        body = DiagnosisBody.model_validate(payload)
    except ValidationError as exc:
        return _error(400, "validation_error", str(exc))
    role_denied = await _check_diagnosis_role(
        request.app.state.workbench, run, actor, actor_kind, body.candidate_kind
    )
    if role_denied is not None:
        return role_denied
    try:
        if body.use_model or not payload:
            result = await _service(request).diagnose_with_model(problem_id, actor=actor)
        else:
            result = await _service(request).submit_diagnosis(
                problem_id, body.model_dump(exclude={"use_model"}), actor=actor
            )
    except ValidationError as exc:
        return _error(422, "invalid_structure", str(exc))
    except Exception as exc:  # noqa: BLE001
        return _map_error(exc)
    return JSONResponse(status_code=201, content=result)


@router.post("/problems/{problem_id}/route-preview")
async def preview_route(problem_id: str, request: Request) -> Any:
    payload = await _body(request)
    if payload is None:
        payload = {}
    try:
        body = RoutePreviewRequest.model_validate(payload)
    except ValidationError as exc:
        return _error(400, "validation_error", str(exc))
    identity = _actor(request)
    actor = identity[0] if identity else ""
    try:
        result = await _service(request).preview(problem_id, body, actor=actor)
    except Exception as exc:  # noqa: BLE001
        return _map_error(exc)
    return result


@router.post("/problems/{problem_id}/decisions", status_code=201, responses={202: {"description": "局部候选生成请求已登记，等待安全批次边界"}})
async def decide(problem_id: str, request: Request) -> Any:
    identity = _actor(request)
    if identity is None:
        return _error(400, "validation_error", "X-Actor or X-Bot-Id header is required")
    actor, actor_kind = identity
    # A local human/owner may decide.  A Bot may only report/diagnose, never
    # approve a baseline change or an execution.
    if actor_kind != "human":
        return _error(403, "forbidden", "only a human owner may decide a rework route")
    payload = await _body(request)
    if payload is None:
        return _error(400, "validation_error", "request body must be a JSON object")
    try:
        body = DecisionBody.model_validate(payload)
    except ValidationError as exc:
        return _error(400, "validation_error", str(exc))
    try:
        service = _service(request)
        detail = await service.get(problem_id)
        bench = request.app.state.workbench
        from app.execution.run_lock import RunLockBusy

        try:
            async with bench._run_locks.write_scope(detail["problem"]["run_id"], busy_timeout=.5):
                result = await service.decide(problem_id, body, actor=actor, actor_kind="human")
        except RunLockBusy:
            if body.decision != "approve":
                raise
            from app.workflow.rework.decision_queue import queue_for

            queued = await queue_for(bench).enqueue(problem_id, body, actor)
            return JSONResponse(status_code=202, content=queued)
    except Exception as exc:  # noqa: BLE001
        return _map_error(exc)
    return JSONResponse(status_code=201, content=result)


@router.post("/problems/{problem_id}/execute", status_code=202)
async def execute(problem_id: str, request: Request) -> Any:
    identity = _actor(request)
    if identity is None:
        return _error(400, "validation_error", "X-Actor or X-Bot-Id header is required")
    actor, actor_kind = identity
    if actor_kind != "human":
        return _error(403, "forbidden", "execution requires an owner decision and fresh authorization")
    payload = await _body(request)
    if payload is None:
        return _error(400, "validation_error", "request body must be a JSON object")
    header_key = (request.headers.get("Idempotency-Key") or "").strip()
    if header_key and not payload.get("idempotency_key"):
        payload["idempotency_key"] = header_key
    try:
        body = ExecuteBody.model_validate(payload)
    except ValidationError as exc:
        return _error(400, "validation_error", str(exc))
    try:
        result = await _service(request).execute(
            problem_id, body, actor=actor, actor_kind="human"
        )
    except Exception as exc:  # noqa: BLE001
        return _map_error(exc)
    return JSONResponse(status_code=202, content=result)


@router.post("/problems/{problem_id}/single-task-authorizations", status_code=201)
async def approve_single_task_authorization(problem_id: str, request: Request) -> Any:
    identity = _actor(request)
    if identity is None:
        return _error(400, "validation_error", "X-Actor header is required")
    actor, actor_kind = identity
    if actor_kind != "human":
        return _error(403, "forbidden", "only a human owner may approve single-task execution")
    payload = await _body(request)
    if payload is None:
        return _error(400, "validation_error", "request body must be a JSON object")
    try:
        body = SingleTaskAuthorizationBody.model_validate(payload)
    except ValidationError as exc:
        return _error(400, "validation_error", str(exc))
    try:
        service = _service(request)
        detail = await service.get(problem_id)
        bench = request.app.state.workbench
        try:
            async with bench._run_locks.write_scope(detail["problem"]["run_id"], busy_timeout=.5):
                result = await service.approve_single_task_authorization(
                    problem_id, body, actor=actor, actor_kind="human"
                )
        except Exception as exc:  # noqa: BLE001
            from app.execution.run_lock import RunLockBusy

            if isinstance(exc, RunLockBusy):
                raise ReworkConflict("run is busy; retry single-task authorization") from exc
            raise
    except Exception as exc:  # noqa: BLE001
        return _map_error(exc)
    return JSONResponse(status_code=201, content=result)


@router.post("/problems/{problem_id}/single-task-authorizations/{authorization_id}/revoke", status_code=200)
async def revoke_single_task_authorization(
    problem_id: str, authorization_id: str, request: Request
) -> Any:
    identity = _actor(request)
    if identity is None:
        return _error(400, "validation_error", "X-Actor header is required")
    actor, actor_kind = identity
    if actor_kind != "human":
        return _error(403, "forbidden", "only a human owner may revoke single-task execution")
    payload = await _body(request)
    payload = payload if payload is not None else {}
    try:
        body = SingleTaskRevokeBody.model_validate(payload)
    except ValidationError as exc:
        return _error(400, "validation_error", str(exc))
    try:
        return await _service(request).revoke_single_task_authorization(
            problem_id, authorization_id, body, actor=actor, actor_kind="human"
        )
    except Exception as exc:  # noqa: BLE001
        return _map_error(exc)


@router.post("/problems/{problem_id}/single-task-executions", status_code=202)
async def start_single_task_execution(problem_id: str, request: Request) -> Any:
    identity = _actor(request)
    if identity is None:
        return _error(400, "validation_error", "X-Actor header is required")
    actor, actor_kind = identity
    if actor_kind != "human":
        return _error(403, "forbidden", "only a human owner may start single-task execution")
    payload = await _body(request)
    if payload is None:
        return _error(400, "validation_error", "request body must be a JSON object")
    header_key = (request.headers.get("Idempotency-Key") or "").strip()
    if header_key and not payload.get("idempotency_key"):
        payload["idempotency_key"] = header_key
    try:
        body = SingleTaskExecutionBody.model_validate(payload)
    except ValidationError as exc:
        return _error(400, "validation_error", str(exc))
    try:
        result = await _service(request).start_single_task_execution(
            problem_id, body, actor=actor, actor_kind="human"
        )
    except Exception as exc:  # noqa: BLE001
        return _map_error(exc)
    return JSONResponse(status_code=202, content=result)


@router.post("/problems/{problem_id}/reconcile", status_code=200)
async def reconcile_execution(problem_id: str, request: Request) -> Any:
    identity = _actor(request)
    if identity is None:
        return _error(400, "validation_error", "X-Actor header is required")
    actor, actor_kind = identity
    if actor_kind != "human":
        return _error(403, "forbidden", "only a human owner may reconcile an unknown execution")
    payload = await _body(request)
    if payload is None:
        return _error(400, "validation_error", "request body must be a JSON object")
    try:
        body = ReconcileBody.model_validate(payload)
    except ValidationError as exc:
        return _error(400, "validation_error", str(exc))
    try:
        return await _service(request).reconcile_execution(problem_id, body, actor=actor)
    except Exception as exc:  # noqa: BLE001
        return _map_error(exc)


@router.post("/problems/{problem_id}/reverify", status_code=202)
async def reverify(problem_id: str, request: Request) -> Any:
    identity = _actor(request)
    if identity is None:
        return _error(400, "validation_error", "X-Actor header is required")
    actor, actor_kind = identity
    if actor_kind != "human":
        return _error(403, "forbidden", "reverify execution requires a human owner")
    payload = await _body(request)
    if payload is None:
        return _error(400, "validation_error", "request body must be a JSON object")
    try:
        body = ReverifyBody.model_validate(payload)
    except ValidationError as exc:
        return _error(400, "validation_error", str(exc))
    try:
        return await _service(request).reverify(problem_id, body, actor=actor)
    except Exception as exc:  # noqa: BLE001
        return _map_error(exc)


@router.post("/problems/{problem_id}/independent-verification", status_code=202)
async def independent_verification(problem_id: str, request: Request) -> Any:
    """Submit intent to run the approved independent check on the current candidate."""
    identity = _actor(request)
    if identity is None:
        return _error(400, "validation_error", "X-Actor header is required")
    actor, actor_kind = identity
    if actor_kind != "human":
        return _error(403, "forbidden", "only a human owner may request independent verification")
    payload = await _body(request)
    payload = payload if payload is not None else {}
    retry = bool(payload.get("retry"))
    bench = request.app.state.workbench
    service = _service(request)
    try:
        detail = await service.get(problem_id)
        run = bench.runs.get(str(detail["problem"]["run_id"]))
        if run is None:
            return _error(404, "run_not_found", str(detail["problem"]["run_id"]))
        if retry:
            await service.retry_verification(problem_id, actor=actor)
        results = await service.process_pending_verifications(
            run, actor=actor, problem_ids={problem_id}
        )
        current = await service.get(problem_id)
        scope = await service.reverify_scope(problem_id)
    except Exception as exc:  # noqa: BLE001
        return _map_error(exc)
    requires_authorization = any(
        item.get("problem_id") == problem_id and item.get("status") == "pending_authorization"
        for item in results
    )
    return {
        "results": results,
        "detail": current,
        "requires_authorization": requires_authorization,
        "authorization_scope": scope,
    }


@router.post("/problems/{problem_id}/reverify-authorization", status_code=202)
async def authorize_reverify(problem_id: str, request: Request) -> Any:
    """Owner confirms a narrow problem/plan/tasks/checks/budget reverify scope."""
    identity = _actor(request)
    if identity is None:
        return _error(400, "validation_error", "X-Actor header is required")
    actor, actor_kind = identity
    if actor_kind != "human":
        return _error(403, "forbidden", "only a human owner may confirm reverify authorization")
    payload = await _body(request)
    if payload is None:
        return _error(400, "validation_error", "request body must be a JSON object")
    try:
        body = ReverifyAuthorizationBody.model_validate(payload)
    except ValidationError as exc:
        return _error(400, "validation_error", str(exc))
    try:
        return await _service(request).authorize_and_verify_reverify(problem_id, body, actor=actor)
    except Exception as exc:  # noqa: BLE001
        return _map_error(exc)


@router.post("/problems/{problem_id}/verifications", status_code=201)
async def verify(problem_id: str, request: Request) -> Any:
    identity = _actor(request)
    if identity is None:
        return _error(400, "validation_error", "X-Actor or X-Bot-Id header is required")
    actor, actor_kind = identity
    _svc = _service(request)
    try:
        detail = await _svc.get(problem_id)
    except Exception as exc:  # noqa: BLE001
        return _map_error(exc)
    run = request.app.state.workbench.runs.get(str(detail["problem"]["run_id"]))
    denied = await _check_bot_member(request.app.state.workbench, run, actor, actor_kind)
    if denied is not None:
        return denied
    payload = await _body(request)
    if payload is None:
        return _error(400, "validation_error", "request body must be a JSON object")
    try:
        body = VerificationBody.model_validate(payload)
    except ValidationError as exc:
        return _error(400, "validation_error", str(exc))
    try:
        result = await _service(request).verify(
            problem_id, body, actor=actor, actor_kind=actor_kind
        )
    except Exception as exc:  # noqa: BLE001
        return _map_error(exc)
    return JSONResponse(status_code=201, content=result)


@router.get("/problems/{problem_id}")
async def get_problem(problem_id: str, request: Request) -> Any:
    try:
        return await _service(request).get(problem_id)
    except Exception as exc:  # noqa: BLE001
        return _map_error(exc)


@router.get("/runs/{run_id}/reworks")
async def list_reworks(run_id: str, request: Request, include_closed: bool = True) -> Any:
    bench = request.app.state.workbench
    if run_id not in bench.runs:
        return _error(404, "run_not_found", f"run not found: {run_id}")
    try:
        return await _service(request).list_for_run(run_id, include_closed=include_closed)
    except Exception as exc:  # noqa: BLE001
        return _map_error(exc)


@router.post("/runs/{run_id}/reworks/inspect")
async def inspect_recovery(run_id: str, request: Request) -> Any:
    identity = _actor(request)
    if identity is None or identity[1] != "human":
        return _error(403, "forbidden", "需要项目负责人整理失败与恢复建议")
    bench = request.app.state.workbench
    run = bench.runs.get(run_id)
    if run is None:
        return _error(404, "run_not_found", run_id)
    from app.workflow.rework.failures import inspect_failed_run

    try:
        async with bench._run_locks.write_scope(run_id, busy_timeout=.5):
            return await inspect_failed_run(bench, run)
    except Exception as exc:
        return _map_error(exc)


@router.post("/runs/{run_id}/task-revisions", status_code=201)
async def propose_task_revision(run_id: str, request: Request) -> Any:
    from app.workflow.rework.task_revision import TaskRevisionProposal, propose_revision

    identity = _actor(request)
    if identity is None:
        return _error(403, "forbidden", "需要负责人或项目 Agent 身份")
    bench = request.app.state.workbench
    run = bench.runs.get(run_id)
    if run is None:
        return _error(404, "run_not_found", run_id)
    denied = await _check_bot_member(bench, run, *identity)
    if denied is not None:
        return denied
    try:
        body = TaskRevisionProposal.model_validate(await _body(request))
        async with bench._run_locks.write_scope(run_id, busy_timeout=.5):
            return await propose_revision(bench, run, body, actor=identity[0])
    except ValidationError as exc:
        return _error(422, "invalid_structure", str(exc))
    except Exception as exc:
        return _map_error(exc)


__all__ = ["router"]

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError
from sqlalchemy import select

from app.discussion import driver as discussion_driver
from app.discussion.converge import build_round_state, should_converge
from app.discussion.cross_review import (
    DuplicateReview,
    ProposalNotFound,
    SelfReviewForbidden,
    submit_review,
)
from app.discussion.decision import (
    InvalidDecision,
    RunNotFound,
    resolve_decision,
    submit_decision,
)
from app.discussion.models import DiscussionBudget, ReviewBallot, default_budget_for
from app.discussion.proposals import (
    BudgetExhausted,
    DuplicateProposal,
    list_proposals,
    start_round,
    submit_proposal,
)
from app.discussion.requirement_scope import assert_scope_adopted, report_with_limit
from app.discussion.scope_service import adopt_scope, clarify_scope
from app.discussion.session_store import (
    DiscussionSessionStore,
    Forbidden,
    InvalidStatus,
    NotParticipant,
    SessionNotFound,
    retry_locked,
)
from app.leader.steward import (
    DiscussionSteward,
    InvalidParticipant,
    LeaderNotInProject,
    ProjectNotFound,
)
from app.memory.organizer import contains_secret
from app.storage.models import DiscussionReviewRow

router = APIRouter()


class CreateSessionBody(BaseModel):
    leader_bot_id: str
    participant_bot_ids: list[str]
    requirement_snapshot: str | dict
    budget: DiscussionBudget | None = None
    previous_session_id: str | None = None
    planning_version: int | None = None
    planning_product_reviewer_bot_id: str = ""
    planning_technical_reviewer_bot_id: str = ""


class GroupBody(BaseModel):
    participant_bot_ids: list[str] | None = None


class ClarifyScopeBody(BaseModel):
    expected_version: int
    text: str = ""


class AdoptScopeBody(BaseModel):
    version: int


class StartRoundBody(BaseModel):
    round: int | None = None
    expected_revision: int | None = None


class ProposalBody(BaseModel):
    author_bot_id: str
    body_md: str


class ConvergeBody(BaseModel):
    tokens_used: int = 0
    elapsed_seconds: int = 0
    dissent_items: list[str] = []


class SubmitDecisionBody(BaseModel):
    body_md: str
    dissent_items: list[str] = []


class ResolveBody(BaseModel):
    decision: str
    comment: str | None = None
    run_id: str | None = None
    reopen_mode: str | None = None


def _json_error(status_code: int, category: str, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error_category": category, "detail": detail})


def _actor(request: Request) -> tuple[str | None, JSONResponse | None]:
    actor = (request.headers.get("X-Bot-Id") or "").strip()
    if not actor:
        return None, _json_error(400, "validation_error", "X-Bot-Id header is required")
    return actor, None


async def _body(request: Request) -> dict[str, Any] | None:
    try:
        payload = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


async def _optional_body(request: Request) -> dict[str, Any] | None:
    raw = await request.body()
    if not raw:
        return {}
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


@router.post("/projects/{project_id}/discussion-sessions", status_code=201)
async def create_session(project_id: str, request: Request) -> Any:
    bench = request.app.state.workbench
    actor, error = _actor(request)
    if error is not None:
        return error
    payload = await _body(request)
    if payload is None:
        return _json_error(400, "validation_error", "request body must be a JSON object")
    try:
        body = CreateSessionBody.model_validate(payload)
    except ValidationError as exc:
        return _json_error(400, "validation_error", str(exc))
    if project_id not in bench.projects:
        return _json_error(404, "project_not_found", f"project not found: {project_id}")
    if body.leader_bot_id != actor:
        return _json_error(403, "forbidden", "leader_bot_id must match X-Bot-Id")
    if len(dict.fromkeys(body.participant_bot_ids)) < 2:
        return _json_error(400, "validation_error", "讨论至少需要 2 个 Bot 参与")
    if isinstance(body.requirement_snapshot, str):
        requirement_text = body.requirement_snapshot
    else:
        requirement_text = json.dumps(body.requirement_snapshot, ensure_ascii=False)
    if contains_secret(requirement_text):
        return _json_error(400, "secret_in_body", "requirement contains a secret-like value")
    budget = (
        default_budget_for(len(dict.fromkeys(body.participant_bot_ids)))
        if body.budget is None
        else body.budget
    )
    default_planning_version = int(
        ((bench.limits.get("plan") or {}).get("default_planning_version") or 2)
    )
    planning_version = (
        default_planning_version
        if body.planning_version is None
        else body.planning_version
    )
    if planning_version not in {1, 2}:
        return _json_error(400, "validation_error", "planning_version must be 1 or 2")
    if body.planning_product_reviewer_bot_id and body.planning_product_reviewer_bot_id == body.leader_bot_id:
        return _json_error(400, "validation_error", "评审角色不能由 Leader 兼任")
    if (
        body.planning_product_reviewer_bot_id
        and body.planning_product_reviewer_bot_id == body.planning_technical_reviewer_bot_id
    ):
        return _json_error(400, "validation_error", "产品评审与技术评审必须是两个独立角色")
    async with bench.db_session() as session:
        steward = DiscussionSteward(session, project_exists=lambda pid: pid in bench.projects)
        try:
            record = await steward.create_session(
                project_id,
                body.leader_bot_id,
                body.participant_bot_ids,
                body.requirement_snapshot,
                budget,
                requirement_text=requirement_text,
                previous_session_id=body.previous_session_id,
                bounded=True,
                planning_version=planning_version,
                planning_product_reviewer_bot_id=body.planning_product_reviewer_bot_id,
                planning_technical_reviewer_bot_id=body.planning_technical_reviewer_bot_id,
            )
            await session.commit()
        except ProjectNotFound:
            await session.rollback()
            return _json_error(404, "project_not_found", f"project not found: {project_id}")
        except LeaderNotInProject:
            await session.rollback()
            return _json_error(
                409, "leader_not_in_project", "leader_bot_id is not the project leader"
            )
        except InvalidStatus as exc:
            await session.rollback()
            return _json_error(409, str(exc), str(exc))
        except InvalidParticipant as exc:
            await session.rollback()
            return _json_error(400, "validation_error", str(exc))
    return JSONResponse(status_code=201, content=record.model_dump())


@router.post("/discussion-sessions/{session_id}/group")
async def group_session(session_id: str, request: Request) -> Any:
    bench = request.app.state.workbench
    actor, error = _actor(request)
    if error is not None:
        return error
    payload = await _optional_body(request)
    if payload is None:
        return _json_error(400, "validation_error", "request body must be a JSON object")
    try:
        body = GroupBody.model_validate(payload)
    except ValidationError as exc:
        return _json_error(400, "validation_error", str(exc))
    async with bench.db_session() as session:
        steward = DiscussionSteward(session, project_exists=lambda pid: pid in bench.projects)
        try:
            record = await steward.group(
                session_id,
                actor_bot_id=actor,
                participant_bot_ids=body.participant_bot_ids,
            )
            await session.commit()
        except SessionNotFound:
            await session.rollback()
            return _json_error(404, "session_not_found", f"session not found: {session_id}")
        except Forbidden as exc:
            await session.rollback()
            return _json_error(403, "forbidden", str(exc))
        except InvalidStatus as exc:
            await session.rollback()
            return _json_error(409, "invalid_status", str(exc))
        except InvalidParticipant as exc:
            await session.rollback()
            return _json_error(400, "validation_error", str(exc))
    return record.model_dump()

@router.post("/discussion-sessions/{session_id}/rounds/start")
async def start_session_round(session_id: str, request: Request) -> Any:
    bench = request.app.state.workbench
    actor, error = _actor(request)
    if error is not None:
        return error
    payload = await _optional_body(request)
    if payload is None:
        return _json_error(400, "validation_error", "request body must be a JSON object")
    try:
        body = StartRoundBody.model_validate(payload)
    except ValidationError as exc:
        return _json_error(400, "validation_error", str(exc))
    # A manually ended round is a hard stop: reopening it requires the explicit
    # control revision (CAS) through this route, never resume/step/run.
    async with bench.db_session() as session:
        try:
            current = await DiscussionSessionStore(session).get(session_id)
        except SessionNotFound:
            return _json_error(404, "session_not_found", f"session not found: {session_id}")
    if discussion_driver.is_manual_round_ended(current):
        try:
            record = await discussion_driver.start_round_after_manual_end(
                bench,
                session_id,
                actor_bot_id=actor,
                expected_revision=body.expected_revision,
                round_no=body.round,
            )
        except SessionNotFound:
            return _json_error(404, "session_not_found", f"session not found: {session_id}")
        except Forbidden as exc:
            return _json_error(403, "forbidden", str(exc))
        except InvalidStatus as exc:
            return _json_error(409, "invalid_status", str(exc))
        except BudgetExhausted as exc:
            return _json_error(409, "budget_exhausted", str(exc))
        return record.model_dump()
    async with bench.db_session() as session:
        try:
            record = await start_round(
                session_id,
                body.round,
                actor_bot_id=actor,
                session=session,
                expected_revision=body.expected_revision,
            )
            await session.commit()
        except SessionNotFound:
            await session.rollback()
            return _json_error(404, "session_not_found", f"session not found: {session_id}")
        except Forbidden as exc:
            await session.rollback()
            return _json_error(403, "forbidden", str(exc))
        except InvalidStatus as exc:
            await session.rollback()
            return _json_error(409, "invalid_status", str(exc))
        except BudgetExhausted as exc:
            await session.commit()
            return _json_error(409, "budget_exhausted", str(exc))
    return record.model_dump()


@router.post("/discussion-sessions/{session_id}/proposals", status_code=201)
async def create_proposal(session_id: str, request: Request) -> Any:
    bench = request.app.state.workbench
    actor, error = _actor(request)
    if error is not None:
        return error
    payload = await _body(request)
    if payload is None:
        return _json_error(400, "validation_error", "request body must be a JSON object")
    try:
        body = ProposalBody.model_validate(payload)
    except ValidationError as exc:
        return _json_error(400, "validation_error", str(exc))
    if body.author_bot_id != actor:
        return _json_error(403, "forbidden", "author_bot_id must match X-Bot-Id")
    async with bench.db_session() as session:
        try:
            result = await submit_proposal(
                session_id, body.author_bot_id, body.body_md, session=session
            )
            await session.commit()
        except SessionNotFound:
            await session.rollback()
            return _json_error(404, "session_not_found", f"session not found: {session_id}")
        except Forbidden as exc:
            await session.rollback()
            return _json_error(403, "forbidden", str(exc))
        except InvalidStatus as exc:
            await session.rollback()
            return _json_error(409, "invalid_status", str(exc))
        except NotParticipant as exc:
            await session.rollback()
            return _json_error(403, "not_participant", str(exc))
        except DuplicateProposal as exc:
            await session.rollback()
            return _json_error(409, "duplicate_proposal", str(exc))
    return JSONResponse(status_code=201, content=result)


@router.get("/discussion-sessions/{session_id}/proposals")
async def get_proposals(session_id: str, request: Request, include_history: bool = False) -> Any:
    bench = request.app.state.workbench
    actor, error = _actor(request)
    if error is not None:
        return error
    async with bench.db_session() as session:
        try:
            items = await list_proposals(session_id, actor, session=session, include_history=include_history)
        except SessionNotFound:
            return _json_error(404, "session_not_found", f"session not found: {session_id}")
        except NotParticipant as exc:
            return _json_error(403, "not_participant", str(exc))
        except InvalidStatus as exc:
            return _json_error(409, "invalid_status", str(exc))
    return {"items": items}


@router.post("/discussion-sessions/{session_id}/reviews", status_code=201)
async def create_review(session_id: str, request: Request) -> Any:
    bench = request.app.state.workbench
    actor, error = _actor(request)
    if error is not None:
        return error
    payload = await _body(request)
    if payload is None:
        return _json_error(400, "validation_error", "request body must be a JSON object")
    try:
        ballot = ReviewBallot.model_validate(payload)
    except ValidationError as exc:
        return _json_error(400, "validation_error", str(exc))
    if ballot.reviewer_bot_id != actor:
        return _json_error(403, "forbidden", "reviewer_bot_id must match X-Bot-Id")
    async with bench.db_session() as session:
        try:
            result = await submit_review(session_id, ballot, session=session)
            await session.commit()
        except SessionNotFound:
            await session.rollback()
            return _json_error(404, "session_not_found", f"session not found: {session_id}")
        except InvalidStatus as exc:
            await session.rollback()
            return _json_error(409, "invalid_status", str(exc))
        except NotParticipant as exc:
            await session.rollback()
            return _json_error(403, "not_participant", str(exc))
        except ProposalNotFound as exc:
            await session.rollback()
            return _json_error(404, "proposal_not_found", str(exc))
        except SelfReviewForbidden as exc:
            await session.rollback()
            return _json_error(409, "self_review_forbidden", str(exc))
        except DuplicateReview as exc:
            await session.rollback()
            return _json_error(409, "duplicate_review", str(exc))
    return JSONResponse(status_code=201, content=result)


@router.post("/discussion-sessions/{session_id}/scope/clarify")
async def clarify_session_scope(session_id: str, request: Request) -> Any:
    bench = request.app.state.workbench
    actor, error = _actor(request)
    if error is not None:
        return error
    payload = await _body(request)
    if payload is None:
        return _json_error(400, "validation_error", "request body must be a JSON object")
    try:
        body = ClarifyScopeBody.model_validate(payload)
    except ValidationError as exc:
        return _json_error(400, "validation_error", str(exc))
    try:
        record = await clarify_scope(
            bench,
            session_id,
            actor_bot_id=actor,
            feedback=body.text,
            expected_version=body.expected_version,
        )
    except SessionNotFound:
        return _json_error(404, "session_not_found", f"session not found: {session_id}")
    except Forbidden as exc:
        return _json_error(403, "forbidden", str(exc))
    except InvalidStatus as exc:
        return _json_error(409, str(exc), str(exc))
    return record.model_dump()


@router.post("/discussion-sessions/{session_id}/scope/adopt")
async def adopt_session_scope(session_id: str, request: Request) -> Any:
    bench = request.app.state.workbench
    actor, error = _actor(request)
    if error is not None:
        return error
    payload = await _body(request)
    if payload is None:
        return _json_error(400, "validation_error", "request body must be a JSON object")
    try:
        body = AdoptScopeBody.model_validate(payload)
    except ValidationError as exc:
        return _json_error(400, "validation_error", str(exc))
    try:
        record = await adopt_scope(
            bench, session_id, actor_bot_id=actor, version=body.version
        )
        # Adoption, not the clarification model, is the only entry to discussion.
        await discussion_driver.run_session(bench, session_id)
    except SessionNotFound:
        return _json_error(404, "session_not_found", f"session not found: {session_id}")
    except Forbidden as exc:
        return _json_error(403, "forbidden", str(exc))
    except InvalidStatus as exc:
        return _json_error(409, str(exc), str(exc))
    return record.model_dump()


_CONVERGE_STATUS = {
    "budget_exhausted": "budget_exhausted",
    "submit_human": "converged_pending_human",
    "no_improvement": "converged_pending_human",
    "ask_user": "awaiting_scope_decision",
    "revise": "round_n_revise",
}


async def _converge_once(session, session_id: str, actor: str, body: ConvergeBody):
    store = DiscussionSessionStore(session)
    record = await store.get_locked(session_id)
    if actor != record.leader_bot_id and actor not in record.participant_bot_ids:
        raise Forbidden("only the leader or a participant can converge")
    if record.status != "cross_review":
        raise InvalidStatus(record.status)
    try:
        assert_scope_adopted(record)
    except ValueError as exc:
        raise InvalidStatus(str(exc)) from exc
    state = await build_round_state(
        session,
        record,
        tokens_used=body.tokens_used,
        elapsed_seconds=body.elapsed_seconds,
        extra_dissent=body.dissent_items,
    )
    action, reason = should_converge(state)
    report = (
        report_with_limit(record, state.requirement_report)
        if state.requirement_report
        else None
    )
    updated = record.model_copy(
        update={"status": _CONVERGE_STATUS[action], "requirement_report": report}
    )
    await store.save(updated)
    return action, reason, updated, state.dissent_items


@router.post("/discussion-sessions/{session_id}/converge")
async def converge_session(session_id: str, request: Request) -> Any:
    bench = request.app.state.workbench
    actor, error = _actor(request)
    if error is not None:
        return error
    payload = await _optional_body(request)
    if payload is None:
        return _json_error(400, "validation_error", "request body must be a JSON object")
    try:
        body = ConvergeBody.model_validate(payload)
    except ValidationError as exc:
        return _json_error(400, "validation_error", str(exc))
    async with bench.db_session() as session:
        try:
            action, reason, record, dissent_items = await retry_locked(
                session,
                lambda: _converge_once(session, session_id, actor, body),
            )
            await session.commit()
        except SessionNotFound:
            await session.rollback()
            return _json_error(404, "session_not_found", f"session not found: {session_id}")
        except Forbidden as exc:
            await session.rollback()
            return _json_error(403, "forbidden", str(exc))
        except InvalidStatus as exc:
            await session.rollback()
            return _json_error(409, "invalid_status", str(exc))
    return {
        "action": action,
        "reason": reason,
        "session": record.model_dump(),
        "dissent_items": dissent_items,
    }


@router.post("/discussion-sessions/{session_id}/submit-decision", status_code=201)
async def submit_session_decision(session_id: str, request: Request) -> Any:
    bench = request.app.state.workbench
    actor, error = _actor(request)
    if error is not None:
        return error
    payload = await _body(request)
    if payload is None:
        return _json_error(400, "validation_error", "request body must be a JSON object")
    try:
        body = SubmitDecisionBody.model_validate(payload)
    except ValidationError as exc:
        return _json_error(400, "validation_error", str(exc))
    async with bench.db_session() as session:
        try:
            package = await submit_decision(
                session_id,
                body.body_md,
                body.dissent_items,
                actor_bot_id=actor,
                session=session,
            )
            await session.commit()
        except SessionNotFound:
            await session.rollback()
            return _json_error(404, "session_not_found", f"session not found: {session_id}")
        except Forbidden as exc:
            await session.rollback()
            return _json_error(403, "forbidden", str(exc))
        except InvalidStatus as exc:
            await session.rollback()
            return _json_error(409, "invalid_status", str(exc))
    return JSONResponse(status_code=201, content=package.model_dump())


@router.post("/discussion-sessions/{session_id}/resolve")
async def resolve_session_decision(session_id: str, request: Request) -> Any:
    bench = request.app.state.workbench
    actor, error = _actor(request)
    if error is not None:
        return error
    payload = await _body(request)
    if payload is None:
        return _json_error(400, "validation_error", "request body must be a JSON object")
    try:
        body = ResolveBody.model_validate(payload)
    except ValidationError as exc:
        return _json_error(400, "validation_error", str(exc))
    async with bench.db_session() as session:
        try:
            record = await resolve_decision(
                session_id,
                body.decision,
                body.comment,
                run_id=body.run_id,
                reopen_mode=body.reopen_mode,
                actor_bot_id=actor,
                bench=bench,
                session=session,
            )
            await session.commit()
        except SessionNotFound:
            await session.rollback()
            return _json_error(404, "session_not_found", f"session not found: {session_id}")
        except Forbidden as exc:
            await session.rollback()
            return _json_error(403, "forbidden", str(exc))
        except InvalidStatus as exc:
            await session.rollback()
            reason = str(exc)
            if reason.startswith("final_requirement_"):
                # The human approval gate has a precise server-side reason;
                # expose it as the category instead of collapsing every 409
                # into ``invalid_status``.  The body still carries the same
                # code in ``detail`` for clients that only read that field.
                return _json_error(409, reason, reason)
            return _json_error(409, "invalid_status", reason)
        except InvalidDecision as exc:
            await session.rollback()
            return _json_error(400, "validation_error", str(exc))
        except RunNotFound as exc:
            await session.rollback()
            return _json_error(404, "run_not_found", str(exc))
    if body.decision == "request_changes":
        await discussion_driver.run_session(bench, session_id)
    return record.model_dump()


@router.get("/projects/{project_id}/discussion-sessions")
async def list_project_sessions(project_id: str, request: Request) -> Any:
    bench = request.app.state.workbench
    actor, error = _actor(request)
    if error is not None:
        return error
    if project_id not in bench.projects:
        return _json_error(404, "project_not_found", f"project not found: {project_id}")
    async with bench.db_session() as session:
        records = await DiscussionSessionStore(session).list_for_project(project_id)
    from app.workflow.projection import find_run_for_session

    items = []
    for record in records:
        run = find_run_for_session(bench.runs, record.session_id)
        items.append(
            {
                **record.model_dump(),
                "workflow": bench.workflow_projection(run, discussion=record),
            }
        )
    return {"items": items}


@router.get("/discussion-sessions/{session_id}")
async def get_discussion_session(session_id: str, request: Request) -> Any:
    bench = request.app.state.workbench
    actor, error = _actor(request)
    if error is not None:
        return error
    async with bench.db_session() as session:
        try:
            record = await DiscussionSessionStore(session).get(session_id)
        except SessionNotFound:
            return _json_error(404, "session_not_found", f"session not found: {session_id}")
    if actor not in record.participant_bot_ids and actor != record.leader_bot_id:
        return _json_error(403, "not_participant", "actor is not a participant of this session")
    from app.workflow.projection import find_run_for_session

    run = find_run_for_session(bench.runs, record.session_id)
    return {
        **record.model_dump(),
        "workflow": bench.workflow_projection(run, discussion=record),
    }


@router.get("/discussion-sessions/{session_id}/reviews")
async def list_session_reviews(session_id: str, request: Request) -> Any:
    bench = request.app.state.workbench
    actor, error = _actor(request)
    if error is not None:
        return error
    async with bench.db_session() as session:
        try:
            record = await DiscussionSessionStore(session).get(session_id)
        except SessionNotFound:
            return _json_error(404, "session_not_found", f"session not found: {session_id}")
        if actor not in record.participant_bot_ids and actor != record.leader_bot_id:
            return _json_error(403, "not_participant", "actor is not a participant of this session")
        rows = (
            (
                await session.execute(
                    select(DiscussionReviewRow).where(DiscussionReviewRow.session_id == session_id)
                )
            )
            .scalars()
            .all()
        )
    return {"items": [row.payload for row in rows]}

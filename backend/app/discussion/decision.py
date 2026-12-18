"""DecisionPackage creation and the human specification gate."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.discussion.converge import current_round_gate_summary
from app.discussion.models import (
    DecisionPackage,
    DecisionRevision,
    DiscussionGenerationToken,
    DiscussionSession,
    ReviewBallot,
)
from app.discussion.proposals import start_round
from app.discussion.requirement_scope import (
    assert_final_requirement_gate,
    assert_scope_adopted,
    is_bounded,
)
from app.discussion.session_store import (
    DiscussionSessionStore,
    Forbidden,
    InvalidStatus,
    assert_generation_current,
    manual_round_ended,
    retry_locked,
)
from app.execution.baseline import hash_artifact
from app.execution.run_profile import store_approved_baseline_hash
from app.execution.run_state_store import read_run_execution_state
from app.storage.models import DiscussionProposalRow, DiscussionReviewRow

CANONICAL_FIELDS = (
    "session_id",
    "requirement_snapshot_hash",
    "proposal_ids",
    "dissent_items",
    "hard_gate_summary",
    "body_md",
)


class InvalidDecision(Exception):
    pass


class RunNotFound(Exception):
    pass


def decision_package_digest(fields: dict) -> str:
    canonical = {field: fields[field] for field in CANONICAL_FIELDS}
    return hash_artifact(canonical)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _latest_revision(record: DiscussionSession) -> DecisionRevision | None:
    if not record.decision_revisions:
        return None
    return max(record.decision_revisions, key=lambda revision: revision.revision)


def _mark_latest_revision(
    record: DiscussionSession,
    status: str,
    *,
    comment: str | None = None,
    resolved: bool = True,
) -> list[DecisionRevision]:
    revisions: list[DecisionRevision] = []
    latest = _latest_revision(record)
    for revision in record.decision_revisions:
        if latest is not None and revision.revision == latest.revision:
            revision = revision.model_copy(
                update={
                    "status": status,
                    "comment": comment if comment is not None else revision.comment,
                    "resolved_at": _now_iso() if resolved else revision.resolved_at,
                }
            )
        revisions.append(revision)
    return revisions


async def _submit_once(
    session: AsyncSession,
    session_id: str,
    body_md: str,
    dissent_items: list[str],
    actor_bot_id: str,
    generation: DiscussionGenerationToken | None = None,
) -> DecisionPackage:
    store = DiscussionSessionStore(session)
    record = await store.get_locked(session_id)
    if actor_bot_id != record.leader_bot_id:
        raise Forbidden("only the session leader can submit a decision")
    # Authoritative linearization point: a pause intent that arrived after the
    # driver's out-of-transaction checkpoint still vetoes the commit, and only
    # the generation captured before the model call may write the package.
    if record.pause_requested:
        raise InvalidStatus("paused")
    if generation is not None:
        assert_generation_current(record, generation)
    if record.status != "converged_pending_human":
        raise InvalidStatus(record.status)
    if manual_round_ended(record):
        # A manual end never produces a decision package; only an explicit new
        # round (rounds/start with the control revision) may resume the flow.
        raise InvalidStatus("manual_round_ended")
    if record.decision_package is not None:
        raise InvalidStatus("decision package already exists")
    if is_bounded(record):
        try:
            assert_scope_adopted(record)
        except ValueError as exc:
            raise InvalidStatus(str(exc)) from exc
        report = record.final_requirement_report or {}
        digest = hashlib.sha256(body_md.encode("utf-8")).hexdigest()
        if report.get("decision_body_sha256") != digest:
            raise InvalidStatus("final_requirement_review_stale")
    proposal_rows = list(
        (
            await session.execute(
                select(DiscussionProposalRow)
                .where(DiscussionProposalRow.session_id == session_id)
                .order_by(
                    DiscussionProposalRow.round,
                    DiscussionProposalRow.author_bot_id,
                )
            )
        ).scalars()
    )
    current_proposal_ids = {
        row.proposal_id
        for row in proposal_rows
        if row.round == record.current_round
        and not (row.payload or {}).get("stale")
    }
    review_rows = (
        list(
            (
                await session.execute(
                    select(DiscussionReviewRow)
                    .where(
                        DiscussionReviewRow.session_id == session_id,
                        DiscussionReviewRow.proposal_id.in_(current_proposal_ids),
                    )
                    .order_by(
                        DiscussionReviewRow.proposal_id,
                        DiscussionReviewRow.reviewer_bot_id,
                    )
                )
            ).scalars()
        )
        if current_proposal_ids
        else []
    )
    review_dissent: list[str] = []
    for row in review_rows:
        review_dissent.extend(
            ReviewBallot.model_validate(row.payload).dissent_items
        )
    combined_dissent = [
        item
        for item in dict.fromkeys([*dissent_items, *review_dissent])
        if not record.is_dissent_resolved(item)
    ]
    hard_gate_summary = await current_round_gate_summary(session, record)
    package = {
        "decision_id": str(uuid.uuid4()),
        "session_id": session_id,
        "requirement_snapshot_hash": record.requirement_snapshot_hash,
        "proposal_ids": [row.proposal_id for row in proposal_rows],
        "dissent_items": combined_dissent,
        "hard_gate_summary": hard_gate_summary,
        "body_md": body_md,
    }
    package["sha256"] = decision_package_digest(package)
    package_obj = DecisionPackage.model_validate(package)
    revisions: list[DecisionRevision] = []
    for revision in record.decision_revisions:
        if revision.status == "pending":
            revision = revision.model_copy(
                update={"status": "superseded", "resolved_at": _now_iso()}
            )
        revisions.append(revision)
    lint_report = record.checkpoint.get("lint_report")
    revisions.append(
        DecisionRevision(
            revision=len(revisions) + 1,
            package=package_obj,
            status="pending",
            created_at=_now_iso(),
            lint_report=lint_report if isinstance(lint_report, dict) else None,
            post_review_summary=list(record.post_review_summary),
        )
    )
    updated = record.model_copy(
        update={
            "decision_package": package_obj,
            "decision_revisions": revisions,
        }
    )
    await store.save(updated)
    return package_obj


async def submit_decision(
    session_id: str,
    body_md: str,
    dissent_items: list[str],
    *,
    actor_bot_id: str,
    session: AsyncSession,
    generation: DiscussionGenerationToken | None = None,
) -> DecisionPackage:
    return await retry_locked(
        session,
        lambda: _submit_once(
            session,
            session_id,
            body_md,
            dissent_items,
            actor_bot_id,
            generation=generation,
        ),
    )


def _resolve_lock(bench) -> asyncio.Lock:
    lock = getattr(bench, "_discussion_resolve_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        setattr(bench, "_discussion_resolve_lock", lock)
    return lock


async def resolve_decision(
    session_id: str,
    decision: str,
    comment: str | None = None,
    *,
    run_id: str | None = None,
    reopen_mode: str | None = None,
    actor_bot_id: str,
    bench,
    session: AsyncSession,
) -> DiscussionSession:
    async with _resolve_lock(bench):
        return await _resolve_once(
            session_id,
            decision,
            comment=comment,
            run_id=run_id,
            reopen_mode=reopen_mode,
            actor_bot_id=actor_bot_id,
            bench=bench,
            session=session,
        )


async def _request_changes(
    record: DiscussionSession,
    *,
    store: DiscussionSessionStore,
    session: AsyncSession,
    comment: str | None,
    reopen_mode: str | None,
    actor_bot_id: str,
) -> DiscussionSession:
    if not (comment or "").strip():
        raise InvalidDecision("comment_required")
    if (record.checkpoint or {}).get("budget_handoff"):
        # The unfinished package is a terminal handoff for this session: the
        # remaining balance is below the minimum for Leader synthesis plus
        # independent review.  Only a new session (or a human scope change) can
        # spend model tokens again.
        raise InvalidStatus("token_budget_insufficient")
    if (
        record.budget.max_tokens is not None
        and record.tokens_used >= record.budget.max_tokens
    ):
        raise InvalidStatus("token_budget_exhausted")
    mode = reopen_mode or "resynthesize"
    if mode not in {"resynthesize", "revise_round"}:
        raise InvalidDecision(mode)
    if record.status != "converged_pending_human":
        raise InvalidStatus(record.status)
    if _latest_revision(record) is None and record.decision_package is None:
        raise InvalidStatus("decision_package_required")
    if not record.decision_revisions and record.decision_package is not None:
        revisions = [
            DecisionRevision(
                revision=1,
                package=record.decision_package,
                status="changes_requested",
                comment=comment,
                created_at=_now_iso(),
                resolved_at=_now_iso(),
                post_review_summary=list(record.post_review_summary),
            )
        ]
    else:
        revisions = _mark_latest_revision(
            record, "changes_requested", comment=comment
        )
    checkpoint = dict(record.checkpoint or {})
    checkpoint["synthesis_attempts"] = 0
    checkpoint["synthesis_stage"] = "synthesizing"
    checkpoint.pop("lint_report", None)
    fields: dict = {
        "status": "converged_pending_human",
        "decision_package": None,
        "decision_revisions": revisions,
        "resolution_comment": comment,
        "checkpoint": checkpoint,
        "post_review_summary": [],
        "final_requirement_report": None,
    }
    if mode == "revise_round":
        extensions = list(record.human_round_extensions)
        if record.current_round >= record.effective_max_rounds():
            if len(extensions) >= 2:
                raise InvalidStatus("round_extension_limit")
            extensions.append(
                {
                    "actor": actor_bot_id,
                    "at": _now_iso(),
                    "reason": comment,
                    "added_rounds": 1,
                }
            )
        fields["human_round_extensions"] = extensions
    updated = record.model_copy(update=fields)
    await store.save(updated)
    if mode == "revise_round":
        return await start_round(
            record.session_id,
            None,
            actor_bot_id=actor_bot_id,
            session=session,
        )
    return updated


async def _resolve_once(
    session_id: str,
    decision: str,
    *,
    comment: str | None,
    run_id: str | None,
    reopen_mode: str | None,
    actor_bot_id: str,
    bench,
    session: AsyncSession,
) -> DiscussionSession:
    if decision not in {"approved", "rejected", "request_changes"}:
        raise InvalidDecision(decision)
    store = DiscussionSessionStore(session)
    record = await store.get(session_id)
    if actor_bot_id != record.leader_bot_id:
        raise Forbidden("only the session leader can resolve a decision")
    if manual_round_ended(record):
        raise InvalidStatus("manual_round_ended")
    if record.status == "approved" and decision == "approved":
        return record
    if decision == "request_changes":
        return await _request_changes(
            record,
            store=store,
            session=session,
            comment=comment,
            reopen_mode=reopen_mode,
            actor_bot_id=actor_bot_id,
        )
    if record.status != "converged_pending_human" or record.decision_package is None:
        raise InvalidStatus(record.status)
    package = record.decision_package
    if decision == "approved":
        try:
            assert_scope_adopted(record)
            assert_final_requirement_gate(record, package.body_md)
        except ValueError as exc:
            raise InvalidStatus(str(exc)) from exc
        body = package.body_md.split()
        async for previous in store.predecessors(record):
            rejected = previous.decision_package
            if previous.status == "rejected" and rejected is not None and rejected.body_md.split() == body:
                raise InvalidStatus("本版正文与被打回版本相同，请先根据驳回意见修改规格")
    run = None
    if decision == "approved" and run_id is not None:
        run = bench.runs.get(run_id)
        if run is None:
            raise RunNotFound(run_id)
    # Release the read transaction before persist_run_execution_state writes on
    # another connection; the in-process lock keeps approvals serialized.
    await session.rollback()
    if decision == "approved" and run_id is not None and run is not None:
        digest = package.sha256
        existing = read_run_execution_state(bench.db_path, run_id)
        if existing is not None:
            merged = {**existing.approved_baseline_hashes, "DecisionPackage": digest}
            await bench.persist_run_execution_state(
                run_id,
                existing.execution_profile,
                merged,
                approved_plan_hash=existing.approved_plan_hash,
                allowed_tool_refs=list(existing.allowed_tool_refs),
            )
        else:
            store_approved_baseline_hash(run, "DecisionPackage", digest)
    record = await store.get_locked(session_id)
    if record.status == "approved" and decision == "approved":
        return record
    if record.status != "converged_pending_human":
        raise InvalidStatus(record.status)
    revision_status = "approved" if decision == "approved" else "rejected"
    revisions = _mark_latest_revision(
        record,
        revision_status,
        comment=comment,
    )
    if not revisions and package is not None:
        revisions = [
            DecisionRevision(
                revision=1,
                package=package,
                status=revision_status,  # type: ignore[arg-type]
                comment=comment,
                created_at=_now_iso(),
                resolved_at=_now_iso(),
                post_review_summary=list(record.post_review_summary),
            )
        ]
    fields: dict = {
        "status": decision,
        "decision_revisions": revisions,
    }
    if comment is not None:
        fields["resolution_comment"] = comment
    updated = record.model_copy(update=fields)
    await store.save(updated)
    return updated


__all__ = [
    "CANONICAL_FIELDS",
    "InvalidDecision",
    "RunNotFound",
    "decision_package_digest",
    "resolve_decision",
    "submit_decision",
]

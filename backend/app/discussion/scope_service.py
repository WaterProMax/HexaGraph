"""Transactional clarification, revision and adoption of requirement scopes."""

from __future__ import annotations

import json
import logging
from typing import Any

from app.discussion.messages import LOG
from app.discussion.models import DiscussionSession, RequirementScope, ScopeSupplement
from app.discussion.proposals import mark_round_stale
from app.discussion.requirement_scope import (
    initial_scope,
    is_bounded,
    new_supplement,
    normalize_scope,
    scope_prompt_payload,
    scope_safety_issues,
    utc_now,
)
from app.discussion.session_store import (
    DiscussionSessionStore,
    Forbidden,
    InvalidStatus,
    retry_locked,
)

logger = logging.getLogger(__name__)


def _json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    value = json.loads(cleaned)
    if not isinstance(value, dict):
        raise ValueError("clarification output must be a JSON object")
    return value


def _scope_versions(record: DiscussionSession, scope: RequirementScope) -> list[RequirementScope]:
    versions = {item.version: item for item in record.scope_versions if item.version > 0}
    if record.requirement_scope and record.requirement_scope.version > 0:
        # A revision in flight temporarily marks the current version as
        # ``clarifying``.  Keep the archived version (the adopted snapshot) so
        # history never rewrites what the user actually adopted.
        versions.setdefault(record.requirement_scope.version, record.requirement_scope)
    versions[scope.version] = scope
    return [versions[key] for key in sorted(versions)]


async def clarify_scope(
    bench: Any,
    session_id: str,
    *,
    actor_bot_id: str,
    feedback: str = "",
    expected_version: int,
) -> DiscussionSession:
    """Run one real clarification call without starting any discussion Bot."""
    from app.discussion.driver import (  # local import avoids the driver cycle
        BudgetLow,
        _call,
        _load_bot_context,
        _persist_usage,
        _seed_metric,
        _system,
        _system_for,
        is_running,
    )

    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)

        async def begin() -> DiscussionSession:
            locked = await store.get_locked(session_id)
            if actor_bot_id != locked.leader_bot_id:
                raise Forbidden("only the session leader can clarify requirements")
            if not is_bounded(locked):
                raise InvalidStatus("legacy_session_has_no_scope_clarifier")
            if locked.status in {"approved", "rejected", "terminated", "budget_exhausted"}:
                raise InvalidStatus(locked.status)
            if (
                locked.budget.max_tokens is not None
                and locked.tokens_used >= locked.budget.max_tokens
            ):
                raise InvalidStatus("token_budget_exhausted")
            scope = locked.requirement_scope or initial_scope(locked)
            if scope.version != expected_version:
                raise InvalidStatus("scope_version_conflict")
            if scope.status == "clarifying":
                raise InvalidStatus("scope_clarification_in_progress")
            supplements = list(scope.supplements)
            new_feedback = feedback.strip()
            created_supplement: ScopeSupplement | None = None
            if new_feedback:
                pending = next(
                    (
                        item
                        for item in reversed(supplements)
                        if item.used_in_version is None and item.text == new_feedback
                    ),
                    None,
                )
                if pending is None:
                    created_supplement = new_supplement(new_feedback, actor_bot_id)
                    supplements.append(created_supplement)
            preparing = scope.model_copy(
                update={
                    "status": "clarifying",
                    "supplements": supplements,
                    "generation": scope.generation + 1,
                    "error": None,
                }
            )
            await store.save(
                locked.model_copy(
                    update={
                        "requirement_scope": preparing,
                        # Reports describe the old adopted version; they must
                        # not look valid while a new boundary is under review.
                        "requirement_report": None,
                        "final_requirement_report": None,
                    }
                )
            )
            if created_supplement is not None:
                # The user's own words stay visible in the conversation even if
                # the clarification call fails and is retried.
                await LOG.append(
                    session,
                    session_id,
                    "user",
                    round_no=locked.current_round,
                    payload={
                        "event": "supplement",
                        "text": new_feedback,
                        "supplement_id": created_supplement.supplement_id,
                        "scope_version": scope.version,
                    },
                )
            return locked.model_copy(update={"requirement_scope": preparing})

        prepared = await retry_locked(session, begin)
        await session.commit()
        snapshot = prepared.requirement_scope
        assert snapshot is not None

    # Clarification spends the same session budget.  Seed the in-process
    # counters from the persisted record first so a later write cannot reset
    # ``tokens_used`` to just this call's usage.  When no driver is running,
    # restart the elapsed clock from the persisted total so idle time at an
    # approval gate is not charged to the discussion budget.
    _seed_metric(
        bench,
        session_id,
        prepared,
        force=not is_running(bench, session_id),
    )
    try:
        bot, memory, files_text = await _load_bot_context(bench, prepared, prepared.leader_bot_id)
        system = _system_for(
            bot,
            memory,
            files_text,
            "requirement_clarification.md",
            prepared.execution_snapshot or None,
        )
        payload = {
            "original_requirement": snapshot.original_requirement,
            "original_message_id": snapshot.original_message_id,
            "previous_scope": scope_prompt_payload(prepared, adopted=False),
            "previous_questions": [
                {
                    "item_id": item.item_id,
                    "kind": item.kind,
                    "text": item.text,
                    "disposition": item.disposition,
                    "blocking": item.blocking,
                }
                for item in snapshot.items
                if item.kind in {"Q", "A"}
            ],
            "answered_items": [
                {
                    "item_id": item.item_id,
                    "text": item.text,
                    "disposition": item.disposition,
                    "resolution": (
                        item.resolution.model_dump() if item.resolution else None
                    ),
                }
                for item in snapshot.items
                if item.kind != "Q"
                or (
                    item.resolution is not None
                    and item.resolution.answer_status == "complete"
                )
                or item.disposition in {"answered", "resolved", "accepted"}
            ],
            "user_feedback": feedback.strip(),
            "instruction": "先消化已答问题，再生成下一版需求边界草稿；不要重复追问已回答内容，不要开始多 Bot 讨论。",
        }
        result = await _call(
            bench,
            session_id,
            bot,
            [
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            operation="clarification",
            json_mode=True,
            checkpoint=False,
        )
        normalized = normalize_scope(
            _json_object(result.text),
            previous=snapshot,
            supplements=snapshot.supplements,
            actor=actor_bot_id,
        )
        normalized = normalized.model_copy(
            update={
                "generation": snapshot.generation,
                "supplements": [
                    item.model_copy(update={"used_in_version": normalized.version})
                    for item in snapshot.supplements
                ],
            }
        )
    except BudgetLow as low:
        logger.warning("requirement clarification budget low for %s: %s", session_id, low.snapshot)
        error_text = (
            "token_budget_low:"
            + json.dumps(low.snapshot, ensure_ascii=False)[:800]
        )
        async with bench.db_session() as session:
            store = DiscussionSessionStore(session)

            async def fail_low() -> DiscussionSession:
                locked = await store.get_locked(session_id)
                current = locked.requirement_scope
                if current is None or current.generation != snapshot.generation:
                    return locked
                failed = current.model_copy(
                    update={
                        "status": "failed",
                        "error": error_text,
                    }
                )
                await store.save(locked.model_copy(update={"requirement_scope": failed}))
                return locked.model_copy(update={"requirement_scope": failed})

            saved = await retry_locked(session, fail_low)
            await session.commit()
        await _persist_usage(bench, session_id)
        return saved
    except Exception as exc:  # model/parse/validation errors all preserve input
        logger.warning("requirement clarification failed for %s: %s", session_id, exc)
        error_text = str(exc)[:500] or type(exc).__name__
        async with bench.db_session() as session:
            store = DiscussionSessionStore(session)

            async def fail() -> DiscussionSession:
                locked = await store.get_locked(session_id)
                current = locked.requirement_scope
                if current is None or current.generation != snapshot.generation:
                    return locked
                failed = current.model_copy(
                    update={
                        "status": "failed",
                        "error": error_text,
                    }
                )
                await store.save(locked.model_copy(update={"requirement_scope": failed}))
                return locked.model_copy(update={"requirement_scope": failed})

            saved = await retry_locked(session, fail)
            await session.commit()
        await _persist_usage(bench, session_id)
        return saved

    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)

        async def publish() -> DiscussionSession:
            locked = await store.get_locked(session_id)
            current = locked.requirement_scope
            if (
                current is None
                or current.generation != snapshot.generation
                or current.status != "clarifying"
            ):
                raise InvalidStatus("stale_scope_clarification")
            updated = locked.model_copy(
                update={
                    "requirement_scope": normalized,
                    "scope_versions": _scope_versions(locked, normalized),
                }
            )
            await store.save(updated)
            return updated

        saved = await retry_locked(session, publish)
        await session.commit()
    await _persist_usage(bench, session_id)
    await _system(
        bench,
        session_id,
        "scope_clarified",
        f"需求边界 v{normalized.version} 草稿已生成，等待用户检查并采用。",
        round_no=saved.current_round,
        boundary_version=normalized.version,
        change_summary=normalized.change_summary.model_dump(),
    )
    return saved


async def adopt_scope(
    bench: Any,
    session_id: str,
    *,
    actor_bot_id: str,
    version: int,
) -> DiscussionSession:
    """Adopt exactly one ready version and invalidate all older-round evidence."""
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        adoption_round: int | None = None

        async def adopt() -> DiscussionSession:
            nonlocal adoption_round
            locked = await store.get_locked(session_id)
            if actor_bot_id != locked.leader_bot_id:
                raise Forbidden("only the session leader can adopt requirements")
            if not is_bounded(locked):
                raise InvalidStatus("legacy_session_has_no_scope_clarifier")
            if locked.status in {"approved", "rejected", "terminated", "budget_exhausted"}:
                raise InvalidStatus(locked.status)
            scope = locked.requirement_scope
            if (
                locked.adopted_scope_version == version
                and scope is not None
                and scope.version == version
                and scope.status == "adopted"
            ):
                return locked
            if scope is None or scope.version != version:
                raise InvalidStatus("scope_version_conflict")
            if scope.status != "ready":
                raise InvalidStatus("requirement_scope_not_ready")
            safety = scope_safety_issues(scope)
            if safety:
                raise InvalidStatus(
                    "requirement_scope_revalidation_required:"
                    + "；".join(safety)
                )
            adopted = scope.model_copy(
                update={"status": "adopted", "adopted_at": utc_now(), "adopted_by": actor_bot_id}
            )
            next_round = locked.current_round
            stale_count = 0
            if locked.current_round > 0:
                stale_count = await mark_round_stale(
                    session_id,
                    locked.current_round,
                    f"scope-v{version}",
                    session=session,
                )
            if stale_count:
                # The adopted scope invalidated proposals that belonged to the
                # current round.  Re-running them under the same round number
                # mixed old and new ballots in the score panel and made the
                # round limit meaningless.  A real scope change is a new round.
                next_round = locked.current_round + 1
                adoption_round = next_round
            fields: dict[str, Any] = {
                "requirement_scope": adopted,
                "scope_versions": _scope_versions(locked, adopted),
                "adopted_scope_version": version,
                "scope_adoptions": [
                    *locked.scope_adoptions,
                    {
                        "version": version,
                        "actor": actor_bot_id,
                        "adopted_at": adopted.adopted_at,
                        "round": next_round,
                    },
                ],
                "requirement_report": None,
                "final_requirement_report": None,
                "decision_package": None,
                "post_review_summary": [],
            }
            if locked.current_round > 0:
                fields.update(
                    {
                        "control_epoch": locked.control_epoch + 1,
                        "conductor_revision": locked.conductor_revision + 1,
                        "checkpoint": {},
                        "current_round": next_round,
                        "status": (
                            "round1_independent"
                            if next_round == 1
                            else "round_n_revise"
                        ),
                    }
                )
                if next_round > locked.effective_max_rounds():
                    # A human scope adoption after the round limit is an
                    # explicit human extension, recorded like request-changes
                    # extensions instead of silently running past max_rounds.
                    fields["human_round_extensions"] = [
                        *locked.human_round_extensions,
                        {
                            "actor": actor_bot_id,
                            "at": adopted.adopted_at,
                            "reason": f"scope-v{version} 采用后重跑",
                            "added_rounds": 1,
                        },
                    ]
            updated = locked.model_copy(update=fields)
            await store.save(updated)
            return updated

        saved = await retry_locked(session, adopt)
        await session.commit()
    if adoption_round is not None:
        from app.discussion.driver import _system  # local import avoids the cycle

        await _system(
            bench,
            session_id,
            "scope_adopted",
            f"已采用需求边界 v{version}；上一轮方案已作废，开始第 {saved.current_round} 轮讨论。",
            round_no=saved.current_round,
            round=saved.current_round,
            boundary_version=version,
        )
    return saved


__all__ = ["adopt_scope", "clarify_scope"]

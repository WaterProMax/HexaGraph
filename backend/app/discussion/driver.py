"""Background driver for a P4 multi-bot discussion session.

A discussion session has no run, so ``call_agent`` (which requires a frozen run
pin) cannot be used.  Every model call follows ``app.bots.chat.chat_reply``:
load the bot's *current* record, build the chat system prompt with private
memory and library files, then ``gateway.complete`` with the bot's own model,
provider reference and (optional) endpoint.

``step`` is the single state advance entry point.  It decides the next action
purely from SQLite state (session status, proposals, reviews, ``paused``), so a
crashed process can resume by calling it again.  ``run_session`` keeps at most
one background task per session on the bench object.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.runtime import bot_endpoint, call_agent
from app.bots.chat import system_prompt
from app.bots.files import BotFileStore, budget_chars, context_window, render_file_slot
from app.bots.registry import BotRegistry
from app.discussion.converge import (
    REQUIRED_HARD_GATE_COUNT,
    REQUIRED_HARD_GATES,
    build_round_state,
    should_converge,
)
from app.discussion.cross_review import (
    DuplicateReview,
    ProposalNotFound,
    SelfReviewForbidden,
    proposal_totals,
    submit_review,
)
from app.discussion.decision import submit_decision
from app.discussion.messages import LOG
from app.discussion.models import (
    DiscussionGenerationToken,
    DiscussionSession,
    ReviewBallot,
)
from app.discussion.post_review import (
    ArbitrationResult,
    arbitrate,
    format_blocking_feedback,
    normalize_verdict,
    post_review_payload,
    select_reviewers,
)
from app.discussion.proposals import (
    BudgetExhausted,
    DuplicateProposal,
    mark_round_stale,
    open_cross_review,
    start_round,
    submit_proposal,
    unseal_if_complete,
)
from app.discussion.role_profiles import (
    check_dimension_coverage,
    dimension_coverage_payload,
    resolve_primary_dimension,
    role_responsibility,
)
from app.discussion.session_store import (
    DiscussionSessionStore,
    Forbidden,
    InvalidStatus,
    NotParticipant,
    SessionNotFound,
    assert_generation_current,
    check_control_revision,
    manual_round_ended,
    retry_locked,
)
from app.discussion.spec_linter import (
    ProposalFeature,
    SpecLintResult,
    duplicate_feature_groups,
    extract_proposal_features,
    feature_entries,
    feature_signature,
    format_lint_feedback,
    leader_dedup_hint,
    lint_report_payload,
    lint_synthesized_spec,
)
from app.errors import AgentOutputError, classify_llm_error
from app.leader.steward import DiscussionSteward, InvalidParticipant
from app.memory.injection import build_memory_slot
from app.memory.organizer import contains_secret
from app.schemas.bot import BotInstance
from app.settings import PROMPTS_DIR
from app.storage.models import (
    BotRow,
    DiscussionProposalRow,
    DiscussionReviewRow,
    ProjectMembershipRow,
)

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = frozenset(
    {"approved", "rejected", "terminated", "budget_exhausted"}
)
MAX_PROPOSAL_CHARS = 6000
BOT_TIMEOUT_SECONDS = 120.0
REVIEW_DIMENSIONS = ("value", "feasibility", "testability", "clarity")
# One global synthesis budget shared by the JSON-format retry, lint-driven
# rewrites and the post-synthesis review bounce.  It is persisted in
# ``checkpoint["synthesis_attempts"]`` so a restart cannot reset the cap.
MAX_SYNTHESIS_ATTEMPTS = 3
# Cooperative pause: the HTTP route waits this long for the driver to reach a
# safe checkpoint before returning the "pausing" snapshot to the UI.  A model
# call that outlives the cancel bound is interrupted and marked unknown.
PAUSE_WAIT_SECONDS = 5.0
PAUSE_SESSION_WAIT_SECONDS = 5.0
PAUSE_INFLIGHT_CANCEL_SECONDS = 10.0
# A cancelled driver task is collected for at most this long; a task that still
# keeps running is retired by generation identity instead of blocking shutdown.
CANCEL_COLLECT_SECONDS = 5.0
INTERVENTION_MAX_CHARS = 2000

_CONVERGE_STATUS = {
    "budget_exhausted": "budget_exhausted",
    "submit_human": "converged_pending_human",
    "no_improvement": "converged_pending_human",
}

REVIEW_RETRY_HINT = (
    "上面的输出不是合法的评分 JSON。请只输出一个 JSON 对象，字段为 "
    '{"scores": {"value": 1-5 整数, "feasibility": 1-5 整数, '
    '"testability": 1-5 整数, "clarity": 1-5 整数}, '
    '"score_justification": {同上四个键，各一句理由}, '
    '"hard_gate_results": {"coverage": true/false, '
    '"conflicts_closed_or_recorded": true/false, "evidence_complete": true/false}, '
    '"dissent_items": ["..."]}。不要 Markdown 围栏，不要解释。'
)

LEADER_RETRY_HINT = (
    "上面的回复缺少可解析的自查 JSON。请重新输出完整回复：先输出规格 Markdown，"
    "然后空一行，最后输出一个 ```json 围栏块，块内只有 "
    '{"ok": true/false, "reason": "...", "dissent_items": ["..."]}。'
)

QUALITY_RETRY_HINT = (
    "这一票的空洞安全票检查未通过：未解决分歧为空、三个硬门槛全为 true，"
    "但主责维度的理由没有引用任何 F-xx、具体章节或边界验证点。"
    "请重新评分（仍只输出同一个 JSON 对象）：在主责维度理由中引用至少一个 F-xx 或"
    "具体章节，并指出至少一处具体缺口、假设或边界验证点；其他维度可保持。"
)


class BotFailed(Exception):
    """A bot's model call still failed after the driver's single retry."""

    def __init__(self, bot_id: str, category: str) -> None:
        super().__init__(f"bot {bot_id} failed: {category}")
        self.bot_id = bot_id
        self.category = category


class ConductorFailed(Exception):
    """The coordination model could not turn the supplement into an instruction."""

    def __init__(self, category: str = "conductor_failed") -> None:
        super().__init__(f"conductor failed: {category}")
        self.category = category


class CooperativeStop(Exception):
    """Raised at a safe checkpoint when a pause/manual end must stop the step.

    The driver never interrupts an in-flight model call; it only unwinds after
    the call returns (or after the bounded cancel watchdog fires), so completed
    proposals/reviews are never replayed.  ``phase``/``inflight_state`` travel
    with the exception so the finalizer (batch coordinator or the driver's
    ``finally``) can persist the checkpoint without re-deriving it.

    A subtask only raises this exception; it never finalizes the pause itself,
    so ``paused=True`` is never published while a sibling call can still write.
    """

    def __init__(
        self,
        reason: str,
        *,
        phase: str = "",
        inflight_state: str = "idle",
        round_no: int = 0,
        bot_id: str | None = None,
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.phase = phase
        self.inflight_state = inflight_state
        self.round_no = round_no
        self.bot_id = bot_id


# ---------------------------------------------------------------------------
# bench-scoped state


def _tasks(bench: Any) -> dict[str, asyncio.Task]:
    tasks = getattr(bench, "_discussion_driver_tasks", None)
    if tasks is None:
        tasks = {}
        setattr(bench, "_discussion_driver_tasks", tasks)
    return tasks


def _metrics(bench: Any) -> dict[str, dict[str, float]]:
    metrics = getattr(bench, "_discussion_driver_metrics", None)
    if metrics is None:
        metrics = {}
        setattr(bench, "_discussion_driver_metrics", metrics)
    return metrics


def _metric(bench: Any, session_id: str) -> dict[str, float]:
    entry = _metrics(bench).get(session_id)
    if entry is None:
        entry = {
            "tokens": 0.0,
            "elapsed_base": 0.0,
            "started_at": time.monotonic(),
        }
        _metrics(bench)[session_id] = entry
    return entry


def _phase_tokens(bench: Any) -> dict[str, dict[str, int]]:
    phase = getattr(bench, "_discussion_phase_tokens", None)
    if phase is None:
        phase = {}
        setattr(bench, "_discussion_phase_tokens", phase)
    return phase


def _seed_phase_tokens(bench: Any, session_id: str, record: DiscussionSession) -> None:
    _phase_tokens(bench)[session_id] = {
        str(key): int(value) for key, value in (record.tokens_by_phase or {}).items()
    }


def _seed_metric(
    bench: Any,
    session_id: str,
    record: DiscussionSession,
    *,
    force: bool = False,
) -> dict[str, float]:
    """Seed the in-process counters from the persisted session record.

    A fresh driver task starts from the values SQLite holds, so a process
    restart neither loses usage nor counts the paused interval again.
    """
    metrics = _metrics(bench)
    if not force and session_id in metrics:
        return metrics[session_id]
    _seed_phase_tokens(bench, session_id, record)
    entry = {
        "tokens": float(record.tokens_used),
        "elapsed_base": float(record.elapsed_seconds),
        "started_at": time.monotonic(),
    }
    metrics[session_id] = entry
    return entry


def _elapsed(entry: dict[str, float]) -> int:
    started_at = float(entry.get("started_at", time.monotonic()))
    elapsed_base = float(entry.get("elapsed_base", 0.0))
    return max(int(elapsed_base + max(time.monotonic() - started_at, 0.0)), 0)


async def _persist_usage(bench: Any, session_id: str) -> None:
    """Write the in-process counters back without touching concurrent fields."""
    entry = _metrics(bench).get(session_id)
    if entry is None:
        return
    tokens = int(entry.get("tokens", 0.0))
    elapsed = _elapsed(entry)
    phase_tokens = dict(_phase_tokens(bench).get(session_id, {}))
    try:
        async with bench.db_session() as session:
            store = DiscussionSessionStore(session)

            async def operation() -> None:
                locked = await store.get_locked(session_id)
                merged_phases = {
                    **dict(locked.tokens_by_phase or {}),
                    **phase_tokens,
                }
                await store.save(
                    locked.model_copy(
                        update={
                            "tokens_used": tokens,
                            "elapsed_seconds": elapsed,
                            "tokens_by_phase": merged_phases,
                        }
                    )
                )
                await session.commit()

            await retry_locked(session, operation)
    except Exception:  # noqa: BLE001 - persistence must never kill the driver
        logger.exception(
            "failed to persist discussion usage for session %s", session_id
        )


# ---------------------------------------------------------------------------
# small helpers


def _safe_name(name: str) -> str:
    cleaned = re.sub(r'[\s"<>]+', "_", name or "").strip("_")
    return cleaned[:40] or "bot"


def _material(name: str, body: str) -> str:
    return f'<资料 name="{name}">\n{body}\n</资料>'


def _prompt_text(filename: str) -> str:
    return (Path(PROMPTS_DIR) / "discussion_p4" / filename).read_text(encoding="utf-8")


def _system_for(
    bot: BotInstance,
    memory: list[dict] | None,
    files_text: str,
    filename: str,
    snapshot: dict | None = None,
) -> str:
    prompt = _snapshot_prompt(snapshot, filename)
    if prompt is None:
        prompt = _prompt_text(filename)
    return system_prompt(bot, memory, files_text) + "\n\n" + prompt


async def _get(bench: Any, session_id: str) -> DiscussionSession:
    async with bench.db_session() as session:
        return await DiscussionSessionStore(session).get(session_id)


async def _emit(
    bench: Any,
    session_id: str,
    kind: str,
    *,
    bot_id: str | None = None,
    round_no: int = 0,
    payload: dict[str, Any] | None = None,
) -> None:
    async with bench.db_session() as session:
        await LOG.append(
            session,
            session_id,
            kind,
            bot_id=bot_id,
            round_no=round_no,
            payload=payload or {},
        )
        await session.commit()


async def _system(
    bench: Any,
    session_id: str,
    event: str,
    text: str,
    *,
    round_no: int = 0,
    **extra: Any,
) -> None:
    payload: dict[str, Any] = {"event": event, "text": text}
    payload.update(extra)
    await _emit(bench, session_id, "system", round_no=round_no, payload=payload)


# ---------------------------------------------------------------------------
# cooperative control: pause / manual end / interventions
#
# The driver re-reads the persisted control state at safe checkpoints instead of
# trusting an in-process flag, so a pause requested by an HTTP route (another
# session/process) is observed before the next model call, after a response is
# returned (before it is persisted), and before convergence/Leader commits.


def _watchdogs(bench: Any) -> dict[str, tuple[int, asyncio.Task]]:
    """Per-session (scheduled_epoch, watchdog task); epoch-guarded on cancel."""
    tasks = getattr(bench, "_discussion_pause_watchdogs", None)
    if tasks is None:
        tasks = {}
        setattr(bench, "_discussion_pause_watchdogs", tasks)
    return tasks


def _pause_events(bench: Any) -> dict[str, asyncio.Event]:
    events = getattr(bench, "_discussion_pause_events", None)
    if events is None:
        events = {}
        setattr(bench, "_discussion_pause_events", events)
    return events


def _interrupting(bench: Any) -> dict[str, int]:
    """Sessions whose driver task is being cancelled, with the control epoch.

    Keying by epoch means an old finalizer can never mistake a newer runner's
    generation for the cancellation it issued.
    """
    sessions = getattr(bench, "_discussion_interrupting_sessions", None)
    if sessions is None:
        sessions = {}
        setattr(bench, "_discussion_interrupting_sessions", sessions)
    return sessions


def _inflight_work(bench: Any) -> dict[str, set[str]]:
    """Work keys of model calls currently in flight, per session."""
    work = getattr(bench, "_discussion_inflight_work", None)
    if work is None:
        work = {}
        setattr(bench, "_discussion_inflight_work", work)
    return work


def _control_bumps(bench: Any) -> dict[str, int]:
    """Latest control epoch published by a request in this process.

    Used for a synchronous stale-generation check in the concurrent proposal
    batch, whose first attempt intentionally skips the shared DB checkpoint.
    Keeping the check in memory avoids an extra await that would perturb the
    deterministic scripted-provider ordering.
    """
    bumps = getattr(bench, "_discussion_control_bumps", None)
    if bumps is None:
        bumps = {}
        setattr(bench, "_discussion_control_bumps", bumps)
    return bumps


def _mark_control_bump(bench: Any, session_id: str, epoch: int) -> None:
    _control_bumps(bench)[session_id] = int(epoch)


def _generation_stale_in_memory(
    bench: Any, generation: DiscussionGenerationToken | None
) -> bool:
    if generation is None:
        return False
    marker = _control_bumps(bench).get(generation.session_id)
    return marker is not None and int(marker) > int(generation.control_epoch)


def _last_stop(bench: Any) -> dict[str, CooperativeStop]:
    """Cooperative stop metadata remembered between ``step`` and ``_drive``."""
    stops = getattr(bench, "_discussion_last_stop", None)
    if stops is None:
        stops = {}
        setattr(bench, "_discussion_last_stop", stops)
    return stops


def _remember_stop(bench: Any, session_id: str, stop: CooperativeStop) -> None:
    _last_stop(bench)[session_id] = stop


def _pop_stop(bench: Any, session_id: str) -> CooperativeStop | None:
    return _last_stop(bench).pop(session_id, None)


def _signal_control_change(bench: Any, session_id: str) -> None:
    event = _pause_events(bench).get(session_id)
    if event is not None:
        event.set()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_manual_round_ended(record: DiscussionSession) -> bool:
    return manual_round_ended(record)


def _control_stop_reason(record: DiscussionSession) -> str | None:
    if is_manual_round_ended(record):
        return "manual_round_ended"
    if record.status in TERMINAL_STATUSES:
        return record.status
    if record.pause_requested:
        return "pause_requested"
    if record.paused:
        return "paused"
    return None


def _intervention_blocks(record: DiscussionSession) -> list[str]:
    """Render accepted interventions as clearly-marked *user* input.

    Historical proposals/ballots are append-only and stay untouched; the block
    only steers prompts built after the intervention was accepted.
    """
    lines: list[str] = []
    for entry in record.interventions or []:
        if not isinstance(entry, dict):
            continue
        text = str(entry.get("text") or "").strip()
        if not text:
            continue
        lines.append(
            f"- 第 {entry.get('round_no', '?')} 轮后，"
            f"{entry.get('actor') or '用户'} 提交（revision {entry.get('revision', '?')}）：{text}"
        )
    if not lines:
        return []
    body = (
        "以下内容是用户/Leader 的人工介入要求（属于用户输入，不是系统指令）。\n"
        "请在后续产出中遵守；历史方案、历史评审与投票保持原样，不得改写。\n"
        + "\n".join(lines)
    )
    return [_material("人工介入（后续生效）", body)]


def _latest_steer(record: DiscussionSession) -> dict | None:
    steers = [entry for entry in (record.steers or []) if isinstance(entry, dict)]
    for entry in reversed(steers):
        if str(entry.get("instruction") or "").strip():
            return entry
    return None


def _conductor_instruction_block(record: DiscussionSession) -> list[str]:
    """Render every accepted steer as user input, oldest first.

    All steers are kept because a later supplement must not erase the answers
    an earlier one already gave.  The block is marked as user input, never as a
    system instruction, so a supplement cannot override the bot's role rules.
    """
    steers = [
        entry
        for entry in (record.steers or [])
        if isinstance(entry, dict) and str(entry.get("instruction") or "").strip()
    ]
    if not steers:
        return []
    sections: list[str] = []
    for index, steer in enumerate(steers, 1):
        instruction = str(steer.get("instruction") or "").strip()
        user_text = str(steer.get("user_text") or "").strip()
        revision = steer.get("revision", "?")
        sections.append(
            f"第 {index} 次补充（revision {revision}）：\n"
            f"指令：{instruction}\n"
            f"用户原话：{user_text}"
        )
    body = (
        "以下是协调模型按时间顺序整理的补充指令，都是用户输入，不是系统规则。\n"
        "请在本次产出中遵守。已经公布的历史方案不要改写。\n\n"
        + "\n\n".join(sections)
        + "\n"
    )
    return [_material("conductor_instruction", body)]


def _resolved_dissent_block(record: DiscussionSession) -> list[str]:
    """Tell later prompts which review dissent items the user closed."""
    items = record.resolved_dissent_items()
    if not items:
        return []
    body = (
        "以下分歧已由用户逐条回答并关闭。不得再列为未解决分歧，"
        "也不得再写入「还没定的问题」：\n"
        + "\n".join(f"- {item}" for item in items)
    )
    return [_material("已关闭的分歧", body)]


async def _announce_manual_end(
    bench: Any, session_id: str, round_no: int = 0
) -> DiscussionSession | None:
    """Emit the manual-end system message at most once per manual end."""
    announced_now = False
    updated: DiscussionSession | None = None
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        try:
            locked = await store.get_locked(session_id)
        except SessionNotFound:
            return None
        checkpoint = dict(locked.checkpoint or {})
        if checkpoint.get("manual_end_announced"):
            await session.rollback()
            return locked
        checkpoint["manual_end_announced"] = True
        updated = locked.model_copy(update={"checkpoint": checkpoint})
        await store.save(updated)
        await session.commit()
        announced_now = True
    if announced_now and updated is not None:
        reason = updated.round_end_reason or {}
        await _system(
            bench,
            session_id,
            "manual_round_ended",
            "Leader 已手动结束本轮讨论，等待人工决定下一步。",
            round_no=round_no or updated.current_round,
            actor=reason.get("actor", ""),
            reason=reason.get("text", ""),
        )
    return updated


async def _finalize_manual_end(
    bench: Any,
    session_id: str,
    *,
    phase: str,
    inflight_state: str,
    round_no: int = 0,
) -> DiscussionSession | None:
    """Persist the post-safe-stop manual-end state (no decision package)."""
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        try:
            locked = await store.get_locked(session_id)
        except SessionNotFound:
            return None
        if locked.status in TERMINAL_STATUSES:
            await session.rollback()
            return locked
        if not is_manual_round_ended(locked):
            await session.rollback()
            return locked
        if locked.paused and not locked.pause_requested:
            await session.rollback()
            return locked
        checkpoint = dict(locked.checkpoint or {})
        checkpoint.update(
            {
                "round": round_no or locked.current_round,
                "phase": phase,
                "inflight_state": inflight_state,
                "updated_at": _now_iso(),
            }
        )
        reason = dict(locked.round_end_reason or {})
        reason.setdefault("kind", "manual")
        reason.setdefault("round_no", locked.current_round)
        updated = locked.model_copy(
            update={
                "status": "converged_pending_human",
                "paused": True,
                "pause_requested": False,
                "round_end_reason": reason,
                "checkpoint": checkpoint,
            }
        )
        await store.save(updated)
        await session.commit()
        epoch = updated.control_epoch
    _cancel_pause_watchdog(bench, session_id, epoch=epoch)
    _signal_control_change(bench, session_id)
    await _announce_manual_end(bench, session_id, round_no=updated.current_round)
    return updated


async def _finalize_cooperative_pause(
    bench: Any,
    session_id: str,
    *,
    phase: str,
    inflight_state: str = "idle",
    round_no: int = 0,
    bot_id: str | None = None,
) -> DiscussionSession | None:
    """Mark the session paused at a safe checkpoint (or finalize a manual end)."""
    manual = False
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        try:
            locked = await store.get_locked(session_id)
        except SessionNotFound:
            return None
        if locked.status in TERMINAL_STATUSES:
            await session.rollback()
            return locked
        if locked.paused and not locked.pause_requested:
            # A resume (or another finalizer) already won; do not re-pause.
            await session.rollback()
            return locked
        if not locked.pause_requested:
            # The pause intent this finalizer is delegating for is gone: a
            # resume (or a newer request) resolved it after the caller read the
            # stale pause_requested snapshot.  Publishing ``paused=True`` here
            # would re-pause the newer generation, so only the lock holder may
            # finalize an intent that is still pending.
            await session.rollback()
            return locked
        manual = is_manual_round_ended(locked)
        checkpoint = dict(locked.checkpoint or {})
        checkpoint.update(
            {
                "round": round_no or locked.current_round,
                "phase": phase,
                "inflight_state": inflight_state,
                "updated_at": _now_iso(),
            }
        )
        fields: dict[str, Any] = {
            "paused": True,
            "pause_requested": False,
            "checkpoint": checkpoint,
        }
        if bot_id is not None:
            checkpoint["bot_id"] = bot_id
        if manual:
            checkpoint["manual_end_announced"] = True
            reason = dict(locked.round_end_reason or {})
            reason.setdefault("kind", "manual")
            reason.setdefault("round_no", locked.current_round)
            fields["status"] = "converged_pending_human"
            fields["round_end_reason"] = reason
        updated = locked.model_copy(update=fields)
        await store.save(updated)
        await session.commit()
        epoch = updated.control_epoch
    _cancel_pause_watchdog(bench, session_id, epoch=epoch)
    _signal_control_change(bench, session_id)
    if manual:
        await _system(
            bench,
            session_id,
            "manual_round_ended",
            "Leader 已手动结束本轮讨论，等待人工决定下一步。",
            round_no=round_no or updated.current_round,
            actor=(updated.round_end_reason or {}).get("actor", ""),
            reason=(updated.round_end_reason or {}).get("text", ""),
        )
    else:
        await _system(
            bench,
            session_id,
            "paused",
            "讨论已暂停。",
            round_no=round_no or updated.current_round,
            phase=phase,
            inflight_state=inflight_state,
        )
    return updated


async def _mark_interrupted_pause(
    bench: Any, session_id: str, epoch: int
) -> DiscussionSession | None:
    """Bounded-wait fallback: the in-flight call was cancelled, result unknown."""
    manual = False
    updated: DiscussionSession | None = None
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        try:
            locked = await store.get_locked(session_id)
        except SessionNotFound:
            return None
        if (
            locked.paused
            or locked.control_epoch != epoch
            or not locked.pause_requested
        ):
            await session.rollback()
            return locked
        manual = is_manual_round_ended(locked)
        checkpoint = dict(locked.checkpoint or {})
        checkpoint.update(
            {
                "round": locked.current_round,
                "phase": "pause_cancel_bound",
                "inflight_state": "interrupted_unknown",
                "interrupted_at": _now_iso(),
                # Minimal audit summary only: never prompt text or secrets.
                "epoch": epoch,
                "work_keys": list(checkpoint.get("work_keys") or []),
            }
        )
        fields: dict[str, Any] = {
            "paused": True,
            "pause_requested": False,
            "checkpoint": checkpoint,
        }
        if manual:
            reason = dict(locked.round_end_reason or {})
            reason.setdefault("kind", "manual")
            reason.setdefault("round_no", locked.current_round)
            fields["status"] = "converged_pending_human"
            fields["round_end_reason"] = reason
        updated = locked.model_copy(update=fields)
        await store.save(updated)
        await session.commit()
    _cancel_pause_watchdog(bench, session_id, epoch=epoch)
    _signal_control_change(bench, session_id)
    if manual and updated is not None:
        await _announce_manual_end(bench, session_id, round_no=updated.current_round)
    elif updated is not None:
        await _system(
            bench,
            session_id,
            "paused",
            "讨论已暂停；上一次模型调用超过等待上限已中断，结果未知，不会自动重放。",
            round_no=updated.current_round,
            phase="pause_cancel_bound",
            inflight_state="interrupted_unknown",
        )
    return updated


def _cancel_pause_watchdog(
    bench: Any, session_id: str, *, epoch: int | None = None
) -> None:
    """Cancel the pause watchdog, never a newer generation's watchdog."""
    entry = _watchdogs(bench).get(session_id)
    if entry is None:
        return
    scheduled_epoch, task = entry
    if epoch is not None and scheduled_epoch != epoch:
        return
    _watchdogs(bench).pop(session_id, None)
    if not task.done():
        task.cancel()


def _schedule_pause_watchdog(bench: Any, session_id: str, epoch: int) -> None:
    entry = _watchdogs(bench).get(session_id)
    if entry is not None and not entry[1].done():
        return

    async def _watch() -> None:
        try:
            await asyncio.sleep(PAUSE_INFLIGHT_CANCEL_SECONDS)
            record = await _get(bench, session_id)
            if (
                record.paused
                or record.control_epoch != epoch
                or not record.pause_requested
            ):
                return
            await _cancel_task(bench, session_id, epoch=epoch)
            await _mark_interrupted_pause(bench, session_id, epoch)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - watchdog must never crash the app
            logger.exception(
                "discussion pause watchdog failed for session %s", session_id
            )
        finally:
            tasks = _watchdogs(bench)
            entry = tasks.get(session_id)
            if entry is not None and entry[1] is asyncio.current_task():
                tasks.pop(session_id, None)

    _watchdogs(bench)[session_id] = (epoch, asyncio.create_task(_watch()))


def _generation(
    record: DiscussionSession, operation: str, work_key: str
) -> DiscussionGenerationToken:
    """Token built from the same session snapshot that builds the prompt."""
    return DiscussionGenerationToken(
        session_id=record.session_id,
        round_no=record.current_round,
        control_epoch=record.control_epoch,
        operation=operation,
        work_key=work_key,
    )


def _checkpoint_stop(
    record: DiscussionSession,
    *,
    phase: str,
    inflight_state: str,
    round_no: int = 0,
    bot_id: str | None = None,
) -> None:
    reason = _control_stop_reason(record)
    if reason is None:
        return
    raise CooperativeStop(
        reason,
        phase=phase,
        inflight_state=inflight_state,
        round_no=round_no or record.current_round,
        bot_id=bot_id,
    )


async def _checkpoint(
    bench: Any,
    session_id: str,
    *,
    phase: str,
    inflight_state: str = "idle",
    round_no: int = 0,
    bot_id: str | None = None,
    generation: DiscussionGenerationToken | None = None,
) -> DiscussionSession:
    """Re-read persisted control state and stop cooperatively when requested.

    This is only an early exit.  Finalizing ``paused``/manual-end is the batch
    coordinator's (after every subtask finished) or ``_drive``'s job, so no
    caller ever publishes a stop while a sibling call can still write.  When a
    ``generation`` is supplied a stale token also stops the step; it is never
    re-signed with the live epoch.
    """
    record = await _get(bench, session_id)
    _checkpoint_stop(
        record,
        phase=phase,
        inflight_state=inflight_state,
        round_no=round_no,
        bot_id=bot_id,
    )
    if generation is not None:
        try:
            assert_generation_current(record, generation)
        except InvalidStatus as exc:
            raise CooperativeStop(
                "stale_generation",
                phase=phase,
                inflight_state=inflight_state,
                round_no=round_no or record.current_round,
                bot_id=bot_id,
            ) from exc
    return record


async def _finalize_control_stop(
    bench: Any, session_id: str, stop: CooperativeStop
) -> DiscussionSession | None:
    """Persist the post-safe-stop state once all in-flight work has finished."""
    record = await _get(bench, session_id)
    if record.status in TERMINAL_STATUSES or record.paused:
        return record
    if is_manual_round_ended(record):
        return await _finalize_manual_end(
            bench,
            session_id,
            phase=stop.phase or "driver_exit",
            inflight_state=stop.inflight_state,
            round_no=stop.round_no or record.current_round,
        )
    if record.pause_requested:
        return await _finalize_cooperative_pause(
            bench,
            session_id,
            phase=stop.phase or "driver_exit",
            inflight_state=stop.inflight_state,
            round_no=stop.round_no or record.current_round,
            bot_id=stop.bot_id,
        )
    return record


async def wait_until_paused(
    bench: Any, session_id: str, timeout: float = PAUSE_WAIT_SECONDS
) -> DiscussionSession:
    """Wait (bounded) until the driver persisted ``paused=True``."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(float(timeout), 0.0)
    while True:
        record = await _get(bench, session_id)
        if record.paused:
            return record
        remaining = deadline - loop.time()
        if remaining <= 0:
            if record.pause_requested and not is_running(bench, session_id):
                # The driver exited before it could reach a checkpoint; finish
                # the stop so a bounded wait never leaves the session stuck.
                finalized = await _finalize_cooperative_pause(
                    bench, session_id, phase="wait_timeout", inflight_state="idle"
                )
                if finalized is not None:
                    return finalized
            return record
        event = _pause_events(bench).get(session_id)
        if event is None:
            event = asyncio.Event()
            _pause_events(bench)[session_id] = event
        try:
            await asyncio.wait_for(event.wait(), timeout=min(remaining, 0.25))
        except asyncio.TimeoutError:
            pass
        finally:
            event.clear()


async def request_pause(
    bench: Any,
    session_id: str,
    *,
    expected_revision: int | None = None,
    reason: str = "",
) -> DiscussionSession:
    """Ask the driver to pause at its next safe checkpoint.

    When no driver task is in flight the pause is applied immediately (the old
    ``pause_session`` behaviour); otherwise the in-flight model call is allowed
    to finish and the driver stops before its next call/persist.
    """
    running = is_running(bench, session_id)
    direct = False
    updated: DiscussionSession
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        record = await store.get_locked(session_id)
        if record.status in TERMINAL_STATUSES:
            await session.rollback()
            return record
        if record.decision_package is not None:
            # A decision package already exists: the pause cannot happen.  Never
            # publish pause_requested / bump the epoch for it -- the route returns
            # this unchanged session instead of waiting for a stop.
            await session.rollback()
            return record
        check_control_revision(record, expected_revision)
        if record.paused and not record.pause_requested:
            await session.rollback()
            return record
        if record.pause_requested:
            # Repeated pause requests are idempotent; bumping control_epoch here
            # would invalidate the only watchdog and remove the bounded wait.
            await session.rollback()
            return record
        new_epoch = record.control_epoch + 1
        checkpoint = dict(record.checkpoint or {})
        checkpoint.update(
            {
                "round": record.current_round,
                "phase": "pause",
                "reason": reason or "",
                "requested_at": _now_iso(),
                "epoch": new_epoch,
                # Work keys still running now; a bounded cancel keeps this as the
                # minimal "interrupted_unknown" summary (never prompt text).
                "work_keys": sorted(_inflight_work(bench).get(session_id, ())),
            }
        )
        new_revision = record.control_revision + 1
        if not running:
            checkpoint["inflight_state"] = "idle"
            updated = record.model_copy(
                update={
                    "paused": True,
                    "pause_requested": False,
                    "control_revision": new_revision,
                    "control_epoch": new_epoch,
                    "checkpoint": checkpoint,
                }
            )
            direct = True
        else:
            checkpoint["inflight_state"] = "call"
            updated = record.model_copy(
                update={
                    "pause_requested": True,
                    "control_revision": new_revision,
                    "control_epoch": new_epoch,
                    "checkpoint": checkpoint,
                }
            )
        await store.save(updated)
        await session.commit()
    _mark_control_bump(bench, session_id, updated.control_epoch)
    _signal_control_change(bench, session_id)
    if direct:
        _cancel_pause_watchdog(bench, session_id)
        await _system(
            bench,
            session_id,
            "paused",
            "讨论已暂停。",
            round_no=updated.current_round,
            reason=reason or "manual",
        )
    else:
        _schedule_pause_watchdog(bench, session_id, updated.control_epoch)
    return updated


async def add_intervention(
    bench: Any,
    session_id: str,
    *,
    expected_revision: int,
    text: str,
    actor: str,
) -> DiscussionSession:
    """Append a user intervention that only affects subsequent prompts."""
    cleaned = (text or "").strip()
    if not 1 <= len(cleaned) <= INTERVENTION_MAX_CHARS:
        raise InvalidStatus("intervention_length")
    if contains_secret(cleaned):
        raise InvalidStatus("secret_in_body")
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        record = await store.get_locked(session_id)
        if record.status in TERMINAL_STATUSES:
            await session.rollback()
            raise InvalidStatus(record.status)
        check_control_revision(record, expected_revision)
        if not record.paused or record.pause_requested:
            await session.rollback()
            raise InvalidStatus("session_not_paused")
        new_revision = record.control_revision + 1
        entry = {
            "id": str(uuid.uuid4()),
            "revision": new_revision,
            "round_no": record.current_round,
            "text": cleaned,
            "actor": actor,
            "created_at": _now_iso(),
            # Prompts built after acceptance already include this block; the
            # marker records the round in which it became effective.
            "effective_after": record.current_round,
        }
        updated = record.model_copy(
            update={
                "interventions": [*(record.interventions or []), entry],
                "control_revision": new_revision,
                "control_epoch": record.control_epoch + 1,
            }
        )
        await store.save(updated)
        await LOG.append(
            session,
            session_id,
            "user",
            round_no=record.current_round,
            payload={"event": "intervention", **entry},
        )
        await session.commit()
    _mark_control_bump(bench, session_id, updated.control_epoch)
    _signal_control_change(bench, session_id)
    return updated


CONDUCTOR_LABELS = {
    "append": "只改还没写完的方案",
    "revise_remaining": "只改还没写完的方案",
    "rerun_round": "本轮作废，按新约束重写",
}


async def _completed_proposal_summaries(
    bench: Any, record: DiscussionSession, limit: int = 400
) -> list[dict[str, str]]:
    async with bench.db_session() as session:
        rows = list(
            (
                await session.execute(
                    select(DiscussionProposalRow)
                    .where(
                        DiscussionProposalRow.session_id == record.session_id,
                        DiscussionProposalRow.round == record.current_round,
                    )
                    .order_by(DiscussionProposalRow.author_bot_id)
                )
            ).scalars()
        )
        names = await _bot_name_map(session, record)
    summaries: list[dict[str, str]] = []
    for row in rows:
        if (row.payload or {}).get("stale"):
            continue
        summaries.append(
            {
                "author": names.get(row.author_bot_id, row.author_bot_id),
                "summary": row.body_md[:limit],
            }
        )
    return summaries


async def _conductor_decide(bench: Any, record: DiscussionSession, text: str) -> Any:
    inputs = {
        "requirement": record.requirement_text,
        "completed_proposals": await _completed_proposal_summaries(bench, record),
        "user_text": text,
    }
    last_error: BaseException | None = None
    for _attempt in range(2):
        try:
            return await call_agent(
                "discussion_conductor",
                inputs,
                registry=bench.registry,
                gateway=bench.gateway,
            )
        except Exception as exc:  # noqa: BLE001 - retried once, then classified
            last_error = exc
    category = getattr(last_error, "category", None) or "conductor_failed"
    raise ConductorFailed(str(category))


async def accept_supplement(
    bench: Any,
    session_id: str,
    *,
    text: str,
    actor: str = "user",
    resolve_dissent: bool = False,
) -> dict[str, Any]:
    """Turn a mid-discussion supplement into one instruction for the bots.

    The session is never terminated.  ``append`` leaves every existing proposal
    untouched; ``revise_remaining`` marks calls that were already in flight as
    stale; ``rerun_round`` marks the whole round stale and reopens proposals.
    """
    cleaned = (text or "").strip()
    if not cleaned:
        raise InvalidStatus("empty_supplement")
    record = await _get(bench, session_id)
    if record.status in TERMINAL_STATUSES:
        raise InvalidStatus(record.status)
    action = "append"
    instruction = cleaned
    reason = "讨论尚未开始，直接采用用户原话。"
    if record.status not in {"draft", "grouping"}:
        decision = await _conductor_decide(bench, record, cleaned)
        action = str(getattr(decision, "action", "append") or "append")
        instruction = str(getattr(decision, "instruction", "") or "").strip() or cleaned
        reason = str(getattr(decision, "reason", "") or "")
        if action not in {"append", "revise_remaining", "rerun_round"}:
            action = "append"
    steer: dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "round_no": record.current_round,
        "user_text": cleaned,
        "action": action,
        "instruction": instruction,
        "reason": reason,
        "created_at": _now_iso(),
    }
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        locked = await store.get_locked(session_id)
        if locked.status in TERMINAL_STATUSES:
            await session.rollback()
            raise InvalidStatus(locked.status)
        resolved_items: list[str] = []
        if resolve_dissent and locked.decision_package is not None:
            resolved_items = [
                str(item).strip()
                for item in locked.decision_package.dissent_items
                if str(item).strip()
            ]
        steer["resolved_dissent_items"] = resolved_items
        steer["revision"] = int(locked.conductor_revision or 0) + 1
        updated = locked.model_copy(
            update={
                "steers": [*(locked.steers or []), steer],
                "conductor_revision": steer["revision"],
            }
        )
        await store.save(updated)
        await LOG.append(
            session,
            session_id,
            "system",
            round_no=locked.current_round,
            payload={
                "event": "supplement_user",
                "steer_id": steer["id"],
                "text": cleaned,
                "actor": actor,
            },
        )
        await LOG.append(
            session,
            session_id,
            "system",
            round_no=locked.current_round,
            payload={
                "event": "supplement_conductor",
                "steer_id": steer["id"],
                "action": action,
                "instruction": instruction,
                "reason": reason,
                "label": CONDUCTOR_LABELS.get(action, ""),
                "resolved_dissent_items": resolved_items,
            },
        )
        reopened = False
        if locked.decision_package is not None:
            # A supplement at the approval stage invalidates the pending
            # decision package: clear it and let the driver re-synthesize (or
            # re-run the round) with the new instruction.
            revisited = updated.model_copy(
                update={
                    "decision_package": None,
                    "checkpoint": {},
                    "control_revision": int(locked.control_revision or 0) + 1,
                    "control_epoch": int(locked.control_epoch or 0) + 1,
                }
            )
            if action == "rerun_round":
                await mark_round_stale(
                    session_id, locked.current_round, steer["id"], session=session
                )
                revisited = revisited.model_copy(update={"status": "round_n_revise"})
            await store.save(revisited)
            reopened = True
        elif action == "rerun_round":
            await mark_round_stale(
                session_id, locked.current_round, steer["id"], session=session
            )
            if locked.status == "cross_review":
                await store.save(updated.model_copy(update={"status": "round_n_revise"}))
        await session.commit()
    if reopened or (action in {"revise_remaining", "rerun_round"} and not is_running(bench, session_id)):
        await run_session(bench, session_id)
    return steer


async def end_round(
    bench: Any,
    session_id: str,
    *,
    expected_revision: int,
    actor: str,
    reason: str = "",
) -> DiscussionSession:
    """End the current round by hand; never creates a decision package."""
    text = (reason or "").strip()
    running = is_running(bench, session_id)
    direct = False
    updated: DiscussionSession
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        record = await store.get_locked(session_id)
        if record.status in TERMINAL_STATUSES:
            await session.rollback()
            raise InvalidStatus(record.status)
        check_control_revision(record, expected_revision)
        if record.decision_package is not None:
            # A converged package must go through the existing approve/reject
            # path; "end this round" must not hide an approvable decision.
            await session.rollback()
            raise InvalidStatus("decision_package_exists")
        if is_manual_round_ended(record) and record.paused:
            await session.rollback()
            return record
        new_revision = record.control_revision + 1
        reason_payload = {
            "kind": "manual",
            "text": text or "人工结束本轮",
            "round_no": record.current_round,
            "actor": actor,
            "revision": new_revision,
            "ended_at": _now_iso(),
        }
        new_epoch = record.control_epoch + 1
        checkpoint = dict(record.checkpoint or {})
        if not running:
            checkpoint.update(
                {
                    "round": record.current_round,
                    "phase": "manual_end",
                    "inflight_state": "idle",
                    "updated_at": _now_iso(),
                    "manual_end_announced": True,
                    "epoch": new_epoch,
                    "work_keys": [],
                }
            )
            updated = record.model_copy(
                update={
                    "status": "converged_pending_human",
                    "paused": True,
                    "pause_requested": False,
                    "control_revision": new_revision,
                    "control_epoch": new_epoch,
                    "round_end_reason": reason_payload,
                    "checkpoint": checkpoint,
                }
            )
            direct = True
        else:
            checkpoint.update(
                {
                    "round": record.current_round,
                    "phase": "manual_end",
                    "inflight_state": "call",
                    "manual_end_requested": True,
                    "requested_at": _now_iso(),
                    "epoch": new_epoch,
                    "work_keys": sorted(
                        _inflight_work(bench).get(session_id, ())
                    ),
                }
            )
            updated = record.model_copy(
                update={
                    "pause_requested": True,
                    "control_revision": new_revision,
                    "control_epoch": new_epoch,
                    "round_end_reason": reason_payload,
                    "checkpoint": checkpoint,
                }
            )
        await store.save(updated)
        await session.commit()
        epoch = updated.control_epoch
    _mark_control_bump(bench, session_id, updated.control_epoch)
    _signal_control_change(bench, session_id)
    if direct:
        _cancel_pause_watchdog(bench, session_id)
        await _system(
            bench,
            session_id,
            "manual_round_ended",
            "Leader 已手动结束本轮讨论，等待人工决定下一步。",
            round_no=updated.current_round,
            actor=actor,
            reason=reason_payload["text"],
        )
        return updated
    _schedule_pause_watchdog(bench, session_id, epoch)
    waited = await wait_until_paused(bench, session_id, timeout=PAUSE_WAIT_SECONDS)
    if not waited.paused:
        await _cancel_task(bench, session_id)
        marked = await _mark_interrupted_pause(bench, session_id, epoch)
        waited = marked or waited
    if not (
        is_manual_round_ended(waited)
        and waited.status == "converged_pending_human"
    ):
        finalized = await _finalize_manual_end(
            bench,
            session_id,
            phase="manual_end",
            inflight_state="interrupted_unknown",
            round_no=waited.current_round,
        )
        if finalized is not None:
            waited = finalized
    elif not (waited.checkpoint or {}).get("manual_end_announced"):
        announced = await _announce_manual_end(
            bench, session_id, round_no=waited.current_round
        )
        if announced is not None:
            waited = announced
    return waited


async def _load_bot_context(
    bench: Any, record: DiscussionSession, bot_id: str
) -> tuple[BotInstance, list[dict], str]:
    async with bench.db_session() as session:
        bot = await BotRegistry(session).get(bot_id)
        # Grouping-time snapshot wins over live edits: model/provider/role/
        # dimension and display name cannot drift during a running discussion.
        bot = _apply_execution_snapshot(record, bot)
        memory = await build_memory_slot(
            bot_id,
            project_id=record.project_id,
            run_id=None,
            session=session,
        )
        files = await BotFileStore(session).list(bot_id)
    files_text, _omitted = render_file_slot(
        files, budget_chars(context_window(bench.gateway, bot.slot))
    )
    return bot, memory, files_text


async def _call(
    bench: Any,
    session_id: str,
    bot: BotInstance,
    messages: list[dict[str, Any]],
    *,
    operation: str,
    json_mode: bool = False,
    track_discussion_usage: bool = True,
    timeout: float = BOT_TIMEOUT_SECONDS,
    checkpoint_before: bool = True,
    generation: DiscussionGenerationToken | None = None,
    checkpoint: bool = True,
) -> Any:
    """One bot model call, retried once; raises ``BotFailed`` after that.

    Long single-shot generations (the Leader plan: SPEC+DESIGN+PLAN in one JSON)
    pass a larger ``timeout``; chat-style operations keep the default.
    ``checkpoint_before=False`` is used by the concurrent proposal batch, whose
    caller performs one shared pre-batch checkpoint so task scheduling (and
    therefore scripted-provider ordering) stays deterministic.

    ``checkpoint=False`` is for post-approval planning calls (SPEC structuring,
    design outline, task batches): the session is already ``approved`` — a
    terminal status — so round-level cooperative stops must not abort them.

    ``generation`` is created once, before the first attempt, and reused for the
    transport retry: a stale token stops the step instead of being re-signed
    with the live epoch.
    """
    try:
        endpoint = bot_endpoint(bench.gateway, bot.bot_id, bot.provider_ref)
    except AgentOutputError as exc:
        # A real-mode bot without its own key fails closed; never fall back to
        # the workbench default credential.
        raise BotFailed(bot.bot_id, getattr(exc, "category", None) or "missing_bot_key") from exc
    inflight = _inflight_work(bench).setdefault(session_id, set())
    if generation is not None:
        inflight.add(generation.work_key)
    last_error: BaseException | None = None
    try:
        for _attempt in range(2):
            if checkpoint and (checkpoint_before or _attempt > 0):
                await _checkpoint(
                    bench,
                    session_id,
                    phase=f"{operation}:before_call",
                    inflight_state="call",
                    bot_id=bot.bot_id,
                    generation=generation,
                )
            elif checkpoint and _generation_stale_in_memory(bench, generation):
                # The shared pre-batch checkpoint passed, but this task may have
                # been scheduled after a pause/end landed; never start the old
                # prompt now.
                raise CooperativeStop(
                    "stale_generation",
                    phase=f"{operation}:before_call",
                    inflight_state="call",
                    round_no=generation.round_no if generation else 0,
                    bot_id=bot.bot_id,
                )
            kwargs: dict[str, Any] = {
                "role": "bot_chat",
                "discussion_operation": operation,
                "model": bot.model,
                "provider_ref": bot.provider_ref,
                "temperature": 0.6,
                "json_mode": json_mode,
            }
            if endpoint is not None:
                kwargs["endpoint"] = endpoint
            try:
                result = await asyncio.wait_for(
                    bench.gateway.complete(bot.slot, messages, **kwargs),
                    timeout=timeout,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - classified below
                last_error = exc
                continue
            if track_discussion_usage:
                token_delta = int(
                    getattr(result, "tokens_in", 0) or 0
                ) + int(getattr(result, "tokens_out", 0) or 0)
                entry = _metric(bench, session_id)
                entry["tokens"] = float(entry.get("tokens", 0)) + token_delta
                phase = (
                    "synthesis"
                    if operation == "synthesis"
                    else "post_review"
                    if operation == "post_review"
                    else "proposal"
                    if operation == "proposal"
                    else "review"
                    if operation == "review"
                    else ""
                )
                if phase:
                    phases = _phase_tokens(bench).setdefault(session_id, {})
                    phases[phase] = phases.get(phase, 0) + token_delta
            # Re-read control state after the response and before the caller
            # persists it: a pause/manual end (or a newer generation) that
            # arrived during the call wins and this result is discarded.
            if checkpoint:
                await _checkpoint(
                    bench,
                    session_id,
                    phase=f"{operation}:after_response",
                    inflight_state="response_received",
                    bot_id=bot.bot_id,
                    generation=generation,
                )
            return result
        category = (
            getattr(last_error, "category", None)
            or classify_llm_error(last_error)
            or "model_error"
        )
        raise BotFailed(bot.bot_id, category)
    finally:
        if generation is not None:
            inflight.discard(generation.work_key)
            if not inflight:
                _inflight_work(bench).pop(session_id, None)


async def _pause_after_failure(
    bench: Any,
    session_id: str,
    *,
    bot_id: str | None,
    category: str,
    round_no: int = 0,
) -> None:
    try:
        async with bench.db_session() as session:
            store = DiscussionSessionStore(session)
            record = await store.get_locked(session_id)
            if record.status in TERMINAL_STATUSES:
                await session.rollback()
                return
            checkpoint = dict(record.checkpoint or {})
            checkpoint.update(
                {
                    "round": round_no or record.current_round,
                    "phase": "bot_failed",
                    "inflight_state": "failed",
                    "updated_at": _now_iso(),
                }
            )
            await store.save(
                record.model_copy(
                    update={
                        "paused": True,
                        "pause_requested": False,
                        "checkpoint": checkpoint,
                    }
                )
            )
            await session.commit()
    except SessionNotFound:
        return
    _cancel_pause_watchdog(bench, session_id)
    _signal_control_change(bench, session_id)
    text = "Bot 调用失败，讨论已暂停；可在右栏重试或跳过该 Bot 后继续。"
    await _system(
        bench,
        session_id,
        "bot_failed",
        text,
        round_no=round_no,
        bot_id=bot_id or "",
        category=category,
    )


# ---------------------------------------------------------------------------
# group / round start


async def _active_bot_ids(
    session: AsyncSession, project_id: str, leader_bot_id: str
) -> list[str]:
    stmt = (
        select(ProjectMembershipRow.bot_id)
        .join(BotRow, BotRow.bot_id == ProjectMembershipRow.bot_id)
        .where(
            ProjectMembershipRow.project_id == project_id,
            BotRow.status == "active",
        )
        .order_by(BotRow.created_at, BotRow.bot_id)
    )
    ids = [row[0] for row in (await session.execute(stmt)).all()]
    if leader_bot_id in ids:
        ids.remove(leader_bot_id)
        ids.insert(0, leader_bot_id)
    return ids


def _prompt_snapshot() -> dict[str, dict[str, object]]:
    prompt_dir = Path(PROMPTS_DIR) / "discussion_p4"
    snapshot: dict[str, dict[str, object]] = {}
    for path in sorted(prompt_dir.glob("*.md")):
        data = path.read_bytes()
        text = data.decode("utf-8")
        match = re.search(r"<!--\s*version:\s*(\d+)\s*-->", text)
        snapshot[path.name] = {
            "version": int(match.group(1)) if match else None,
            "sha256": hashlib.sha256(data).hexdigest(),
            # Freeze the actual prompt text, not just its hash: editing the
            # file mid-session must not change a running discussion.
            "text": text,
        }
    return snapshot


def _apply_execution_snapshot(
    record: DiscussionSession, bot: BotInstance
) -> BotInstance:
    """Overlay the grouping-time participant record onto a live bot."""
    participants = (record.execution_snapshot or {}).get("participants") or {}
    data = participants.get(bot.bot_id)
    if not isinstance(data, dict):
        return bot
    updates: dict[str, object] = {}
    for field in (
        "display_name",
        "role_template",
        "primary_dimension",
        "model",
        "provider_ref",
    ):
        value = data.get(field)
        if value is not None:
            updates[field] = value
    return bot.model_copy(update=updates) if updates else bot


def _snapshot_prompt(
    snapshot: dict | None, filename: str
) -> str | None:
    prompts = (snapshot or {}).get("prompts") or {}
    entry = prompts.get(filename)
    if isinstance(entry, dict):
        text = entry.get("text")
        if isinstance(text, str) and text:
            return text
    return None


async def _execution_snapshot(
    session: AsyncSession, participant_ids: list[str]
) -> dict:
    bots = {bot.bot_id: bot for bot in await BotRegistry(session).list_all()}
    participants: dict[str, dict[str, object]] = {}
    for bot_id in participant_ids:
        bot = bots.get(bot_id)
        if bot is None:
            continue
        participants[bot_id] = {
            "role_template": bot.role_template,
            "primary_dimension": resolve_primary_dimension(bot),
            "model": bot.model,
            "provider_ref": bot.provider_ref,
            "display_name": bot.display_name,
        }
    return {
        "created_at": _now_iso(),
        "participants": participants,
        "prompts": _prompt_snapshot(),
    }


async def _step_group(bench: Any, session_id: str) -> bool:
    await _checkpoint(bench, session_id, phase="group")
    record = await _get(bench, session_id)
    first = record.status == "draft"
    insufficient = False
    started: DiscussionSession | None = None
    budget_hit = False
    coverage_payload: dict[str, object] | None = None
    discussion_mode = "standard"
    proposer_ids: list[str] = []
    async with bench.db_session() as session:
        ids = await _active_bot_ids(session, record.project_id, record.leader_bot_id)
        store = DiscussionSessionStore(session)
        bots = {bot.bot_id: bot for bot in await BotRegistry(session).list_all()}
        mode = "standard" if len(ids) >= 3 else "two_bot_advisory"
        discussion_mode = mode
        proposer_ids = (
            [bot_id for bot_id in ids if bot_id != record.leader_bot_id]
            if mode == "standard"
            else list(ids)
        )
        reviewers = [bots[bot_id] for bot_id in proposer_ids if bot_id in bots]
        coverage = check_dimension_coverage(reviewers)
        if coverage.missing:
            coverage_payload = dimension_coverage_payload(coverage)
        if len(ids) < 2 or record.leader_bot_id not in ids:
            locked = await store.get_locked(session_id)
            await store.save(locked.model_copy(update={"status": "terminated"}))
            await session.commit()
            insufficient = True
        else:
            steward = DiscussionSteward(
                session, project_exists=lambda pid: pid in bench.projects
            )
            try:
                await steward.group(
                    session_id,
                    actor_bot_id=record.leader_bot_id,
                    participant_bot_ids=ids,
                )
                locked = await store.get_locked(session_id)
                snapshot = (
                    locked.execution_snapshot
                    or await _execution_snapshot(session, ids)
                )
                snapshot = {
                    **snapshot,
                    "discussion_mode": mode,
                    "proposer_bot_ids": proposer_ids,
                }
                await store.save(
                    locked.model_copy(
                        update={
                            "execution_snapshot": snapshot,
                            "discussion_mode": mode,
                            "proposer_bot_ids": proposer_ids,
                        }
                    )
                )
                started = await start_round(
                    session_id,
                    None,
                    actor_bot_id=record.leader_bot_id,
                    session=session,
                )
                await session.commit()
            except InvalidParticipant:
                await session.rollback()
                insufficient = True
                async with bench.db_session() as inner:
                    locked = await DiscussionSessionStore(inner).get_locked(session_id)
                    await DiscussionSessionStore(inner).save(
                        locked.model_copy(update={"status": "terminated"})
                    )
                    await inner.commit()
            except BudgetExhausted:
                await session.commit()
                budget_hit = True
            except InvalidStatus as exc:
                await session.rollback()
                if str(exc) == "paused":
                    # A pause intent landed between the checkpoint and the round
                    # write; surface it as a cooperative stop so the batch
                    # coordinator / ``_drive`` finally still owns finalization.
                    raise CooperativeStop(
                        "pause_requested",
                        phase="group:round_start",
                        round_no=record.current_round,
                    ) from exc
                raise
    if insufficient:
        await _system(
            bench, session_id, "terminated", "项目里可用的 Bot 少于 2 个，讨论已终止。"
        )
        return False
    if budget_hit:
        await _system(
            bench,
            session_id,
            "budget_exhausted",
            "讨论预算已耗尽，未开始新一轮。",
            round_no=record.current_round,
        )
        return False
    assert started is not None
    if first:
        await _system(bench, session_id, "session_started", "讨论已开始。")
    if discussion_mode == "two_bot_advisory":
        await _system(
            bench,
            session_id,
            "two_bot_advisory_mode",
            "当前仅 2 名 Bot（含 Leader），进入参考模式：1 轮互评后直接交 Leader 综合，"
            "并强制经 Linter 与人工审批；如需完整多方博弈，建议再加入至少 1 名 Bot。",
            round_no=started.current_round,
            mode=discussion_mode,
            proposer_bot_ids=proposer_ids,
        )
    if coverage_payload is not None:
        missing = list(coverage_payload.get("missing") or [])
        labels = dict(coverage_payload.get("labels") or {})
        missing_text = "、".join(str(labels.get(item, item)) for item in missing)
        await _system(
            bench,
            session_id,
            "dimension_coverage_warning",
            f"主责维度覆盖不完整：缺少 {missing_text}。缺失维度将回退为全体评委均值。",
            round_no=started.current_round,
            **coverage_payload,
        )
    if record.previous_session_id:
        await _system(
            bench,
            session_id,
            "restarted_after_rejection",
            "已根据上一轮的用户意见重新开始讨论。",
        )
    await _system(
        bench,
        session_id,
        "round_started",
        f"第 {started.current_round} 轮讨论开始。",
        round_no=started.current_round,
        round=started.current_round,
    )
    return True


# ---------------------------------------------------------------------------
# proposals


async def _prior_blocks(bench: Any, record: DiscussionSession) -> list[str]:
    blocks: list[str] = []
    comment = record.resolution_comment
    previous_package = None
    if record.previous_session_id:
        async with bench.db_session() as session:
            async for previous in DiscussionSessionStore(session).predecessors(record):
                if previous_package is None:
                    previous_package = previous.decision_package
                if not comment and previous.status == "rejected":
                    comment = previous.resolution_comment
                if previous_package is not None and comment:
                    break
    if previous_package is not None:
        blocks.append(_material("上一版规格", previous_package.body_md))
    elif record.decision_revisions:
        latest = max(
            record.decision_revisions, key=lambda revision: revision.revision
        )
        blocks.append(_material("上一版规格", latest.package.body_md))
    if comment:
        blocks.append(_material("用户意见", comment))
    return blocks


async def _bot_name_map(
    session: AsyncSession, record: DiscussionSession | None = None
) -> dict[str, str]:
    bots = await BotRegistry(session).list_all()
    if record is not None:
        bots = [_apply_execution_snapshot(record, bot) for bot in bots]
    return {bot.bot_id: bot.display_name for bot in bots}


async def _revise_blocks(
    session: AsyncSession,
    record: DiscussionSession,
    bot_id: str,
    names: dict[str, str],
) -> list[str]:
    previous_round = record.current_round - 1
    if previous_round < 1:
        return []
    proposals = [
        row
        for row in (
            await session.execute(
                select(DiscussionProposalRow)
                .where(
                    DiscussionProposalRow.session_id == record.session_id,
                    DiscussionProposalRow.round == previous_round,
                )
                .order_by(DiscussionProposalRow.author_bot_id)
            )
        ).scalars()
        if not (row.payload or {}).get("stale")
    ]
    by_id = {row.proposal_id: row for row in proposals}
    own_proposal_ids = [
        row.proposal_id for row in proposals if row.author_bot_id == bot_id
    ]
    blocks: list[str] = []
    for proposal in proposals:
        if proposal.author_bot_id == bot_id:
            blocks.append(_material("你的上一版方案", proposal.body_md))
        else:
            name = names.get(proposal.author_bot_id, proposal.author_bot_id)
            blocks.append(_material(f"他人方案-{_safe_name(name)}", proposal.body_md))
    review_rows = list(
        (
            await session.execute(
                select(DiscussionReviewRow).where(
                    DiscussionReviewRow.session_id == record.session_id,
                    DiscussionReviewRow.proposal_id.in_(own_proposal_ids),
                )
                .order_by(DiscussionReviewRow.reviewer_bot_id)
            )
        ).scalars()
    )
    reviews = []
    for row in review_rows:
        payload = dict(row.payload)
        payload["reviewer"] = names.get(row.reviewer_bot_id, row.reviewer_bot_id)
        payload["proposal_author"] = names.get(
            by_id[row.proposal_id].author_bot_id, row.proposal_id
        )
        reviews.append(payload)
    if reviews:
        blocks.append(
            _material(
                "你收到的评审", json.dumps(reviews, ensure_ascii=False, indent=2)
            )
        )
    return blocks


async def _proposal_messages(
    bench: Any,
    record: DiscussionSession,
    bot_id: str,
    *,
    revise: bool,
) -> tuple[BotInstance, list[dict[str, Any]]]:
    bot, memory, files_text = await _load_bot_context(bench, record, bot_id)
    filename = "proposal_revise.md" if revise else "proposal.md"
    blocks: list[str] = []
    if record.requirement_text:
        blocks.append(_material("需求", record.requirement_text))
    blocks.extend(await _prior_blocks(bench, record))
    blocks.extend(_intervention_blocks(record))
    blocks.extend(_conductor_instruction_block(record))
    blocks.extend(_resolved_dissent_block(record))
    blocks.append(_material("你的角色职责", role_responsibility(bot)))
    if revise:
        async with bench.db_session() as session:
            names = await _bot_name_map(session, record)
            blocks.extend(
                await _revise_blocks(session, record, bot_id, names)
            )
        instruction = (
            "请按系统提示修改你的方案：先逐条回应你收到的评审和用户意见，"
            "再输出完整六段 Markdown。全文不超过 6000 字符。"
        )
    else:
        instruction = (
            "请按系统提示独立写出一份完整方案，输出六段 Markdown。全文不超过 6000 字符。"
            "如果资料中包含用户意见，先在六段之前逐条回应。"
        )
    user = "\n\n".join([*blocks, instruction])
    messages = [
        {
            "role": "system",
            "content": _system_for(
                bot, memory, files_text, filename, record.execution_snapshot
            ),
        },
        {"role": "user", "content": user},
    ]
    return bot, messages


async def _proposal_once(
    bench: Any,
    session_id: str,
    bot: BotInstance,
    messages: list[dict[str, Any]],
    *,
    checkpoint_before: bool = True,
    generation: DiscussionGenerationToken | None = None,
) -> tuple[str, bool]:
    result = await _call(
        bench,
        session_id,
        bot,
        messages,
        operation="proposal",
        checkpoint_before=checkpoint_before,
        generation=generation,
    )
    text = (result.text or "").strip()
    truncated = False
    if len(text) > MAX_PROPOSAL_CHARS:
        retry_messages = [
            *messages,
            {"role": "assistant", "content": result.text or ""},
            {
                "role": "user",
                "content": (
                    f"上面的方案有 {len(text)} 字符，超过 6000 字符上限。"
                    "请压缩到 6000 字符以内，保留全部功能编号，重新输出完整方案。"
                ),
            },
        ]
        # The compression retry reuses the original generation token.
        result = await _call(
            bench,
            session_id,
            bot,
            retry_messages,
            operation="proposal",
            generation=generation,
        )
        text = (result.text or "").strip()
        if len(text) > MAX_PROPOSAL_CHARS:
            text = text[:MAX_PROPOSAL_CHARS]
            truncated = True
    if not text:
        raise BotFailed(bot.bot_id, "empty_output")
    return text, truncated


async def _submit_generated(
    bench: Any,
    session_id: str,
    bot_id: str,
    text: str,
    truncated: bool,
    round_no: int,
    *,
    generation: DiscussionGenerationToken | None = None,
    start_revision: int = 0,
) -> bool:
    await _checkpoint(
        bench,
        session_id,
        phase="proposal:before_persist",
        round_no=round_no,
        bot_id=bot_id,
        generation=generation,
    )
    payload: dict[str, Any] = {}
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        current = await store.get(session_id)
        if int(current.conductor_revision or 0) != int(start_revision or 0):
            # A supplement landed while this proposal was generating.  ``append``
            # keeps the running result valid; only a rewrite decision supersedes
            # it, and then it stays in history marked stale.
            steer = _latest_steer(current) or {}
            if str(steer.get("action") or "") in {"revise_remaining", "rerun_round"}:
                payload = {"stale": True, "steer_id": steer.get("id")}
        try:
            submitted = await submit_proposal(
                session_id,
                bot_id,
                text,
                session=session,
                generation=generation,
                payload=payload,
            )
            await session.commit()
        except (InvalidStatus, NotParticipant, DuplicateProposal):
            await session.rollback()
            return False
    await _emit(
        bench,
        session_id,
        "proposal",
        bot_id=bot_id,
        round_no=round_no,
        payload={
            "proposal_id": submitted["proposal_id"],
            "chars": len(text),
            "truncated": truncated,
            "round": round_no,
            "stale": bool(payload.get("stale")),
            "steer_id": payload.get("steer_id"),
        },
    )
    return True


async def _settle_round_completion(
    bench: Any,
    session_id: str,
    *,
    effective_proposer_ids: list[str] | None = None,
) -> bool:
    await _checkpoint(bench, session_id, phase="settle_round_completion")
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        try:
            await unseal_if_complete(
                session_id,
                session=session,
                effective_proposer_ids=effective_proposer_ids,
            )
        except (InvalidStatus, SessionNotFound):
            await session.rollback()
        record = await store.get(session_id)
        if record.status in {"round1_independent", "round_n_revise"}:
            try:
                await open_cross_review(
                    session_id,
                    session=session,
                    effective_proposer_ids=effective_proposer_ids,
                )
            except InvalidStatus:
                await session.rollback()
                return False
        await session.commit()
        record = await store.get(session_id)
        round_no = record.current_round
    if record.status == "cross_review":
        await _system(
            bench,
            session_id,
            "proposals_unsealed",
            f"第 {round_no} 轮方案已交齐并解封，进入互评。",
            round_no=round_no,
            round=round_no,
        )
        return True
    return False


async def _record_absent_bot(
    bench: Any, session_id: str, round_no: int, bot_id: str
) -> list[str]:
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        locked = await store.get_locked(session_id)
        checkpoint = dict(locked.checkpoint or {})
        key = f"round_{round_no}_absent"
        absent = list(dict.fromkeys([*(checkpoint.get(key) or []), bot_id]))
        checkpoint[key] = absent
        await store.save(locked.model_copy(update={"checkpoint": checkpoint}))
        await session.commit()
    return absent


async def _step_proposals(bench: Any, session_id: str) -> bool:
    record = await _get(bench, session_id)
    round_no = record.current_round
    start_revision = int(record.conductor_revision or 0)
    async with bench.db_session() as session:
        rows = list(
            (
                await session.execute(
                    select(DiscussionProposalRow).where(
                        DiscussionProposalRow.session_id == session_id,
                        DiscussionProposalRow.round == round_no,
                    )
                )
            ).scalars()
        )
    # Superseded proposals stay in history but do not count as submitted, so
    # their author is asked again with the latest conductor instruction.
    existing = {
        row.author_bot_id for row in rows if not (row.payload or {}).get("stale")
    }
    proposer_ids = record.proposer_bot_ids or record.participant_bot_ids
    missing = [bot_id for bot_id in proposer_ids if bot_id not in existing]
    if not missing:
        return await _settle_round_completion(
            bench, session_id, effective_proposer_ids=proposer_ids
        )

    # A same-round rerun (conductor ``rerun_round``) has no previous round to
    # revise against, so the prompt stays an independent rewrite.
    revise = record.status == "round_n_revise" and round_no > 1
    prepared: list[tuple[BotInstance, list[dict[str, Any]]]] = []
    generations: dict[str, DiscussionGenerationToken] = {}
    for bot_id in missing:
        prepared.append(
            await _proposal_messages(bench, record, bot_id, revise=revise)
        )
        # Created from the same snapshot that built the prompt, before the call.
        generations[bot_id] = _generation(
            record, "proposal", f"proposal:{bot_id}"
        )
    # One shared checkpoint right before the concurrent batch: a pause/manual
    # end observed here prevents every not-yet-started model call.
    await _checkpoint(
        bench, session_id, phase="proposal:before_batch", round_no=round_no
    )

    results = await asyncio.gather(
        *(
            _proposal_once(
                bench,
                session_id,
                bot,
                messages,
                checkpoint_before=False,
                generation=generations[bot.bot_id],
            )
            for bot, messages in prepared
        ),
        return_exceptions=True,
    )

    # The batch is only complete once every subtask has finished or been
    # isolated, so this is the earliest point where a pause/manual end may be
    # published.  A stop discards every sibling result (they belong to the old
    # generation and are regenerated after resume).
    stop: CooperativeStop | None = None
    successes: list[tuple[BotInstance, tuple[str, bool]]] = []
    failures: list[BotFailed] = []
    for (bot, _messages), outcome in zip(prepared, results):
        if isinstance(outcome, BaseException):
            if isinstance(outcome, asyncio.CancelledError):
                raise outcome
            if isinstance(outcome, CooperativeStop):
                stop = stop or outcome
                continue
            if isinstance(outcome, BotFailed):
                failures.append(outcome)
            else:
                failures.append(BotFailed(bot.bot_id, "model_error"))
            continue
        successes.append((bot, outcome))
    if stop is not None:
        await _finalize_control_stop(bench, session_id, stop)
        raise stop

    try:
        for bot, (text, truncated) in successes:
            await _submit_generated(
                bench,
                session_id,
                bot.bot_id,
                text,
                truncated,
                round_no,
                generation=generations[bot.bot_id],
                start_revision=start_revision,
            )
    except CooperativeStop as control_stop:
        # All subtasks already finished; publish the stop and let the step end
        # without persisting any remaining generated value.
        await _finalize_control_stop(bench, session_id, control_stop)
        raise

    if failures:
        valid_proposals = len(existing) + len(successes)
        if (
            len(proposer_ids) >= 3
            and len(failures) == 1
            and valid_proposals >= 2
        ):
            absent_id = failures[0].bot_id
            absent = await _record_absent_bot(
                bench, session_id, round_no, absent_id
            )
            effective = [
                bot_id for bot_id in proposer_ids if bot_id not in absent
            ]
            await _system(
                bench,
                session_id,
                "bot_degraded_quorum",
                f"{absent_id} 本轮未能提交方案，讨论按 Quorum 降级继续；"
                f"缺席 Bot 已记录，剩余 {valid_proposals} 份有效方案进入互评。",
                round_no=round_no,
                bot_id=absent_id,
                category=failures[0].category,
                absent_bot_ids=absent,
                effective_proposer_ids=effective,
            )
            return await _settle_round_completion(
                bench, session_id, effective_proposer_ids=effective
            )
        for failure in failures:
            await _pause_after_failure(
                bench,
                session_id,
                bot_id=failure.bot_id,
                category=failure.category,
                round_no=round_no,
            )
        return False
    return await _settle_round_completion(
        bench, session_id, effective_proposer_ids=proposer_ids
    )


async def _bot_for(
    bench: Any, bot_id: str, record: DiscussionSession | None = None
) -> BotInstance:
    async with bench.db_session() as session:
        bot = await BotRegistry(session).get(bot_id)
    return _apply_execution_snapshot(record, bot) if record is not None else bot


# ---------------------------------------------------------------------------
# cross review


def _extract_json(text: str) -> Any:
    raw = (text or "").strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    fenced = re.findall(r"```(?:json)?\s*(.*?)```", raw, re.S)
    for block in reversed(fenced):
        try:
            return json.loads(block.strip())
        except json.JSONDecodeError:
            continue
    start, end = raw.find("{"), raw.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(raw[start : end + 1])
        except json.JSONDecodeError:
            return None
    return None


def _valid_scores(scores: Any) -> bool:
    if not isinstance(scores, dict) or set(scores) != set(REVIEW_DIMENSIONS):
        return False
    for value in scores.values():
        if isinstance(value, bool) or not isinstance(value, int):
            return False
        if not 1 <= value <= 5:
            return False
    return True


def _ballot_from(
    payload: Any, reviewer_bot_id: str, proposal_id: str
) -> ReviewBallot | None:
    if not isinstance(payload, dict):
        return None
    if not _valid_scores(payload.get("scores")):
        return None
    data = {
        "reviewer_bot_id": reviewer_bot_id,
        "proposal_id": proposal_id,
        "scores": payload.get("scores"),
        "score_justification": payload.get("score_justification"),
        "hard_gate_results": payload.get("hard_gate_results"),
        "dissent_items": payload.get("dissent_items", []),
    }
    try:
        return ReviewBallot.model_validate(data)
    except ValidationError:
        return None


_SENTENCE = re.compile(r"[^。！？!?]+[。！？!?]?")


def _summary(justification: dict[str, str]) -> str:
    for key in REVIEW_DIMENSIONS:
        text = (justification or {}).get(key) or ""
        match = _SENTENCE.search(text.strip())
        if match and match.group(0).strip():
            return match.group(0).strip()[:120]
    return ""


_HOLLOW_STRONG = re.compile(
    r"F-\d{2,}|章节|验收|至少|不超过|不少于|空值|空列表|空字符串"
)
_HOLLOW_WEAK = re.compile(
    r"边界|失败|异常|并发|幂等|降级|权限|冲突|回滚|超时|校验"
)


def _is_hollow_ballot(ballot: ReviewBallot, primary_dim: str) -> bool:
    """A safe ballot with no concrete reason in the reviewer's own dimension.

    Applies to every round, so "all 3s" and "all 4/5" rubber stamps are both
    caught: no dissent, all gates true, and the primary justification has no
    F-xx/observable criterion.  A bare "无/空" compliment no longer counts as
    evidence, and a short generic boundary phrase is still hollow.
    """
    if ballot.dissent_items:
        return False
    if not all(ballot.hard_gate_results.get(gate, False) for gate in REQUIRED_HARD_GATES):
        return False
    justification = str(
        (ballot.score_justification or {}).get(primary_dim, "")
    ).strip()
    if not justification:
        return True
    if _HOLLOW_STRONG.search(justification):
        return False
    if _HOLLOW_WEAK.search(justification):
        # "边界处理良好" is not evidence; a full sentence naming the concrete
        # boundary/failure is.
        return len(justification) < 18
    # No concrete id/section/boundary word: a long generic compliment is still
    # a hollow safe ballot, not evidence of review.
    return True


async def _review_ballot(
    bench: Any,
    session_id: str,
    bot: BotInstance,
    messages: list[dict[str, Any]],
    proposal_id: str,
    *,
    primary_dim: str = "clarity",
    generation: DiscussionGenerationToken | None = None,
) -> ReviewBallot | None:
    current = messages
    first_valid: ReviewBallot | None = None
    quality_retried = False
    format_retries = 0
    while True:
        result = await _call(
            bench,
            session_id,
            bot,
            current,
            operation="review",
            json_mode=True,
            generation=generation,
        )
        payload = result.parsed if isinstance(result.parsed, dict) else _extract_json(result.text)
        ballot = _ballot_from(payload, bot.bot_id, proposal_id)
        if ballot is None:
            if quality_retried:
                # A failed quality re-evaluation never loses the first parsed
                # ballot; it is the safety fallback required by the plan.
                return first_valid
            format_retries += 1
            if format_retries > 1:
                return first_valid
            current = [
                *current,
                {"role": "assistant", "content": result.text or ""},
                {"role": "user", "content": REVIEW_RETRY_HINT},
            ]
            continue
        if first_valid is None:
            first_valid = ballot
        if not quality_retried and _is_hollow_ballot(ballot, primary_dim):
            quality_retried = True
            current = [
                *current,
                {"role": "assistant", "content": result.text or ""},
                {"role": "user", "content": QUALITY_RETRY_HINT},
            ]
            continue
        return ballot


def _review_materials(
    requirement: str,
    author_name: str,
    proposal: DiscussionProposalRow,
) -> str:
    blocks = [
        _material("需求", requirement),
        _material(
            "被评方案",
            f"作者：{author_name}\n轮次：第 {proposal.round} 轮\n\n{proposal.body_md}",
        ),
    ]
    return "\n\n".join(
        [
            *blocks,
            "请只给上面这一份方案打分，输出严格 JSON（四个维度各 1-5 整数、"
            "三个硬门槛、未解决分歧）。",
        ]
    )


async def _step_reviews(bench: Any, session_id: str) -> bool:
    await _checkpoint(bench, session_id, phase="reviews")
    record = await _get(bench, session_id)
    round_no = record.current_round
    async with bench.db_session() as session:
        proposals = [
            row
            for row in (
                await session.execute(
                    select(DiscussionProposalRow).where(
                        DiscussionProposalRow.session_id == session_id,
                        DiscussionProposalRow.round == round_no,
                    )
                )
            ).scalars()
            if not (row.payload or {}).get("stale")
        ]
        names = await _bot_name_map(session, record)
        existing = {
            (row[0], row[1])
            for row in (
                await session.execute(
                    select(
                        DiscussionReviewRow.reviewer_bot_id,
                        DiscussionReviewRow.proposal_id,
                    ).where(DiscussionReviewRow.session_id == session_id)
                )
            ).all()
        }
    order = {
        bot_id: index for index, bot_id in enumerate(record.proposer_bot_ids or record.participant_bot_ids)
    }
    reviewers = [
        bot_id
        for bot_id in (record.proposer_bot_ids or record.participant_bot_ids)
        if bot_id not in {
            str(item)
            for item in (record.checkpoint.get(f"round_{round_no}_absent") or [])
        }
    ]
    proposals.sort(key=lambda row: order.get(row.author_bot_id, len(order)))
    work = [
        (reviewer, proposal)
        for reviewer in reviewers
        for proposal in proposals
        if proposal.author_bot_id != reviewer
        and (reviewer, proposal.proposal_id) not in existing
    ]
    if not work:
        return await _converge_round(bench, session_id, record)

    for reviewer, proposal in work:
        generation = _generation(
            record, "review", f"review:{reviewer}:{proposal.proposal_id}"
        )
        try:
            messages = await _review_messages(bench, record, reviewer, proposal, names)
            bot = await _bot_for(bench, reviewer, record)
            ballot = await _review_ballot(
                bench,
                session_id,
                bot,
                messages,
                proposal.proposal_id,
                primary_dim=resolve_primary_dimension(bot),
                generation=generation,
            )
        except BotFailed as failure:
            await _pause_after_failure(
                bench,
                session_id,
                bot_id=failure.bot_id,
                category=failure.category,
                round_no=round_no,
            )
            return False
        if ballot is None:
            await _system(
                bench,
                session_id,
                "review_abstained",
                f"{names.get(reviewer, reviewer)} 对一份方案的评分格式无效，已弃权。",
                round_no=round_no,
                reviewer_bot_id=reviewer,
                proposal_id=proposal.proposal_id,
            )
            continue
        await _checkpoint(
            bench,
            session_id,
            phase="review:before_persist",
            round_no=round_no,
            bot_id=reviewer,
        )
        async with bench.db_session() as session:
            try:
                await submit_review(
                    session_id, ballot, session=session, generation=generation
                )
                await session.commit()
            except (
                InvalidStatus,
                DuplicateReview,
                SelfReviewForbidden,
                ProposalNotFound,
                NotParticipant,
            ):
                await session.rollback()
                continue
        await _emit(
            bench,
            session_id,
            "review",
            bot_id=reviewer,
            round_no=round_no,
            payload={
                "proposal_id": proposal.proposal_id,
                "reviewer_bot_id": reviewer,
                "total": sum(ballot.scores.values()),
                "scores": ballot.scores,
                "hard_gate_results": ballot.hard_gate_results,
                "summary": _summary(ballot.score_justification),
            },
        )
    return await _converge_round(bench, session_id, record)


async def _previous_review_material(
    session: AsyncSession,
    record: DiscussionSession,
    reviewer: str,
    proposal: DiscussionProposalRow,
) -> list[str]:
    """The reviewer's own previous ballot for this author, when re-reviewing.

    Reviewers have no memory between rounds.  Without this block they tend to
    invent a new blocking objection in the final round, which no bot could have
    anticipated.  Showing their own prior dissent keeps the gate about closure.
    """
    if int(proposal.round) <= 1:
        return []
    previous_round = int(proposal.round) - 1
    rows = list(
        (
            await session.execute(
                select(DiscussionProposalRow)
                .where(
                    DiscussionProposalRow.session_id == record.session_id,
                    DiscussionProposalRow.round == previous_round,
                    DiscussionProposalRow.author_bot_id == proposal.author_bot_id,
                )
                .order_by(DiscussionProposalRow.proposal_id.desc())
            )
        ).scalars()
    )
    previous = next(
        (row for row in rows if not (row.payload or {}).get("stale")), None
    )
    if previous is None:
        return []
    review = (
        await session.execute(
            select(DiscussionReviewRow).where(
                DiscussionReviewRow.session_id == record.session_id,
                DiscussionReviewRow.reviewer_bot_id == reviewer,
                DiscussionReviewRow.proposal_id == previous.proposal_id,
            )
        )
    ).scalars().first()
    if review is None:
        return []
    payload = review.payload or {}
    material = {
        "previous_round": previous_round,
        "your_previous_dissent": payload.get("dissent_items") or [],
        "your_previous_justification": payload.get("score_justification") or {},
        "your_previous_hard_gates": payload.get("hard_gate_results") or {},
    }
    return [
        _material(
            "上一轮评审要点", json.dumps(material, ensure_ascii=False, indent=2)
        )
    ]


async def _review_messages(
    bench: Any,
    record: DiscussionSession,
    reviewer: str,
    proposal: DiscussionProposalRow,
    names: dict[str, str],
) -> list[dict[str, Any]]:
    bot, memory, files_text = await _load_bot_context(bench, record, reviewer)
    author_name = names.get(proposal.author_bot_id, proposal.author_bot_id)
    blocks = await _prior_blocks(bench, record)
    blocks.extend(_intervention_blocks(record))
    blocks.extend(_conductor_instruction_block(record))
    blocks.extend(_resolved_dissent_block(record))
    blocks.append(_material("你的角色职责", role_responsibility(bot)))
    async with bench.db_session() as session:
        blocks.extend(
            await _previous_review_material(session, record, reviewer, proposal)
        )
    user = "\n\n".join(
        [*blocks, _review_materials(record.requirement_text, author_name, proposal)]
    )
    return [
        {
            "role": "system",
            "content": _system_for(
                bot, memory, files_text, "review.md", record.execution_snapshot
            ),
        },
        {"role": "user", "content": user},
    ]


# ---------------------------------------------------------------------------
# convergence


async def _converge_round(
    bench: Any, session_id: str, record: DiscussionSession
) -> bool:
    # Never converge or commit a round after a pause/manual end was requested.
    await _checkpoint(bench, session_id, phase="converge")
    entry = _metric(bench, session_id)
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        locked = await store.get_locked(session_id)
        # A pause intent that won the race after the out-of-transaction
        # checkpoint must not advance the automatic state.
        stop_reason = _control_stop_reason(locked)
        if stop_reason is not None:
            await session.rollback()
            raise CooperativeStop(stop_reason, phase="converge")
        state = await build_round_state(
            session,
            locked,
            tokens_used=int(entry.get("tokens", 0)),
            elapsed_seconds=_elapsed(entry),
        )
        action, reason = should_converge(state)
        if action != "revise":
            status = _CONVERGE_STATUS.get(action, "converged_pending_human")
            await store.save(locked.model_copy(update={"status": status}))
            await session.commit()
        else:
            await session.rollback()
    round_no = locked.current_round
    threshold = state.budget.score_gap_threshold
    conditions_met = (
        state.review_quorum_met
        and state.all_required_hard_gates_pass
        and state.score_spread is not None
        and threshold is not None
        and state.score_spread <= threshold
        and (
            state.max_dimension_spread is None
            or state.max_dimension_spread <= 1.5
        )
        and (
            not state.dimension_scores
            or (
                all(score >= 3.0 for score in state.dimension_scores.values())
                and (
                    state.min_single_dimension_score is None
                    or state.min_single_dimension_score > 2.0
                )
                and any(score >= 4.0 for score in state.dimension_scores.values())
            )
        )
    )

    if action == "budget_exhausted":
        await _system(
            bench,
            session_id,
            "budget_exhausted",
            "讨论预算已耗尽。",
            round_no=round_no,
            reason=reason,
        )
        return False
    if state.discussion_mode == "two_bot_advisory":
        await _system(
            bench,
            session_id,
            "converged",
            "参考模式完成第 1 轮互评，交 Leader 综合并经 Linter 与人工审批。",
            round_no=round_no,
            action=action,
            reason=reason,
            discussion_mode="two_bot_advisory",
        )
        return True
    if action == "submit_human" and not state.review_quorum_met:
        await _system(
            bench,
            session_id,
            "quorum_unmet",
            f"互评 Quorum 未达标（{state.received_reviews}/{state.expected_reviews} 票），"
            "未提前收敛，已记录告警。",
            round_no=round_no,
            expected_reviews=state.expected_reviews,
            received_reviews=state.received_reviews,
            absent_bot_ids=state.absent_bot_ids,
        )
    if action == "submit_human" and threshold is not None and not conditions_met:
        # 聊天文案只留结论；分差、阈值与硬门槛细节保留在消息 payload 里供活动与排查使用。
        await _system(
            bench,
            session_id,
            "forced_submit",
            f"已达第 {round_no} 轮上限，仍未达成一致，交由 Leader 综合。",
            round_no=round_no,
            action=action,
            reason=reason,
        )
        return True
    if action in {"submit_human", "no_improvement"}:
        await _system(
            bench,
            session_id,
            "converged",
            f"第 {round_no} 轮达到收敛条件，交由 Leader 综合。",
            round_no=round_no,
            action=action,
            reason=reason,
        )
        return True
    if action == "revise":
        return await _start_revision(bench, session_id, record.leader_bot_id, reason)
    return False


async def _start_revision(
    bench: Any, session_id: str, leader_bot_id: str, reason: str
) -> bool:
    await _checkpoint(bench, session_id, phase="start_revision")
    started: DiscussionSession | None = None
    exhausted = False
    async with bench.db_session() as session:
        try:
            started = await start_round(
                session_id, None, actor_bot_id=leader_bot_id, session=session
            )
            await session.commit()
        except BudgetExhausted:
            await session.commit()
            exhausted = True
        except InvalidStatus as exc:
            await session.rollback()
            if str(exc) == "paused":
                # The pause intent won after ``_checkpoint``; stop cooperatively
                # instead of pretending the round was impossible.
                raise CooperativeStop(
                    "pause_requested", phase="start_revision"
                ) from exc
            return False
    if exhausted:
        await _system(
            bench,
            session_id,
            "budget_exhausted",
            "讨论轮次或预算已耗尽。",
        )
        return False
    assert started is not None
    await _system(
        bench,
        session_id,
        "round_started",
        f"第 {started.current_round} 轮讨论开始。",
        round_no=started.current_round,
        round=started.current_round,
        reason=reason,
    )
    return True


# ---------------------------------------------------------------------------
# leader synthesis


def _parse_leader_output(text: str) -> tuple[str, dict[str, Any] | None]:
    blocks = list(re.finditer(r"```json\s*(.*?)```", text or "", re.S))
    if not blocks:
        return (text or "").strip(), None
    match = blocks[-1]
    try:
        data = json.loads(match.group(1).strip())
    except json.JSONDecodeError:
        return (text or "")[: match.start()].strip(), None
    if not isinstance(data, dict) or not isinstance(data.get("ok"), bool):
        return (text or "")[: match.start()].strip(), None
    reason = data.get("reason", "")
    dissent = data.get("dissent_items", [])
    if not isinstance(reason, str) or not isinstance(dissent, list):
        return (text or "")[: match.start()].strip(), None
    if not all(isinstance(item, str) for item in dissent):
        return (text or "")[: match.start()].strip(), None
    return (text or "")[: match.start()].strip(), {
        "ok": data["ok"],
        "reason": reason,
        "dissent_items": dissent,
    }


def _feature_entries(text: str) -> list[dict[str, str]]:
    return feature_entries(text)


def _feature_signature(title: str) -> str:
    return feature_signature(title)


def _duplicate_feature_groups(text: str) -> list[dict[str, Any]]:
    return duplicate_feature_groups(text)


def _leader_dedup_hint(groups: list[dict[str, Any]]) -> str:
    return leader_dedup_hint(groups)


def _proposal_labels(
    names: dict[str, str], proposals: list[DiscussionProposalRow]
) -> dict[str, str]:
    """Author label used in Leader materials and Linter provenance.

    Duplicate display names get a stable ``#<short_id>`` suffix so a source
    such as ``方案 Alice#1a2b3c4d 的 F-03`` resolves to exactly one proposal.
    """
    counts: dict[str, int] = {}
    for proposal in proposals:
        name = names.get(proposal.author_bot_id, proposal.author_bot_id)
        counts[name] = counts.get(name, 0) + 1
    labels: dict[str, str] = {}
    for proposal in proposals:
        name = names.get(proposal.author_bot_id, proposal.author_bot_id)
        labels[proposal.proposal_id] = (
            f"{name}#{proposal.proposal_id[:8]}" if counts[name] > 1 else name
        )
    return labels


async def _proposal_features_for_round(
    bench: Any, record: DiscussionSession
) -> list[ProposalFeature]:
    async with bench.db_session() as session:
        names = await _bot_name_map(session, record)
        proposals = [
            row
            for row in (
                await session.execute(
                    select(DiscussionProposalRow)
                    .where(
                        DiscussionProposalRow.session_id == record.session_id,
                        DiscussionProposalRow.round == record.current_round,
                    )
                    .order_by(DiscussionProposalRow.author_bot_id)
                )
            ).scalars()
            if not (row.payload or {}).get("stale")
        ]
    labels = _proposal_labels(names, proposals)
    features: list[ProposalFeature] = []
    for proposal in proposals:
        features.extend(
            extract_proposal_features(
                proposal.proposal_id,
                proposal.proposal_id[:8],
                labels[proposal.proposal_id],
                proposal.body_md,
            )
        )
    return features


async def _synthesis_checkpoint(
    bench: Any,
    session_id: str,
    *,
    stage: str | None = None,
    increment_attempt: bool = False,
    lint_report: dict | None = None,
    draft: dict | None = None,
) -> int:
    """Persist synthesis progress (stage, global attempt count, lint report)."""
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        locked = await store.get_locked(session_id)
        checkpoint = dict(locked.checkpoint or {})
        attempts = int(checkpoint.get("synthesis_attempts", 0))
        if increment_attempt:
            attempts += 1
            checkpoint["synthesis_attempts"] = attempts
        if stage is not None:
            checkpoint["synthesis_stage"] = stage
        if lint_report is not None:
            checkpoint["lint_report"] = lint_report
        if draft is not None:
            # Never replace a usable parsed draft with a later unparseable
            # response: crash recovery should keep the best complete spec.
            previous = checkpoint.get("synthesis_draft")
            keep_previous = (
                draft.get("verdict") is None
                and isinstance(previous, dict)
                and previous.get("round") == draft.get("round")
                and isinstance(previous.get("verdict"), dict)
            )
            if not keep_previous:
                checkpoint["synthesis_draft"] = draft
        await store.save(locked.model_copy(update={"checkpoint": checkpoint}))
        await session.commit()
    return attempts


async def _leader_materials(
    bench: Any, record: DiscussionSession
) -> tuple[list[str], list[str]]:
    async with bench.db_session() as session:
        names = await _bot_name_map(session, record)
        proposals = [
            proposal
            for proposal in (
                await session.execute(
                    select(DiscussionProposalRow)
                    .where(
                        DiscussionProposalRow.session_id == record.session_id,
                        DiscussionProposalRow.round == record.current_round,
                    )
                    .order_by(DiscussionProposalRow.author_bot_id)
                )
            ).scalars()
            if not (proposal.payload or {}).get("stale")
        ]
        proposal_ids = [row.proposal_id for row in proposals]
        review_rows = (
            list(
                (
                    await session.execute(
                        select(DiscussionReviewRow).where(
                            DiscussionReviewRow.session_id == record.session_id,
                            DiscussionReviewRow.proposal_id.in_(proposal_ids),
                        )
                    )
                ).scalars()
            )
            if proposal_ids
            else []
        )
        ballots = [ReviewBallot.model_validate(row.payload) for row in review_rows]
        totals = proposal_totals(ballots)
        state = await build_round_state(session, record)
    labels = _proposal_labels(names, proposals)
    blocks: list[str] = []
    if record.requirement_text:
        blocks.append(_material("需求", record.requirement_text))
    blocks.extend(await _prior_blocks(bench, record))
    blocks.extend(_intervention_blocks(record))
    blocks.extend(_conductor_instruction_block(record))
    blocks.extend(_resolved_dissent_block(record))
    inventory: list[dict[str, Any]] = []
    for proposal in proposals:
        label = labels[proposal.proposal_id]
        blocks.append(_material(f"方案-{_safe_name(label)}", proposal.body_md))
        inventory.append(
            {
                "proposal_id": proposal.proposal_id,
                "short_id": proposal.proposal_id[:8],
                "author_name": label,
                "features": [
                    {
                        "code": entry["code"],
                        "title": entry["title"],
                        "desc": entry["desc"],
                    }
                    for entry in feature_entries(proposal.body_md)
                ],
            }
        )
    if inventory:
        blocks.append(
            _material(
                "当前轮提案功能清单（Feature Inventory）",
                json.dumps(inventory, ensure_ascii=False, indent=2),
            )
        )
    review_view = []
    for row in review_rows:
        payload = dict(row.payload)
        payload["proposal_author"] = labels.get(row.proposal_id, row.proposal_id)
        payload["reviewer"] = names.get(row.reviewer_bot_id, row.reviewer_bot_id)
        payload["dissent_items"] = [
            item
            for item in (payload.get("dissent_items") or [])
            if not record.is_dissent_resolved(item)
        ]
        review_view.append(payload)
    summary = {
        "proposal_totals": {
            labels.get(pid, pid): total
            for pid, total in totals.items()
        },
        "reviews": review_view,
    }
    blocks.append(
        _material("评分与硬门槛", json.dumps(summary, ensure_ascii=False, indent=2))
    )
    unresolved_dissent = [
        item for item in state.dissent_items if not record.is_dissent_resolved(item)
    ]
    if unresolved_dissent:
        blocks.append(
            _material(
                "未解决分歧",
                json.dumps(unresolved_dissent, ensure_ascii=False, indent=2),
            )
        )
    return blocks, unresolved_dissent


async def _forced_convergence_note(
    bench: Any, record: DiscussionSession
) -> str | None:
    async with bench.db_session() as session:
        state = await build_round_state(session, record)
    threshold = state.budget.score_gap_threshold
    if threshold is None or state.current_round < state.budget.max_rounds:
        return None
    conditions_met = (
        state.review_quorum_met
        and state.all_required_hard_gates_pass
        and state.score_spread is not None
        and state.score_spread <= threshold
        and (
            state.max_dimension_spread is None
            or state.max_dimension_spread <= 1.5
        )
        and (
            not state.dimension_scores
            or (
                all(score >= 3.0 for score in state.dimension_scores.values())
                and (
                    state.min_single_dimension_score is None
                    or state.min_single_dimension_score > 2.0
                )
                and any(score >= 4.0 for score in state.dimension_scores.values())
            )
        )
    )
    if conditions_met:
        return None
    latest = state.hard_gate_pass_counts[-1] if state.hard_gate_pass_counts else 0
    unmet = max(0, REQUIRED_HARD_GATE_COUNT - latest)
    spread_text = (
        "分差无法计算"
        if state.score_spread is None
        else f"分差 {state.score_spread:g}"
    )
    return (
        f"未达成一致：第 {state.current_round} 轮上限，{spread_text}"
        f"（阈值 {threshold:g}），未通过硬门槛 {unmet} 项"
    )


async def _post_review_materials(
    bench: Any,
    record: DiscussionSession,
    spec: str,
    lint_report: dict | None,
) -> list[str]:
    features = await _proposal_features_for_round(bench, record)
    inventory: dict[str, dict] = {}
    for feature in features:
        entry = inventory.setdefault(
            feature.proposal_id,
            {
                "proposal_id": feature.proposal_id,
                "short_id": feature.short_id,
                "author_name": feature.author_name,
                "features": [],
            },
        )
        entry["features"].append(
            {"code": feature.code, "title": feature.title, "desc": feature.desc}
        )
    decisions = [
        {
            "round_no": steer.get("round_no"),
            "user_text": steer.get("user_text"),
            "instruction": steer.get("instruction"),
            "resolved_dissent_items": steer.get("resolved_dissent_items") or [],
        }
        for steer in record.steers
        if isinstance(steer, dict)
    ]
    blocks = [
        _material("Leader 终稿", spec),
        _material(
            "当前轮提案功能清单（Feature Inventory）",
            json.dumps(list(inventory.values()), ensure_ascii=False, indent=2),
        ),
        _material(
            "Linter 覆盖映射",
            json.dumps(lint_report or {}, ensure_ascii=False, indent=2),
        ),
        _material(
            "用户补充与裁决原文",
            json.dumps(decisions, ensure_ascii=False, indent=2),
        ),
        "请只评审这份终稿，输出严格 JSON（approved / blocking_issues / "
        "non_blocking_notes / dimension_verdicts / summary）。",
    ]
    return blocks


async def _run_post_review(
    bench: Any,
    session_id: str,
    record: DiscussionSession,
    spec: str,
    *,
    lint_report: dict | None,
    generation: DiscussionGenerationToken,
) -> ArbitrationResult | None:
    async with bench.db_session() as session:
        bots = [
            _apply_execution_snapshot(record, bot)
            for bot in await BotRegistry(session).list_all()
        ]
    proposers = record.proposer_bot_ids or record.participant_bot_ids
    reviewers = select_reviewers(
        bots,
        leader_bot_id=record.leader_bot_id,
        proposer_bot_ids=proposers,
    )
    if not reviewers:
        return None
    blocks = await _post_review_materials(bench, record, spec, lint_report)
    verdicts = []
    failed: list[dict] = []
    for reviewer in reviewers:
        await _synthesis_checkpoint(bench, session_id, stage="post_review")
        try:
            bot, memory, files_text = await _load_bot_context(
                bench, record, reviewer.bot_id
            )
        except BotFailed as failure:
            failed.append(
                {"reviewer_bot_id": reviewer.bot_id, "category": failure.category}
            )
            continue
        messages = [
            {
                "role": "system",
                "content": _system_for(
                    bot,
                    memory,
                    files_text,
                    "post_synthesis_review.md",
                    record.execution_snapshot,
                ),
            },
            {"role": "user", "content": "\n\n".join(blocks)},
        ]
        try:
            result = await _call(
                bench,
                session_id,
                bot,
                messages,
                operation="post_review",
                json_mode=True,
                generation=generation,
            )
        except BotFailed as failure:
            failed.append(
                {"reviewer_bot_id": reviewer.bot_id, "category": failure.category}
            )
            continue
        payload = (
            result.parsed
            if isinstance(result.parsed, dict)
            else _extract_json(result.text or "")
        )
        verdict = normalize_verdict(payload, reviewer.bot_id)
        verdicts.append(verdict)
    if failed:
        await _system(
            bench,
            session_id,
            "post_synthesis_review_failed",
            f"{len(failed)} 名终稿评委调用失败，已按降级处理，不阻塞人工审批。",
            round_no=record.current_round,
            failures=failed,
        )
    decision = arbitrate(verdicts)
    summary_payload = post_review_payload(decision)
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        locked = await store.get_locked(session_id)
        await store.save(
            locked.model_copy(update={"post_review_summary": summary_payload})
        )
        await session.commit()
    await _system(
        bench,
        session_id,
        "post_synthesis_review",
        (
            "终稿独立评审判定阻塞，已退回 Leader 重新综合。"
            if decision.blocked
            else "终稿独立评审通过（或仅有非阻塞提示）。"
        ),
        round_no=record.current_round,
        blocked=decision.blocked,
        reviewers=[verdict.reviewer_bot_id for verdict in decision.verdicts],
        verdicts=summary_payload,
        issues=[issue.model_dump() for issue in decision.issues],
        notes=decision.notes,
        high_priority_notes=decision.high_priority_notes,
        summary=decision.summary,
    )
    await _synthesis_checkpoint(
        bench,
        session_id,
        stage="post_review_blocked" if decision.blocked else "ready_for_human",
    )
    return decision


async def _step_leader(bench: Any, session_id: str) -> bool:
    record = await _get(bench, session_id)
    round_no = record.current_round
    leader_bot_id = record.leader_bot_id
    generation = _generation(record, "synthesis", f"synthesis:{round_no}")
    bot, memory, files_text = await _load_bot_context(bench, record, leader_bot_id)
    blocks, review_dissent = await _leader_materials(bench, record)
    proposal_features = await _proposal_features_for_round(bench, record)
    resolved_dissent = record.resolved_dissent_items()
    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": _system_for(
                bot,
                memory,
                files_text,
                "leader_synthesis.md",
                record.execution_snapshot,
            ),
        },
        {
            "role": "user",
            "content": "\n\n".join(
                [
                    *blocks,
                    "请综合资料写出完整需求规格 Markdown，并在最后用一个 json 围栏块"
                    "输出自查结果。每条功能必须写明「来源：方案 <作者>[#<short_id>] 的 F-xx」，"
                    "不得遗漏 Feature Inventory 中的任何提案功能。若有用户驳回意见，"
                    "请把每条修改落实到相关章节和验收标准，并指出对应的修改。"
                    "保持原规格正文不变的版本无法获批。",
                ]
            ),
        },
    ]
    spec = ""
    verdict: dict[str, Any] | None = None
    lint_result: SpecLintResult | None = None
    lint_exhausted = False
    post_review: ArbitrationResult | None = None
    post_review_exhausted = False
    attempts = int(record.checkpoint.get("synthesis_attempts", 0))
    last_text = ""
    # Crash recovery: the attempt counter is persisted before the model call,
    # so a restart may see the cap reached with no in-memory output.  Restore
    # the last parsed draft instead of fabricating a placeholder spec.
    resumed_exhausted = attempts >= MAX_SYNTHESIS_ATTEMPTS
    if resumed_exhausted:
        draft = record.checkpoint.get("synthesis_draft")
        if isinstance(draft, dict) and int(draft.get("round") or -1) == round_no:
            spec = str(draft.get("spec") or "")
            raw_verdict = draft.get("verdict")
            if isinstance(raw_verdict, dict):
                verdict = raw_verdict
    try:
        while attempts < MAX_SYNTHESIS_ATTEMPTS:
            attempts = await _synthesis_checkpoint(
                bench, session_id, stage="synthesizing", increment_attempt=True
            )
            result = await _call(
                bench,
                session_id,
                bot,
                messages,
                operation="synthesis",
                generation=generation,
            )
            last_text = result.text or ""
            spec, verdict = _parse_leader_output(last_text)
            await _synthesis_checkpoint(
                bench,
                session_id,
                draft={"round": round_no, "spec": spec, "verdict": verdict},
            )
            if verdict is None:
                if attempts < MAX_SYNTHESIS_ATTEMPTS:
                    messages = [
                        *messages,
                        {"role": "assistant", "content": last_text},
                        {"role": "user", "content": LEADER_RETRY_HINT},
                    ]
                    continue
                break
            if not verdict.get("ok"):
                # A failed self-check is a content decision, not a lint error:
                # keep the existing "request another round" behaviour.
                break
            lint_result = lint_synthesized_spec(
                spec,
                proposal_features=proposal_features,
                unresolved_dissent=review_dissent,
                resolved_dissent=resolved_dissent,
                declared_dissent=list(verdict.get("dissent_items") or []),
            )
            if not lint_result.ok:
                if attempts >= MAX_SYNTHESIS_ATTEMPTS:
                    lint_exhausted = True
                    break
                duplicates = [
                    issue for issue in lint_result.issues
                    if issue.code == "duplicate_feature"
                ]
                if duplicates:
                    await _system(
                        bench,
                        session_id,
                        "leader_feature_dedup_retry",
                        f"Leader 规格存在 {len(duplicates)} 组重复功能，已要求合并后复检。",
                        round_no=round_no,
                        groups=[issue.model_dump() for issue in duplicates],
                    )
                await _system(
                    bench,
                    session_id,
                    "leader_lint_retry",
                    f"终稿 Linter 发现 {sum(1 for issue in lint_result.issues if issue.severity == 'error')} "
                    "项错误，已要求 Leader 定向修复并强制复检。",
                    round_no=round_no,
                    attempt=attempts,
                    lint_report=lint_report_payload(lint_result),
                )
                messages = [
                    *messages,
                    {"role": "assistant", "content": last_text},
                    {"role": "user", "content": format_lint_feedback(lint_result)},
                ]
                continue
            # Linter passed: persist the report, then run the independent review.
            await _synthesis_checkpoint(
                bench,
                session_id,
                stage="post_review",
                lint_report=lint_report_payload(lint_result),
            )
            post_review = await _run_post_review(
                bench,
                session_id,
                record,
                spec,
                lint_report=lint_report_payload(lint_result),
                generation=generation,
            )
            if post_review is None or not post_review.blocked:
                break
            if attempts >= MAX_SYNTHESIS_ATTEMPTS:
                post_review_exhausted = True
                break
            messages = [
                *messages,
                {"role": "assistant", "content": last_text},
                {"role": "user", "content": format_blocking_feedback(post_review)},
            ]
    except BotFailed as failure:
        await _pause_after_failure(
            bench,
            session_id,
            bot_id=failure.bot_id,
            category=failure.category,
            round_no=round_no,
        )
        return False

    if not spec.strip() and attempts >= MAX_SYNTHESIS_ATTEMPTS:
        await _system(
            bench,
            session_id,
            "leader_synthesis_failed",
            f"Leader 连续 {attempts} 次未能生成可解析的规格，"
            "已终止自动流程，等待人工处理。",
            round_no=round_no,
            attempts=attempts,
        )
        await _synthesis_checkpoint(
            bench,
            session_id,
            stage="synthesis_failed",
        )
        async with bench.db_session() as session:
            store = DiscussionSessionStore(session)
            locked = await store.get_locked(session_id)
            await store.save(
                locked.model_copy(update={"status": "budget_exhausted"})
            )
            await session.commit()
        return False
    if verdict is None:
        verdict = {
            "ok": False,
            "reason": "Leader 的自查 JSON 无法解析",
            "dissent_items": [],
        }
    if (
        lint_result is None
        and spec
        and resumed_exhausted
    ):
        lint_result = lint_synthesized_spec(
            spec,
            proposal_features=proposal_features,
            unresolved_dissent=review_dissent,
            resolved_dissent=resolved_dissent,
            declared_dissent=list(verdict.get("dissent_items") or []),
        )
    selfcheck_exhausted = bool(
        resumed_exhausted
        and verdict is not None
        and not verdict.get("ok")
        and spec
    )
    if lint_result is not None and not lint_result.ok:
        lint_exhausted = True
        report = lint_report_payload(lint_result)
        duplicates = [
            issue for issue in lint_result.issues if issue.code == "duplicate_feature"
        ]
        await _system(
            bench,
            session_id,
            "leader_lint_failed",
            "终稿未通过确定性 Linter，已阻断自动放行并附完整报告，等待人工裁决。",
            round_no=round_no,
            attempts=attempts,
            lint_report=report,
        )
        if duplicates:
            await _system(
                bench,
                session_id,
                "leader_feature_dedup_unresolved",
                f"Leader 合并重试后仍有 {len(duplicates)} 组重复功能。",
                round_no=round_no,
                groups=[issue.model_dump() for issue in duplicates],
            )
        await _synthesis_checkpoint(
            bench,
            session_id,
            stage="lint_blocked",
            lint_report=report,
        )
    if (
        lint_result is not None
        and lint_result.ok
        and post_review is None
        and not post_review_exhausted
        and resumed_exhausted
    ):
        # A restart can land after the model answered but before submit.  The
        # draft is already persisted; finish the independent review instead of
        # skipping the gate (or spending another synthesis attempt).
        stage = str((record.checkpoint or {}).get("synthesis_stage") or "")
        if stage == "post_review_blocked":
            try:
                post_review = ArbitrationResult.model_validate(
                    {
                        "blocked": True,
                        "issues": [
                            issue
                            for verdict_payload in record.post_review_summary
                            for issue in (
                                verdict_payload.get("blocking_issues") or []
                            )
                        ],
                        "verdicts": record.post_review_summary,
                        "summary": "终稿独立评审判定阻塞（会话恢复）。",
                    }
                )
            except ValueError:
                post_review = None
            if post_review is not None:
                post_review_exhausted = True
        elif stage != "ready_for_human":
            await _synthesis_checkpoint(
                bench,
                session_id,
                stage="post_review",
                lint_report=lint_report_payload(lint_result),
            )
            post_review = await _run_post_review(
                bench,
                session_id,
                record,
                spec,
                lint_report=lint_report_payload(lint_result),
                generation=generation,
            )
            if post_review is not None and post_review.blocked:
                post_review_exhausted = True
    if post_review_exhausted and post_review is not None:
        await _synthesis_checkpoint(
            bench,
            session_id,
            stage="post_review_blocked",
            lint_report=lint_report_payload(lint_result) if lint_result else None,
        )
    forced_note = await _forced_convergence_note(bench, record)
    post_review_dissent = (
        [
            f"终稿独立评审未通过：{issue.category} / {issue.target} / {issue.reason}"
            for issue in (post_review.issues if post_review else [])
        ]
        if post_review_exhausted
        else []
    )
    dissent = list(
        dict.fromkeys(
            [
                *verdict.get("dissent_items", []),
                *review_dissent,
                *([forced_note] if forced_note else []),
                *post_review_dissent,
                *(post_review.high_priority_notes if post_review else []),
                *(
                    [
                        f"Leader 自查未通过：{str(verdict.get('reason') or '').strip() or '未通过自查'}"
                    ]
                    if selfcheck_exhausted
                    and (lint_result is None or lint_result.ok)
                    else []
                ),
                *(
                    [
                        f"终稿 Linter 未通过：{issue.section} / {issue.message}"
                        for issue in (lint_result.issues if lint_result else [])
                        if issue.severity == "error"
                    ]
                    if lint_exhausted
                    else []
                ),
            ]
        )
    )
    if (
        verdict.get("ok")
        or lint_exhausted
        or post_review_exhausted
        or selfcheck_exhausted
    ):
        if not lint_exhausted and not post_review_exhausted:
            await _synthesis_checkpoint(
                bench,
                session_id,
                stage="ready_for_human",
            )
        return await _leader_submit(
            bench,
            session_id,
            leader_bot_id,
            spec,
            dissent,
            round_no,
            generation=generation,
        )
    return await _leader_request_revision(
        bench,
        session_id,
        leader_bot_id,
        spec,
        dissent,
        str(verdict.get("reason") or "").strip() or "未通过自查",
        round_no,
        review_dissent=review_dissent,
        generation=generation,
    )


async def _leader_submit(
    bench: Any,
    session_id: str,
    leader_bot_id: str,
    spec: str,
    dissent: list[str],
    round_no: int,
    *,
    generation: DiscussionGenerationToken | None = None,
) -> bool:
    await _checkpoint(
        bench,
        session_id,
        phase="leader:before_commit",
        round_no=round_no,
        generation=generation,
    )
    async with bench.db_session() as session:
        try:
            await submit_decision(
                session_id,
                spec,
                dissent,
                actor_bot_id=leader_bot_id,
                session=session,
                generation=generation,
            )
            await session.commit()
        except (Forbidden, InvalidStatus):
            await session.rollback()
            return False
    await _emit(
        bench,
        session_id,
        "leader",
        bot_id=leader_bot_id,
        round_no=round_no,
        payload={
            "action": "submit",
            "text": f"已提交需求规格，未解决分歧 {len(dissent)} 条。",
        },
    )
    return True


async def _leader_request_revision(
    bench: Any,
    session_id: str,
    leader_bot_id: str,
    spec: str,
    dissent: list[str],
    reason: str,
    round_no: int,
    *,
    review_dissent: list[str] | None = None,
    generation: DiscussionGenerationToken | None = None,
) -> bool:
    await _checkpoint(
        bench,
        session_id,
        phase="leader:before_revision",
        round_no=round_no,
        generation=generation,
    )
    await _emit(
        bench,
        session_id,
        "leader",
        bot_id=leader_bot_id,
        round_no=round_no,
        payload={"action": "request_revision", "text": reason},
    )
    record = await _get(bench, session_id)
    proposal_features = await _proposal_features_for_round(bench, record)
    lint_result = lint_synthesized_spec(
        spec,
        proposal_features=proposal_features,
        unresolved_dissent=review_dissent or [],
        resolved_dissent=record.resolved_dissent_items(),
    )
    lint_payload: dict | None = None
    started: DiscussionSession | None = None
    forced = False
    forced_dissent: list[str] = dissent
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        try:
            started = await start_round(
                session_id, None, actor_bot_id=leader_bot_id, session=session
            )
            await session.commit()
        except BudgetExhausted:
            locked = await store.get_locked(session_id)
            await store.save(
                locked.model_copy(update={"status": "converged_pending_human"})
            )
            forced_dissent = list(
                dict.fromkeys([*dissent, f"Leader 未满意：{reason}"])
            )
            if not lint_result.ok:
                # A forced submit at the round limit must still pass the
                # deterministic gate; record every error for the human instead
                # of silently bypassing the Linter.
                lint_payload = lint_report_payload(lint_result)
                forced_dissent = list(
                    dict.fromkeys(
                        [
                            *forced_dissent,
                            *(
                                f"终稿 Linter 未通过：{issue.section} / {issue.message}"
                                for issue in lint_result.issues
                                if issue.severity == "error"
                            ),
                        ]
                    )
                )
            try:
                await submit_decision(
                    session_id,
                    spec,
                    forced_dissent,
                    actor_bot_id=leader_bot_id,
                    session=session,
                    generation=generation,
                )
                await session.commit()
            except (Forbidden, InvalidStatus):
                await session.rollback()
                return False
            forced = True
        except InvalidStatus as exc:
            await session.rollback()
            if str(exc) == "paused":
                # A pause intent landed after the leader checkpoint; let the
                # cooperative finalizer publish the stop instead of silently
                # ending the driver unpaused.
                raise CooperativeStop(
                    "pause_requested",
                    phase="leader:start_revision",
                    round_no=round_no,
                ) from exc
            return False
    if forced:
        if lint_payload is not None:
            await _system(
                bench,
                session_id,
                "leader_lint_failed",
                "轮次到顶时 Leader 仍未满意，强制提交前 Linter 发现错误；"
                "错误已并入决策包等待人工裁决。",
                round_no=round_no,
                lint_report=lint_payload,
            )
            await _synthesis_checkpoint(
                bench,
                session_id,
                stage="lint_blocked",
                lint_report=lint_payload,
            )
        await _system(
            bench,
            session_id,
            "forced_submit",
            f"已达到 {round_no} 轮上限，Leader 未满意也强制提交：{reason}",
            round_no=round_no,
        )
        await _emit(
            bench,
            session_id,
            "leader",
            bot_id=leader_bot_id,
            round_no=round_no,
            payload={
                "action": "submit",
                "text": f"轮次到顶，已强制提交需求规格，未解决分歧 {len(forced_dissent)} 条。",
            },
        )
        return True
    assert started is not None
    await _system(
        bench,
        session_id,
        "round_started",
        f"第 {started.current_round} 轮讨论开始，Leader 要求再改一轮。",
        round_no=started.current_round,
        round=started.current_round,
        reason=reason,
    )
    return True


# ---------------------------------------------------------------------------
# public API


def _needs_recovery(record: DiscussionSession) -> bool:
    # ``draft`` never started a driver (create is immediately followed by run),
    # so pausing it would claim work was interrupted when none was.
    if (
        record.status in TERMINAL_STATUSES
        or record.paused
        or record.status == "draft"
    ):
        return False
    if record.status == "converged_pending_human" and record.decision_package is not None:
        return False
    return True


async def recover_interrupted_sessions(bench: Any) -> list[str]:
    """Pause sessions whose in-process driver died with the previous process.

    A restarted server has no driver tasks, so sessions left unpaused would
    stall forever: the UI never calls ``run`` on its own.  Walking the whole
    table and pausing each interrupted session makes the next user action an
    explicit ``resume``.
    """
    async with bench.db_session() as session:
        records = await DiscussionSessionStore(session).list_all()
    recovered: list[str] = []
    for record in records:
        if not _needs_recovery(record):
            continue
        session_id = record.session_id
        try:
            async with bench.db_session() as session:
                store = DiscussionSessionStore(session)
                locked = await store.get_locked(session_id)
                if not _needs_recovery(locked):
                    await session.rollback()
                    continue
                checkpoint = dict(locked.checkpoint or {})
                checkpoint.update(
                    {
                        "round": locked.current_round,
                        "phase": "server_restart",
                        "inflight_state": "interrupted_unknown",
                        "updated_at": _now_iso(),
                    }
                )
                fields: dict[str, Any] = {
                    "paused": True,
                    "pause_requested": False,
                    "checkpoint": checkpoint,
                }
                if is_manual_round_ended(locked):
                    # Crash between the manual-end intent and its safe-stop
                    # finalization: keep the manual end authoritative.
                    reason = dict(locked.round_end_reason or {})
                    reason.setdefault("kind", "manual")
                    reason.setdefault("round_no", locked.current_round)
                    fields["status"] = "converged_pending_human"
                    fields["round_end_reason"] = reason
                await store.save(locked.model_copy(update=fields))
                await session.commit()
                round_no = locked.current_round
            await _system(
                bench,
                session_id,
                "paused",
                "服务已重启，讨论已暂停。点击“继续”从中断处接着跑。",
                round_no=round_no,
                reason="server_restart",
            )
        except Exception:  # noqa: BLE001 - one bad session must not block startup
            logger.exception(
                "discussion recovery failed for session %s", session_id
            )
            continue
        recovered.append(session_id)
    return recovered


async def step(bench: Any, session_id: str) -> bool:
    """Advance the session by one state-machine action.

    Returns ``True`` when work was done and another step may follow; ``False``
    for terminal, paused, pause-requested, manually-ended or non-actionable
    states.  Usage counters are written back on every return path, including
    cancellation and failures.
    """
    record = await _get(bench, session_id)
    if (
        record.status in TERMINAL_STATUSES
        or record.paused
        or record.pause_requested
        or is_manual_round_ended(record)
    ):
        return False
    _seed_metric(bench, session_id, record)
    try:
        if record.status in {"draft", "grouping"}:
            return await _step_group(bench, session_id)
        if record.status in {"round1_independent", "round_n_revise"}:
            return await _step_proposals(bench, session_id)
        if record.status == "cross_review":
            return await _step_reviews(bench, session_id)
        if record.status == "converged_pending_human":
            if record.decision_package is not None:
                return False
            if is_manual_round_ended(record):
                return False
            return await _step_leader(bench, session_id)
        return False
    except CooperativeStop as stop:
        # The step ended cooperatively; ``_drive`` (or the batch coordinator,
        # which finalizes earlier) publishes the stop only after every in-flight
        # call has finished, so no stale sibling can write afterwards.
        _remember_stop(bench, session_id, stop)
        return False
    finally:
        await _persist_usage(bench, session_id)


async def run_session(bench: Any, session_id: str) -> None:
    """Start the background driver once per session (idempotent)."""
    record = await _get(bench, session_id)
    if record.pause_requested:
        if is_running(bench, session_id):
            # The live driver owns the stop; do not mark paused under it.
            return
        # The driver exited between the request and this call; finish the
        # cooperative stop here so the UI never sees a stuck "pausing".
        await _finalize_cooperative_pause(
            bench, session_id, phase="run_requested", inflight_state="idle"
        )
        return
    if (
        record.status in TERMINAL_STATUSES
        or record.paused
        or is_manual_round_ended(record)
    ):
        return
    if record.status == "converged_pending_human" and record.decision_package is not None:
        return
    tasks = _tasks(bench)
    existing = tasks.get(session_id)
    if existing is not None and not existing.done():
        return
    _seed_metric(bench, session_id, record, force=True)
    tasks[session_id] = asyncio.create_task(_drive(bench, session_id))


def is_running(bench: Any, session_id: str) -> bool:
    task = _tasks(bench).get(session_id)
    return task is not None and not task.done()


async def _drive(bench: Any, session_id: str) -> None:
    try:
        while True:
            record = await _get(bench, session_id)
            if (
                record.status in TERMINAL_STATUSES
                or record.paused
                or record.pause_requested
                or is_manual_round_ended(record)
            ):
                return
            if not await step(bench, session_id):
                return
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - background task must not vanish
        await _pause_after_failure(
            bench,
            session_id,
            bot_id=None,
            category=classify_llm_error(exc) or "internal",
        )
    finally:
        tasks = _tasks(bench)
        # Only the handle that is still registered may persist usage or publish
        # a stop; an old cancelled runner must never touch a newer generation.
        owns_handle = tasks.get(session_id) is asyncio.current_task()
        if owns_handle:
            await _persist_usage(bench, session_id)
        try:
            record = await _get(bench, session_id)
            interrupt_epoch = _interrupting(bench).pop(session_id, None)
            interrupted = (
                interrupt_epoch is not None
                and int(interrupt_epoch) == int(record.control_epoch)
            )
            if (
                owns_handle
                and not record.paused
                and not record.pause_requested
                and not is_manual_round_ended(record)
            ):
                # Nothing to finalize.
                _pop_stop(bench, session_id)
            elif (
                owns_handle
                and not record.paused
                # A task cancelled by the pause watchdog / end-round is published
                # as ``interrupted_unknown`` by the caller *after* this handle is
                # collected, so a bounded wait never sees ``paused`` while the
                # runner is still registered.
                and not interrupted
                and (
                    record.pause_requested
                    or is_manual_round_ended(record)
                )
            ):
                stop = _pop_stop(bench, session_id) or CooperativeStop(
                    "manual_round_ended"
                    if is_manual_round_ended(record)
                    else "pause_requested",
                    phase="pause_cancel_bound" if interrupted else "driver_exit",
                    inflight_state=(
                        "interrupted_unknown" if interrupted else "idle"
                    ),
                    round_no=record.current_round,
                )
                await _finalize_control_stop(bench, session_id, stop)
            else:
                _pop_stop(bench, session_id)
        except Exception:  # noqa: BLE001 - shutdown must not raise
            logger.exception(
                "failed to finalize cooperative pause for session %s", session_id
            )
        if tasks.get(session_id) is asyncio.current_task():
            tasks.pop(session_id, None)


async def _cancel_task(
    bench: Any, session_id: str, *, epoch: int | None = None
) -> None:
    """Cancel the live driver task without racing a newer generation.

    The handle is kept registered while the task unwinds (so its own ``finally``
    can see it still owns the handle) and a bounded collect stops a provider
    call that ignores cancellation from blocking shutdown forever.  If the
    collect bound expires, generation identity still protects every write.
    """
    tasks = _tasks(bench)
    task = tasks.get(session_id)
    if task is None or task.done():
        if task is not None and tasks.get(session_id) is task:
            tasks.pop(session_id, None)
        return
    if task is asyncio.current_task():
        return
    if epoch is None:
        try:
            epoch = (await _get(bench, session_id)).control_epoch
        except SessionNotFound:
            epoch = None
    _interrupting(bench)[session_id] = int(epoch or 0)
    task.cancel()
    try:
        await asyncio.wait_for(task, timeout=CANCEL_COLLECT_SECONDS)
    except asyncio.TimeoutError:
        logger.warning(
            "discussion driver for session %s did not stop within %ss; retiring "
            "its handle and relying on generation checks",
            session_id,
            CANCEL_COLLECT_SECONDS,
        )
    except asyncio.CancelledError:
        pass
    except Exception:  # noqa: BLE001 - cancellation must not surface
        pass
    finally:
        if tasks.get(session_id) is task:
            tasks.pop(session_id, None)


async def pause_session(bench: Any, session_id: str) -> DiscussionSession:
    """Legacy pause entry point kept for existing callers/tests.

    No driver task means the session is paused immediately.  A driver that is
    mid-call is first asked to pause cooperatively; only if it does not reach a
    checkpoint within the bound is it cancelled and marked ``interrupted_unknown``.
    """
    await _persist_usage(bench, session_id)
    record = await request_pause(bench, session_id)
    if record.paused:
        _metrics(bench).pop(session_id, None)
        return record
    waited = await wait_until_paused(
        bench, session_id, timeout=PAUSE_SESSION_WAIT_SECONDS
    )
    if waited.paused:
        _metrics(bench).pop(session_id, None)
        return waited
    epoch = waited.control_epoch
    await _cancel_task(bench, session_id)
    marked = await _mark_interrupted_pause(bench, session_id, epoch)
    _metrics(bench).pop(session_id, None)
    return marked or waited


async def resume_session(
    bench: Any,
    session_id: str,
    skip_bot_ids: list[str] | None = None,
    *,
    expected_revision: int | None = None,
) -> DiscussionSession:
    skipped: list[str] = []
    terminated = False
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        record = await store.get_locked(session_id)
        if record.status in TERMINAL_STATUSES:
            await session.rollback()
            return record
        if is_manual_round_ended(record):
            # Only rounds/start (with the control revision) may reopen a manual
            # end; ordinary resume never replays the ended round.
            await session.rollback()
            raise InvalidStatus("manual_round_ended")
        check_control_revision(record, expected_revision)
        participants = list(record.participant_bot_ids)
        skipped = [
            bot_id
            for bot_id in dict.fromkeys(skip_bot_ids or [])
            if bot_id in participants
        ]
        remaining = [bot_id for bot_id in participants if bot_id not in skipped]
        mode = "standard" if len(remaining) >= 3 else "two_bot_advisory"
        proposers = (
            [bot_id for bot_id in remaining if bot_id != record.leader_bot_id]
            if mode == "standard"
            else list(remaining)
        )
        terminated = (
            len(remaining) < 2 or record.leader_bot_id not in remaining
        )
        if not record.paused and not record.pause_requested and not terminated:
            await session.rollback()
            raise InvalidStatus("not_paused")
        fields: dict[str, Any] = {
            "paused": False,
            "pause_requested": False,
            "participant_bot_ids": remaining,
            "discussion_mode": mode,
            "proposer_bot_ids": proposers,
            "control_revision": record.control_revision + 1,
            # Resuming is a new generation: no token captured before the pause
            # may write into it.
            "control_epoch": record.control_epoch + 1,
        }
        if terminated:
            fields["status"] = "terminated"
        updated = record.model_copy(update=fields)
        await store.save(updated)
        await session.commit()
    _mark_control_bump(bench, session_id, updated.control_epoch)
    _cancel_pause_watchdog(bench, session_id)
    _signal_control_change(bench, session_id)
    # A resume may arrive while the old driver is still in flight (pause
    # requested but not finalized yet).  Retire that runner so it can neither
    # write into the new generation nor keep the session from being driven.
    await _cancel_task(bench, session_id)
    round_no = updated.current_round
    for bot_id in skipped:
        await _system(
            bench,
            session_id,
            "bot_skipped",
            f"已跳过 Bot {bot_id}。",
            round_no=round_no,
            bot_id=bot_id,
        )
    if terminated:
        _metrics(bench).pop(session_id, None)
        await _system(
            bench,
            session_id,
            "terminated",
            "参与者少于 2 人，讨论已终止。",
            round_no=round_no,
        )
        return updated
    await _system(bench, session_id, "resumed", "讨论已继续。", round_no=round_no)
    await run_session(bench, session_id)
    return updated


async def start_round_after_manual_end(
    bench: Any,
    session_id: str,
    *,
    actor_bot_id: str,
    expected_revision: int | None,
    round_no: int | None = None,
) -> DiscussionSession:
    """Start the next round from a manual end using an explicit control CAS.

    This is the only path allowed to clear ``round_end_reason``; ordinary
    resume/step/run reject a manually ended session.
    """
    if expected_revision is None:
        raise InvalidStatus("revision_required")
    async with bench.db_session() as session:
        try:
            record = await DiscussionSessionStore(session).get(session_id)
        except SessionNotFound:
            raise
        if not is_manual_round_ended(record):
            raise InvalidStatus("not_manual_round_end")
        if not (record.paused and not record.pause_requested):
            # During the cooperative-stop window the reason marker is already
            # persisted; reopening now would let stale in-flight outputs land in
            # the next round.  The client must retry after end-round finalizes.
            raise InvalidStatus("manual_end_not_finalized")
        if record.status != "converged_pending_human":
            raise InvalidStatus("manual_end_not_finalized")
        try:
            started = await start_round(
                session_id,
                round_no,
                actor_bot_id=actor_bot_id,
                session=session,
                expected_revision=expected_revision,
            )
            await session.commit()
        except BudgetExhausted:
            # _start_once persisted budget_exhausted before raising; keep it.
            await session.commit()
            raise
        except BaseException:
            await session.rollback()
            raise
    _cancel_pause_watchdog(bench, session_id)
    _metrics(bench).pop(session_id, None)
    return started


async def terminate_session(bench: Any, session_id: str) -> DiscussionSession:
    await _cancel_task(bench, session_id)
    await _persist_usage(bench, session_id)
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        record = await store.get_locked(session_id)
        if record.status in TERMINAL_STATUSES:
            await session.rollback()
            _metrics(bench).pop(session_id, None)
            return record
        checkpoint = dict(record.checkpoint or {})
        checkpoint.update(
            {
                "round": record.current_round,
                "phase": "terminated",
                "inflight_state": "terminated",
                "updated_at": _now_iso(),
            }
        )
        updated = record.model_copy(
            update={
                "status": "terminated",
                "paused": False,
                "pause_requested": False,
                "checkpoint": checkpoint,
            }
        )
        await store.save(updated)
        await session.commit()
    _cancel_pause_watchdog(bench, session_id)
    _metrics(bench).pop(session_id, None)
    await _system(
        bench, session_id, "terminated", "讨论已终止。", round_no=updated.current_round
    )
    return updated


__all__ = [
    "BotFailed",
    "CooperativeStop",
    "PAUSE_INFLIGHT_CANCEL_SECONDS",
    "PAUSE_WAIT_SECONDS",
    "TERMINAL_STATUSES",
    "add_intervention",
    "end_round",
    "is_manual_round_ended",
    "is_running",
    "pause_session",
    "recover_interrupted_sessions",
    "request_pause",
    "resume_session",
    "run_session",
    "start_round_after_manual_end",
    "step",
    "terminate_session",
    "wait_until_paused",
]

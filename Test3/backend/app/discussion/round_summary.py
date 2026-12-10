"""Compress one discussion round into the only input the next round may see.

``json_only`` input mode (``TEST3_DISCUSSION_INPUT_MODE=json_only``) keeps every
bot blind to other bots' proposal text and to the raw review ballots: after a
round closes, the Leader model folds the whole round (proposals + review JSON)
into one ``RoundSummary`` JSON, and the next round receives nothing else.

The summary is cached per ``(session_id, round)`` on the workbench and also
persisted as a ``round_summary`` system message so the UI/log trail can show
exactly what the next round was given.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select

from app.agents.runtime import call_agent
from app.bots.registry import BotRegistry
from app.discussion.models import DiscussionSession
from app.schemas.round_summary import ProposalSummary, RoundSummary
from app.storage.models import DiscussionProposalRow, DiscussionReviewRow

_SCORE_KEYS = ("value", "feasibility", "testability", "clarity")
_MAX_CACHE_KEY = "_round_summary_cache"


def input_mode() -> str:
    """``json_only`` (default) or ``full``: what a revise-round bot may see."""

    import os

    from app.settings import get_settings

    raw = (
        os.getenv("TEST3_DISCUSSION_INPUT_MODE")
        or getattr(get_settings(), "test3_discussion_input_mode", "")
        or "json_only"
    )
    mode = str(raw).strip().lower()
    return mode if mode in {"json_only", "full"} else "json_only"


async def _round_material(
    bench: Any, record: DiscussionSession, round_no: int
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    async with bench.db_session() as session:
        proposals = list(
            (
                await session.execute(
                    select(DiscussionProposalRow)
                    .where(
                        DiscussionProposalRow.session_id == record.session_id,
                        DiscussionProposalRow.round == round_no,
                    )
                    .order_by(DiscussionProposalRow.author_bot_id)
                )
            ).scalars()
        )
        reviews = list(
            (
                await session.execute(
                    select(DiscussionReviewRow).where(
                        DiscussionReviewRow.session_id == record.session_id
                    )
                )
            ).scalars()
        )
        names = {bot.bot_id: bot.display_name for bot in await BotRegistry(session).list_all()}
    live = [p for p in proposals if not (p.payload or {}).get("stale")]
    by_id = {p.proposal_id: p for p in live}
    material = {
        "round": round_no,
        "requirement": record.requirement_text,
        "proposals": [
            {"author": names.get(p.author_bot_id, p.author_bot_id), "body": p.body_md}
            for p in live
        ],
        "reviews": [
            {
                "proposal_author": names.get(by_id[r.proposal_id].author_bot_id, "?"),
                "reviewer": names.get(r.reviewer_bot_id, r.reviewer_bot_id),
                "scores": {k: (r.payload or {}).get("scores", {}).get(k) for k in _SCORE_KEYS},
                "justification": (r.payload or {}).get("score_justification", {}),
                "hard_gate_results": (r.payload or {}).get("hard_gate_results", {}),
                "dissent_items": (r.payload or {}).get("dissent_items", []),
            }
            for r in reviews
            if r.proposal_id in by_id
        ],
    }
    return material, [{"proposal_id": p.proposal_id, "author_bot_id": p.author_bot_id} for p in live]


def _fallback_summary(material: dict[str, Any]) -> RoundSummary:
    """Deterministic summary used when the summarizer model is unavailable."""

    scores: dict[str, list[dict[str, float]]] = {}
    dissents: dict[str, list[str]] = {}
    for review in material["reviews"]:
        author = str(review["proposal_author"])
        clean = {k: float(v) for k, v in (review["scores"] or {}).items() if isinstance(v, (int, float))}
        if clean:
            scores.setdefault(author, []).append(clean)
        for item in review["dissent_items"] or []:
            dissents.setdefault(author, []).append(str(item)[:60])
    proposals: list[ProposalSummary] = []
    for proposal in material["proposals"]:
        author = str(proposal["author"])
        rows = scores.get(author, [])
        dims = {
            key: round(sum(r.get(key, 0) for r in rows) / max(len(rows), 1), 1)
            for key in _SCORE_KEYS
        }
        proposals.append(
            ProposalSummary(
                author=author,
                total=round(sum(dims.values()), 1),
                scores=dims,
                strengths=[],
                gaps=[str(item)[:60] for item in (dissents.get(author) or [])[:3]],
                key_points=[],
            )
        )
    unresolved = sorted({item for items in dissents.values() for item in items})[:10]
    return RoundSummary(round=int(material["round"]), proposals=proposals, unresolved=unresolved)


async def get_round_summary(
    bench: Any,
    record: DiscussionSession,
    *,
    round_no: int | None = None,
    emit: Any = None,
) -> dict[str, Any]:
    """Return the JSON summary of ``round_no`` (default: the previous round)."""

    target = record.current_round - 1 if round_no is None else round_no
    cache: dict[tuple[str, int], dict[str, Any]] = getattr(bench, _MAX_CACHE_KEY, None) or {}
    setattr(bench, _MAX_CACHE_KEY, cache)
    key = (record.session_id, target)
    if key in cache:
        return cache[key]

    material, _ = await _round_material(bench, record, target)
    summary: RoundSummary
    if not material["proposals"]:
        summary = RoundSummary(round=target)
    else:
        try:
            result = await call_agent(
                "round_summary",
                {"round_material": material},
                registry=bench.registry,
                gateway=bench.gateway,
            )
            summary = RoundSummary.model_validate(result.model_dump())
            if not summary.proposals:
                summary = _fallback_summary(material)
        except Exception:  # noqa: BLE001 - a failed summary must not stop the round
            summary = _fallback_summary(material)
    payload = summary.model_dump()
    cache[key] = payload
    if emit is not None:
        await emit(payload)
    return payload


def summary_blocks(summary: dict[str, Any]) -> list[str]:
    """The only material block a bot receives about the previous round."""

    return [
        '<资料 name="本轮总结 JSON">\n'
        + json.dumps(summary, ensure_ascii=False, indent=2)
        + "\n</资料>"
    ]

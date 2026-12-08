"""Pick a frozen project bot for review, optimize, or consult."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PeerBotChoice:
    bot_id: str | None = None
    same_bot_fallback: bool = False


def choose_peer_bot(
    candidates: list[dict],
    *,
    assignee: str,
    preferred_roles: tuple[str, ...],
    exclude_bot_ids: set[str],
    allow_same_bot: bool,
    frozen_ids: set[str],
) -> PeerBotChoice:
    """Prefer a different frozen bot. One active bot may reuse the assignee."""
    active = [item for item in candidates if item.get("active")]
    ranked: list[tuple[int, str]] = []
    for item in active:
        bot_id = str(item.get("bot_id") or "")
        if not bot_id or bot_id in exclude_bot_ids:
            continue
        if frozen_ids and bot_id not in frozen_ids:
            continue
        blob = str(item.get("blob") or "").lower()
        rank = next((index for index, name in enumerate(preferred_roles) if name in blob), len(preferred_roles))
        ranked.append((rank, bot_id))
    if ranked:
        ranked.sort()
        return PeerBotChoice(ranked[0][1], False)
    excluded_everyone = not any(str(item.get("bot_id") or "") not in exclude_bot_ids for item in active)
    if allow_same_bot and assignee and (len(active) <= 1 or excluded_everyone):
        if not frozen_ids or assignee in frozen_ids:
            return PeerBotChoice(assignee, True)
    return PeerBotChoice(None, False)

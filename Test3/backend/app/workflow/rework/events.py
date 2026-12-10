"""Outbox delivery for rework events (RW-03).

The base ``EventBus.emit`` broadcasts to in-process queues before the caller
commits; rework facts must not appear in SSE before their DB transaction
commits.  We therefore write an outbox row in the same transaction and only
call ``EventBus.emit`` from ``deliver_pending`` *after* that transaction is
committed.  Delivery and the outbox status update share one session/transaction,
so a failed commit rolls both back instead of duplicating an event.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.events.bus import EventBus
from app.storage.models import ReworkOutboxRow


class EventOutbox:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def enqueue(
        self,
        run_id: str,
        event_key: str,
        kind: str,
        *,
        subject: str = "",
        payload: dict[str, Any] | None = None,
        actor: str = "system",
    ) -> ReworkOutboxRow:
        existing = (
            await self.session.execute(
                select(ReworkOutboxRow).where(
                    ReworkOutboxRow.run_id == run_id,
                    ReworkOutboxRow.event_key == event_key,
                )
            )
        ).scalars().first()
        if existing is not None:
            return existing
        row = ReworkOutboxRow(
            run_id=run_id,
            event_key=event_key,
            seq=0,
            kind=kind,
            subject=subject,
            actor=actor,
            payload=dict(payload or {}),
            status="pending",
        )
        self.session.add(row)
        try:
            await self.session.flush()
        except IntegrityError:
            # Another writer won the race; the unique key makes it harmless.
            await self.session.rollback()
            raise
        return row


async def deliver_pending(
    session: AsyncSession,
    bus: EventBus,
    *,
    run_id: str | None = None,
    limit: int = 100,
) -> int:
    stmt = select(ReworkOutboxRow).where(ReworkOutboxRow.status == "pending")
    if run_id:
        stmt = stmt.where(ReworkOutboxRow.run_id == run_id)
    stmt = stmt.order_by(ReworkOutboxRow.id).limit(limit)
    rows = (await session.execute(stmt)).scalars().all()
    delivered = 0
    for row in rows:
        event = await bus.emit(
            session,
            row.run_id,
            row.kind,
            row.subject,
            {**dict(row.payload or {}), "event_key": row.event_key},
            row.actor,
        )
        row.status = "delivered"
        row.seq = event.seq
        row.delivered_at = func.now()
        delivered += 1
    await session.flush()
    return delivered


async def pending_events(session: AsyncSession, run_id: str) -> int:
    count = (
        await session.execute(
            select(func.count(ReworkOutboxRow.id)).where(
                ReworkOutboxRow.run_id == run_id,
                ReworkOutboxRow.status == "pending",
            )
        )
    ).scalar()
    return int(count or 0)


async def mark_failed(session: AsyncSession, row_id: int, error: str) -> None:
    row = await session.get(ReworkOutboxRow, row_id)
    if row is None:
        return
    row.attempts += 1
    row.last_error = error[:2000]
    row.status = "failed"
    await session.flush()


__all__ = ["EventOutbox", "deliver_pending", "mark_failed", "pending_events"]
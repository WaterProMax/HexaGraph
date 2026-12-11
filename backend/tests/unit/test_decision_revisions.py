from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.discussion.decision import resolve_decision, submit_decision
from app.discussion.models import DiscussionBudget, DiscussionSession
from app.discussion.session_store import DiscussionSessionStore, InvalidStatus
from app.storage.db import make_engine, session_factory, sqlite_url
from app.storage.migrate import upgrade_database


@pytest.fixture
async def factory(tmp_path: Path):
    db = tmp_path / "p4-revisions.db"
    upgrade_database(db)
    engine = make_engine(sqlite_url(db))
    yield session_factory(engine)
    await engine.dispose()


def _record(*, max_rounds: int = 1) -> DiscussionSession:
    return DiscussionSession(
        session_id="s1",
        project_id="p1",
        leader_bot_id="leader",
        participant_bot_ids=["leader", "alice", "bob"],
        proposer_bot_ids=["alice", "bob"],
        status="converged_pending_human",
        current_round=1,
        budget=DiscussionBudget(
            max_rounds=max_rounds, max_tokens=None, max_wallclock_seconds=None
        ),
        requirement_snapshot_hash="hash",
        requirement_text="req",
    )


async def _store(factory, record: DiscussionSession) -> None:
    async with factory() as session:
        await DiscussionSessionStore(session).create(record)
        await session.commit()


async def _submit(factory, body: str = "# spec v1") -> None:
    async with factory() as session:
        await submit_decision(
            "s1", body, ["风险X"], actor_bot_id="leader", session=session
        )
        await session.commit()


async def _resolve(factory, decision: str, *, comment: str | None = None, mode: str | None = None):
    async with factory() as session:
        record = await resolve_decision(
            "s1",
            decision,
            comment,
            reopen_mode=mode,
            actor_bot_id="leader",
            bench=SimpleNamespace(),
            session=session,
        )
        await session.commit()
        return record


async def _get(factory) -> DiscussionSession:
    async with factory() as session:
        return await DiscussionSessionStore(session).get("s1")


@pytest.mark.asyncio
async def test_resynthesize_preserves_old_revision_body_and_sha(factory) -> None:
    await _store(factory, _record())
    await _submit(factory, "# spec v1")
    first = await _get(factory)
    assert first.decision_package is not None
    assert len(first.decision_revisions) == 1
    old_body = first.decision_revisions[0].package.body_md
    old_sha = first.decision_revisions[0].package.sha256

    requested = await _resolve(
        factory, "request_changes", comment="补充隐私说明", mode="resynthesize"
    )
    assert requested.status == "converged_pending_human"
    assert requested.decision_package is None
    assert requested.decision_revisions[0].status == "changes_requested"
    assert requested.decision_revisions[0].comment == "补充隐私说明"
    assert requested.decision_revisions[0].package.body_md == old_body
    assert requested.decision_revisions[0].package.sha256 == old_sha
    assert requested.checkpoint["synthesis_attempts"] == 0

    await _submit(factory, "# spec v2")
    second = await _get(factory)
    assert second.decision_package is not None
    assert second.decision_package.body_md == "# spec v2"
    assert [item.revision for item in second.decision_revisions] == [1, 2]
    assert second.decision_revisions[0].package.body_md == old_body
    assert second.decision_revisions[0].package.sha256 == old_sha
    assert second.decision_revisions[1].status == "pending"


@pytest.mark.asyncio
async def test_request_changes_requires_comment(factory) -> None:
    await _store(factory, _record())
    await _submit(factory)
    from app.discussion.decision import InvalidDecision

    with pytest.raises(InvalidDecision):
        await _resolve(factory, "request_changes", comment="  ", mode="resynthesize")


@pytest.mark.asyncio
async def test_revise_round_extends_round_budget_at_most_twice(factory) -> None:
    await _store(factory, _record(max_rounds=1))
    await _submit(factory)
    first = await _resolve(
        factory, "request_changes", comment="大改一轮", mode="revise_round"
    )
    assert first.status == "round_n_revise"
    assert first.current_round == 2
    assert first.effective_max_rounds() == 2
    assert len(first.human_round_extensions) == 1

    # Simulate the next convergence at the extended limit.
    async with factory() as session:
        store = DiscussionSessionStore(session)
        record = await store.get("s1")
        await store.save(
            record.model_copy(
                update={"status": "converged_pending_human", "decision_package": None}
            )
        )
        await session.commit()
    second = await _resolve(
        factory, "request_changes", comment="再大改一轮", mode="revise_round"
    )
    assert second.current_round == 3
    assert second.effective_max_rounds() == 3
    assert len(second.human_round_extensions) == 2

    async with factory() as session:
        store = DiscussionSessionStore(session)
        record = await store.get("s1")
        await store.save(
            record.model_copy(
                update={"status": "converged_pending_human", "decision_package": None}
            )
        )
        await session.commit()
    with pytest.raises(InvalidStatus, match="round_extension_limit"):
        await _resolve(
            factory, "request_changes", comment="第三次", mode="revise_round"
        )
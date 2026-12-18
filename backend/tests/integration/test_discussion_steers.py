from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.agents.runtime import RoleRegistry
from app.discussion import driver
from app.discussion.decision import submit_decision
from app.discussion.messages import LOG, message_item
from app.discussion.models import DecisionPackage, ReviewBallot
from app.discussion.session_store import DiscussionSessionStore
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.main import create_app
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.storage.models import DiscussionProposalRow, DiscussionReviewRow

async def _noop_run(_bench, _sid):
    return None


BODY = """### 1. 目标用户与痛点
期末周找不到座位。

### 2. 功能清单
- F-01 座位查询：查看空闲座位。

### 3. 验收标准
给定空闲座位，查询返回可用座位。

### 4. 非功能需求
本版不承诺额外指标。

### 5. 本版不做
不做跨校区。

### 6. 风险与待定
数据来源待定。
"""


def _bot_body(name: str) -> dict:
    return {
        "display_name": name,
        "role_template": "developer",
        "provider_ref": "dashscope",
        "model": "qwen-plus",
        "slot": "coder",
        "secret_ref": "DASHSCOPE_API_KEY",
    }


def _headers(bot_id: str) -> dict[str, str]:
    return {"X-Bot-Id": bot_id}


@pytest.fixture
def app(tmp_path):
    provider = ScriptedProvider()
    app = create_app()
    app.state.workbench = Workbench(
        Gateway(load_models(), provider, data_dir=tmp_path),
        RoleRegistry(load_roles()),
        tmp_path,
    )
    app.state.provider = provider
    return app


def _client(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test")


async def _create_bot(client: AsyncClient, name: str) -> str:
    res = await client.post("/api/bots", json=_bot_body(name))
    assert res.status_code == 201, res.text
    return res.json()["bot_id"]


async def _add_member(client: AsyncClient, project_id: str, bot_id: str, leader: bool = False) -> None:
    res = await client.post(
        f"/api/projects/{project_id}/memberships",
        json={"bot_id": bot_id, "role_in_project": "dev", "is_leader": leader},
    )
    assert res.status_code == 201, res.text


async def _setup(app, names: list[str]):
    bench = app.state.workbench
    project_id = bench.create_project("P1")["id"]
    client = _client(app)
    bots = [await _create_bot(client, name) for name in names]
    await _add_member(client, project_id, bots[0], leader=True)
    for bot_id in bots[1:]:
        await _add_member(client, project_id, bot_id)
    res = await client.post(
        f"/api/projects/{project_id}/discussion-sessions",
        json={
            "leader_bot_id": bots[0],
            "participant_bot_ids": bots,
            "requirement_snapshot": "做一个期末周自习座位预约系统",
        },
        headers=_headers(bots[0]),
    )
    assert res.status_code == 201, res.text
    session_id = res.json()["session_id"]
    async with bench.db_session() as db:
        store = DiscussionSessionStore(db)
        record = await store.get_locked(session_id)
        await store.save(record.model_copy(update={"protocol_version": 1}))
        await db.commit()
    return client, bots, project_id, session_id


async def _get(bench, session_id: str):
    async with bench.db_session() as session:
        return await DiscussionSessionStore(session).get(session_id)


async def _save(bench, record) -> None:
    async with bench.db_session() as session:
        await DiscussionSessionStore(session).save(record)
        await session.commit()


async def _messages(bench, session_id: str) -> list[dict]:
    async with bench.db_session() as session:
        rows = await LOG.after(session, session_id, 0)
        return [message_item(row) for row in rows]


async def _seed_round(bench, session_id: str, *, status: str = "round1_independent") -> None:
    record = await _get(bench, session_id)
    await _save(bench, record.model_copy(update={"status": status, "current_round": 1}))


async def _add_proposal(bench, session_id: str, bot_id: str, round_no: int = 1, payload: dict | None = None) -> str:
    async with bench.db_session() as session:
        row = DiscussionProposalRow(
            proposal_id=f"p-{bot_id}",
            session_id=session_id,
            author_bot_id=bot_id,
            round=round_no,
            sealed=0,
            body_md=BODY,
            payload=payload or {},
        )
        session.add(row)
        await session.commit()
    return row.proposal_id


DISSENT = "F-02 的验收口径需要降级为逻辑正确性验证。"


async def _add_review(
    bench,
    session_id: str,
    reviewer_id: str,
    proposal_id: str,
    dissent: list[str] | None = None,
) -> None:
    ballot = ReviewBallot(
        reviewer_bot_id=reviewer_id,
        proposal_id=proposal_id,
        scores={"value": 5},
        score_justification={"value": "ok"},
        hard_gate_results={
            "coverage": True,
            "conflicts_closed_or_recorded": True,
            "evidence_complete": True,
        },
        dissent_items=dissent or [],
    )
    async with bench.db_session() as session:
        session.add(
            DiscussionReviewRow(
                review_id=f"r-{reviewer_id}-{proposal_id}",
                session_id=session_id,
                reviewer_bot_id=reviewer_id,
                proposal_id=proposal_id,
                payload=ballot.model_dump(),
            )
        )
        await session.commit()


@pytest.mark.asyncio
async def test_supplement_before_start_appends_without_conductor(app):
    bench = app.state.workbench
    client, bots, _project, session_id = await _setup(app, ["Leader", "Alice"])

    res = await client.post(
        f"/api/discussion-sessions/{session_id}/supplement",
        json={"text": "先只做 Web，不要私信"},
        headers=_headers(bots[0]),
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["steer"]["action"] == "append"
    assert body["steer"]["instruction"] == "先只做 Web，不要私信"

    assert app.state.provider.calls == []
    record = await _get(bench, session_id)
    assert record.status == "draft"
    assert record.conductor_revision == 1
    assert len(record.steers) == 1

    events = [m["payload"].get("event") for m in await _messages(bench, session_id)]
    assert "supplement_user" in events
    assert "supplement_conductor" in events


@pytest.mark.asyncio
async def test_append_instruction_is_injected_into_next_prompt(app, monkeypatch):
    bench = app.state.workbench
    client, bots, _project, session_id = await _setup(app, ["Leader", "Alice"])
    await _seed_round(bench, session_id)
    app.state.provider.push(
        {"action": "append", "instruction": "之后的方案不要包含站内私信。", "reason": "用户排除了私信"}
    )
    monkeypatch.setattr(driver, "is_running", lambda _bench, _sid: True)

    res = await client.post(
        f"/api/discussion-sessions/{session_id}/supplement",
        json={"text": "不要做私信"},
        headers=_headers(bots[0]),
    )
    assert res.status_code == 200, res.text
    assert res.json()["steer"]["action"] == "append"

    record = await _get(bench, session_id)
    assert record.conductor_revision == 1
    _bot, messages = await driver._proposal_messages(bench, record, bots[1], revise=False)
    user = messages[1]["content"]
    assert "conductor_instruction" in user
    assert "之后的方案不要包含站内私信。" in user


@pytest.mark.asyncio
async def test_all_steers_stay_in_the_next_prompt(app):
    bench = app.state.workbench
    _client, bots, _project, session_id = await _setup(app, ["Leader", "Alice"])
    await _seed_round(bench, session_id)
    record = await _get(bench, session_id)
    await _save(
        bench,
        record.model_copy(
            update={
                "conductor_revision": 2,
                "steers": [
                    {"id": "s1", "instruction": "第一轮：只做 Web。", "user_text": "只做 Web"},
                    {"id": "s2", "instruction": "第二轮：不做私信。", "user_text": "不做私信"},
                ],
            }
        ),
    )

    record = await _get(bench, session_id)
    _bot, messages = await driver._proposal_messages(bench, record, bots[1], revise=False)
    user = messages[1]["content"]
    assert "第一轮：只做 Web。" in user
    assert "第二轮：不做私信。" in user


@pytest.mark.asyncio
async def test_inflight_proposal_becomes_stale_after_steer(app):
    bench = app.state.workbench
    _client_, bots, _project, session_id = await _setup(app, ["Leader", "Alice"])
    await _seed_round(bench, session_id)
    record = await _get(bench, session_id)
    await _save(
        bench,
        record.model_copy(
            update={
                "conductor_revision": 1,
                "steers": [{"id": "s1", "action": "revise_remaining", "instruction": "x"}],
            }
        ),
    )

    ok = await driver._submit_generated(bench, session_id, bots[1], BODY, False, 1, start_revision=0)
    assert ok is True

    async with bench.db_session() as session:
        rows = list((await session.execute(select(DiscussionProposalRow))).scalars())
    assert len(rows) == 1
    assert rows[0].payload.get("stale") is True
    assert rows[0].payload.get("steer_id") == "s1"
    proposals = [m for m in await _messages(bench, session_id) if m["kind"] == "proposal"]
    assert proposals[-1]["payload"]["stale"] is True


@pytest.mark.asyncio
async def test_append_keeps_inflight_proposal_valid(app):
    bench = app.state.workbench
    _client_, bots, _project, session_id = await _setup(app, ["Leader", "Alice"])
    await _seed_round(bench, session_id)
    record = await _get(bench, session_id)
    await _save(
        bench,
        record.model_copy(
            update={
                "conductor_revision": 1,
                "steers": [{"id": "s2", "action": "append", "instruction": "x"}],
            }
        ),
    )

    ok = await driver._submit_generated(bench, session_id, bots[1], BODY, False, 1, start_revision=0)
    assert ok is True

    async with bench.db_session() as session:
        rows = list((await session.execute(select(DiscussionProposalRow))).scalars())
    assert len(rows) == 1
    assert not (rows[0].payload or {}).get("stale")
    proposals = [m for m in await _messages(bench, session_id) if m["kind"] == "proposal"]
    assert proposals[-1]["payload"]["stale"] is False


@pytest.mark.asyncio
async def test_rerun_round_marks_round_stale_and_reopens(app, monkeypatch):
    bench = app.state.workbench
    client, bots, _project, session_id = await _setup(app, ["Leader", "Alice"])
    await _seed_round(bench, session_id, status="cross_review")
    await _add_proposal(bench, session_id, bots[0])
    await _add_proposal(bench, session_id, bots[1])
    app.state.provider.push({"action": "rerun_round", "instruction": "按 Web-only 重写。", "reason": "冲突"})
    monkeypatch.setattr(driver, "is_running", lambda _bench, _sid: True)
    monkeypatch.setattr(driver, "run_session", _noop_run)

    res = await client.post(
        f"/api/discussion-sessions/{session_id}/supplement",
        json={"text": "不要私信，只做 Web"},
        headers=_headers(bots[0]),
    )
    assert res.status_code == 200, res.text
    assert res.json()["steer"]["action"] == "rerun_round"

    async with bench.db_session() as session:
        rows = list((await session.execute(select(DiscussionProposalRow))).scalars())
    assert len(rows) == 2
    assert all((row.payload or {}).get("stale") is True for row in rows)
    record = await _get(bench, session_id)
    assert record.status == "round_n_revise"
    assert record.conductor_revision == 1


@pytest.mark.asyncio
async def test_conductor_failure_keeps_session_and_returns_502(app, monkeypatch):
    bench = app.state.workbench
    client, bots, _project, session_id = await _setup(app, ["Leader", "Alice"])
    await _seed_round(bench, session_id)
    monkeypatch.setattr(driver, "is_running", lambda _bench, _sid: True)
    app.state.provider.push("不是 JSON")
    app.state.provider.push("还不是 JSON")

    res = await client.post(
        f"/api/discussion-sessions/{session_id}/supplement",
        json={"text": "不要做私信"},
        headers=_headers(bots[0]),
    )
    assert res.status_code == 502, res.text
    record = await _get(bench, session_id)
    assert record.conductor_revision == 0
    assert record.steers == []
    assert record.status == "round1_independent"


@pytest.mark.asyncio
async def test_secret_in_supplement_rejected_without_conductor(app, monkeypatch):
    bench = app.state.workbench
    client, bots, _project, session_id = await _setup(app, ["Leader", "Alice"])
    await _seed_round(bench, session_id)
    monkeypatch.setattr(driver, "is_running", lambda _bench, _sid: True)

    res = await client.post(
        f"/api/discussion-sessions/{session_id}/supplement",
        json={"text": "我的 key 是 sk-1234567890abcdef1234567890"},
        headers=_headers(bots[0]),
    )
    assert res.status_code == 400, res.text
    assert app.state.provider.calls == []
    record = await _get(bench, session_id)
    assert record.conductor_revision == 0


@pytest.mark.asyncio
async def test_approved_session_rejects_supplement(app):
    bench = app.state.workbench
    client, bots, _project, session_id = await _setup(app, ["Leader", "Alice"])
    record = await _get(bench, session_id)
    await _save(bench, record.model_copy(update={"status": "approved"}))

    res = await client.post(
        f"/api/discussion-sessions/{session_id}/supplement",
        json={"text": "再加一条"},
        headers=_headers(bots[0]),
    )
    assert res.status_code == 409
    record = await _get(bench, session_id)
    assert record.conductor_revision == 0

@pytest.mark.asyncio
async def test_supplement_at_approval_clears_decision_package(app, monkeypatch):
    bench = app.state.workbench
    client, bots, _project, session_id = await _setup(app, ["Leader", "Alice"])
    await _seed_round(bench, session_id, status="converged_pending_human")
    await _add_proposal(bench, session_id, bots[0])

    async with bench.db_session() as session:
        from app.discussion.models import DecisionPackage
        from app.discussion.session_store import DiscussionSessionStore

        store = DiscussionSessionStore(session)
        record = await store.get_locked(session_id)
        package = DecisionPackage(
            decision_id="d1",
            session_id=session_id,
            requirement_snapshot_hash=record.requirement_snapshot_hash,
            proposal_ids=["p-Leader"],
            dissent_items=[],
            hard_gate_summary={},
            body_md="# spec",
            sha256="x",
        )
        await store.save(record.model_copy(update={"decision_package": package}))
        await session.commit()

    app.state.provider.push({"action": "append", "instruction": "只能学生参与，不要社会人员。", "reason": "范围收紧"})
    monkeypatch.setattr(driver, "is_running", lambda _bench, _sid: False)
    monkeypatch.setattr(driver, "run_session", _noop_run)

    res = await client.post(
        f"/api/discussion-sessions/{session_id}/supplement",
        json={"text": "只能学生参与，不要社会人员"},
        headers=_headers(bots[0]),
    )
    assert res.status_code == 200, res.text
    record = await _get(bench, session_id)
    assert record.decision_package is None
    assert record.conductor_revision == 1
    assert record.status == "converged_pending_human"


@pytest.mark.asyncio
async def test_supplement_at_approval_rerun_reopens_round(app, monkeypatch):
    bench = app.state.workbench
    client, bots, _project, session_id = await _setup(app, ["Leader", "Alice"])
    await _seed_round(bench, session_id, status="converged_pending_human")
    await _add_proposal(bench, session_id, bots[0])
    async with bench.db_session() as session:
        from app.discussion.models import DecisionPackage
        from app.discussion.session_store import DiscussionSessionStore

        store = DiscussionSessionStore(session)
        record = await store.get_locked(session_id)
        package = DecisionPackage(
            decision_id="d1",
            session_id=session_id,
            requirement_snapshot_hash=record.requirement_snapshot_hash,
            proposal_ids=["p-Leader"],
            dissent_items=[],
            hard_gate_summary={},
            body_md="# spec",
            sha256="x",
        )
        await store.save(record.model_copy(update={"decision_package": package}))
        await session.commit()

    app.state.provider.push({"action": "rerun_round", "instruction": "按学生限定重写。", "reason": "冲突"})
    monkeypatch.setattr(driver, "is_running", lambda _bench, _sid: False)
    monkeypatch.setattr(driver, "run_session", _noop_run)

    res = await client.post(
        f"/api/discussion-sessions/{session_id}/supplement",
        json={"text": "只能学生，不要社会人员"},
        headers=_headers(bots[0]),
    )
    assert res.status_code == 200, res.text
    assert res.json()["steer"]["action"] == "rerun_round"
    record = await _get(bench, session_id)
    assert record.status == "round_n_revise"
    async with bench.db_session() as session:
        rows = list((await session.execute(select(DiscussionProposalRow))).scalars())
    assert rows and all((row.payload or {}).get("stale") is True for row in rows)


@pytest.mark.asyncio
async def test_wizard_supplement_marks_current_dissent_resolved(app, monkeypatch):
    bench = app.state.workbench
    client, bots, _project, session_id = await _setup(app, ["Leader", "Alice"])
    await _seed_round(bench, session_id, status="converged_pending_human")
    proposal_id = await _add_proposal(bench, session_id, bots[0])
    await _add_review(bench, session_id, bots[0], proposal_id, dissent=[DISSENT])
    record = await _get(bench, session_id)
    package = DecisionPackage(
        decision_id="d1",
        session_id=session_id,
        requirement_snapshot_hash=record.requirement_snapshot_hash,
        proposal_ids=[proposal_id],
        dissent_items=[DISSENT],
        hard_gate_summary={},
        body_md="# spec",
        sha256="x",
    )
    await _save(bench, record.model_copy(update={"decision_package": package}))

    app.state.provider.push({"action": "append", "instruction": "逐条按用户要求修订。", "reason": "逐条确认"})
    monkeypatch.setattr(driver, "is_running", lambda _bench, _sid: False)
    monkeypatch.setattr(driver, "run_session", _noop_run)

    res = await client.post(
        f"/api/discussion-sessions/{session_id}/supplement",
        json={"text": "未解决分歧处理意见：1. 按逻辑正确性交付。", "resolve_dissent": True},
        headers=_headers(bots[0]),
    )
    assert res.status_code == 200, res.text
    record = await _get(bench, session_id)
    assert record.decision_package is None
    assert record.steers[-1]["resolved_dissent_items"] == [DISSENT]


@pytest.mark.asyncio
async def test_submit_decision_drops_resolved_review_dissent(app):
    bench = app.state.workbench
    _client, bots, _project, session_id = await _setup(app, ["Leader", "Alice"])
    await _seed_round(bench, session_id, status="converged_pending_human")
    proposal_id = await _add_proposal(bench, session_id, bots[0])
    await _add_review(bench, session_id, bots[0], proposal_id, dissent=[DISSENT])
    record = await _get(bench, session_id)
    await _save(
        bench,
        record.model_copy(
            update={
                "steers": [
                    {
                        "id": "s1",
                        "instruction": "按用户意见修订。",
                        "resolved_dissent_items": [DISSENT],
                    }
                ]
            }
        ),
    )

    async with bench.db_session() as session:
        package = await submit_decision(
            session_id,
            "# spec\n\n## 还没定的问题\n\n无",
            [],
            actor_bot_id=bots[0],
            session=session,
        )
        await session.commit()

    assert package.dissent_items == []


@pytest.mark.asyncio
async def test_leader_materials_hide_resolved_dissent(app):
    bench = app.state.workbench
    _client, bots, _project, session_id = await _setup(app, ["Leader", "Alice"])
    await _seed_round(bench, session_id, status="converged_pending_human")
    proposal_id = await _add_proposal(bench, session_id, bots[0])
    await _add_review(bench, session_id, bots[0], proposal_id, dissent=[DISSENT])
    record = await _get(bench, session_id)
    await _save(
        bench,
        record.model_copy(
            update={
                "steers": [
                    {
                        "id": "s1",
                        "instruction": "按用户意见修订。",
                        "resolved_dissent_items": [DISSENT],
                    }
                ]
            }
        ),
    )

    record = await _get(bench, session_id)
    blocks, unresolved = await driver._leader_materials(bench, record)
    joined = "\n".join(blocks)
    assert unresolved == []
    assert '<资料 name="未解决分歧">' not in joined
    score_block = next(block for block in blocks if 'name="评分与硬门槛"' in block)
    assert DISSENT not in score_block


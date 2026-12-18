from __future__ import annotations

import asyncio
import json
import time

import pytest
from httpx import ASGITransport, AsyncClient

from app.agents.runtime import RoleRegistry
from app.discussion import driver
from app.discussion.decision import resolve_decision
from app.discussion.messages import LOG, message_item
from app.discussion.session_store import DiscussionSessionStore
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.main import create_app
from app.services.runtime import Workbench
from app.settings import load_models, load_roles

LEADER_BODY = "LEADER-BODY-MARKER 目标用户是期末周找不到座位的学生。"
ALICE_BODY = "ALICE-BODY-MARKER 目标用户是图书馆管理员。"


def _bot_body(name: str, role_template: str = "developer") -> dict:
    return {
        "display_name": name,
        "role_template": role_template,
        "provider_ref": "dashscope",
        "model": "qwen-plus",
        "slot": "coder",
        "secret_ref": "DASHSCOPE_API_KEY",
    }


def _headers(bot_id: str) -> dict[str, str]:
    return {"X-Bot-Id": bot_id}


def _proposal(marker: str) -> str:
    return f"""### 1. 目标用户与痛点
{marker} 现有做法靠人工占座，体验不稳定。

### 2. 功能清单
- F-01 座位查询：查看空闲座位。验收要点：列表返回可用座位。
- F-02 预约：选定时间段预约。验收要点：冲突时拒绝。

### 3. 验收标准
给定空闲座位，当用户预约，则生成一条预约记录。

### 4. 非功能需求
本版不承诺额外非功能指标。

### 5. 本版不做
不做跨校区。

### 6. 风险与待定
座位数据来源待定。
"""


def _review(
    value: int = 4,
    feasibility: int = 4,
    testability: int = 4,
    clarity: int = 4,
    *,
    gates: bool = True,
    dissent: list[str] | None = None,
) -> dict:
    return {
        "scores": {
            "value": value,
            "feasibility": feasibility,
            "testability": testability,
            "clarity": clarity,
        },
        "score_justification": {
            "value": "F-01 痛点明确，范围聚焦。",
            "feasibility": "F-02 依赖座位数据，资料没有说明来源。",
            "testability": "验收要点可判定。",
            "clarity": "F-01 编号连续，结构完整。",
        },
        "hard_gate_results": {
            "coverage": gates,
            "conflicts_closed_or_recorded": gates,
            "evidence_complete": gates,
        },
        "dissent_items": dissent or [],
    }


def _uneven_review(score: int) -> dict:
    review = _review(
        value=score, feasibility=score, testability=score, clarity=score
    )
    review["hard_gate_results"]["evidence_complete"] = False
    return review


def _post_review(
    *,
    approved: bool = True,
    issues: list[dict] | None = None,
    notes: list[str] | None = None,
    summary: str = "终稿可交付。",
) -> dict:
    return {
        "approved": approved,
        "blocking_issues": issues or [],
        "non_blocking_notes": notes or [],
        "dimension_verdicts": {"feasibility": "pass", "testability": "pass"},
        "summary": summary,
    }


def _leader_reply(
    *,
    ok: bool = True,
    reason: str = "六个部分齐全。",
    dissent: list[str] | None = None,
    authors: list[str] | None = None,
) -> str:
    sources = authors or ["Leader", "Alice"]
    feature_sources = "、".join(f"方案 {name} 的 F-01" for name in sources)
    second_sources = "、".join(f"方案 {name} 的 F-02" for name in sources)
    open_items = dissent or ["座位数据来源待定。"]
    open_section = "\n".join(f"- {item}" for item in open_items)
    spec = (
        "## 概述\n自习座位预约系统，解决期末周抢座问题。\n\n"
        "## 功能列表\n"
        f"- F-01 座位查询：来源：{feature_sources}。\n"
        f"- F-02 预约：来源：{second_sources}。\n\n"
        "## 本版不做\n不做跨校区。\n\n"
        "## 验收标准\n给定空闲座位，当用户预约，则生成预约记录。\n\n"
        "## 非功能需求\n本版不承诺额外非功能指标。\n\n"
        f"## 还没定的问题\n{open_section}\n"
    )
    verdict = {
        "ok": ok,
        "reason": reason,
        "dissent_items": dissent or [],
    }
    return spec + "\n```json\n" + json.dumps(verdict, ensure_ascii=False) + "\n```"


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
    return AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    )


async def _create_bot(
    client: AsyncClient, name: str, role_template: str = "developer"
) -> str:
    res = await client.post("/api/bots", json=_bot_body(name, role_template))
    assert res.status_code == 201, res.text
    return res.json()["bot_id"]


async def _add_member(client: AsyncClient, project_id: str, bot_id: str, leader: bool = False) -> None:
    res = await client.post(
        f"/api/projects/{project_id}/memberships",
        json={"bot_id": bot_id, "role_in_project": "dev", "is_leader": leader},
    )
    assert res.status_code == 201, res.text


async def _create_session(
    client: AsyncClient,
    project_id: str,
    leader: str,
    participants: list[str],
    **overrides,
):
    body = {
        "leader_bot_id": leader,
        "participant_bot_ids": participants,
        "requirement_snapshot": "做一个期末周自习座位预约系统",
    }
    body.update(overrides)
    response = await client.post(
        f"/api/projects/{project_id}/discussion-sessions",
        json=body,
        headers=_headers(leader),
    )
    if response.status_code == 201:
        bench = client._transport.app.state.workbench
        async with bench.db_session() as db:
            store = DiscussionSessionStore(db)
            record = await store.get_locked(response.json()["session_id"])
            await store.save(record.model_copy(update={"protocol_version": 1}))
            await db.commit()
    return response


async def _setup(
    app,
    names: list[str],
    *,
    budget: dict | None = None,
    roles: list[str] | None = None,
):
    bench = app.state.workbench
    project_id = bench.create_project("P1")["id"]
    client = _client(app)
    role_list = roles or ["developer"] * len(names)
    bots = [
        await _create_bot(client, name, role_list[index])
        for index, name in enumerate(names)
    ]
    await _add_member(client, project_id, bots[0], leader=True)
    for bot_id in bots[1:]:
        await _add_member(client, project_id, bot_id)
    overrides = {"budget": budget} if budget is not None else {}
    created = await _create_session(client, project_id, bots[0], bots, **overrides)
    assert created.status_code == 201, created.text
    return client, bots, project_id, created.json()["session_id"]


async def _get(bench, session_id: str):
    async with bench.db_session() as session:
        return await DiscussionSessionStore(session).get(session_id)


async def _messages(bench, session_id: str) -> list[dict]:
    async with bench.db_session() as session:
        rows = await LOG.after(session, session_id, 0)
        return [message_item(row) for row in rows]


async def _wait(bench, session_id: str, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while driver.is_running(bench, session_id) and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    assert not driver.is_running(bench, session_id), "driver did not finish"


def _payload_text(messages: list[dict]) -> str:
    return "\n".join(
        json.dumps(message.get("payload") or {}, ensure_ascii=False)
        for message in messages
    )


@pytest.mark.asyncio
async def test_one_round_converges_and_leader_submits(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, bots, _project_id, session_id = await _setup(app, ["Leader", "Alice"])
    try:
        provider.push(_proposal(LEADER_BODY))
        provider.push(_proposal(ALICE_BODY))
        # Work items: leader reviews Alice, then Alice reviews Leader.
        provider.push(_review(value=4, feasibility=4, testability=4, clarity=4))
        provider.push(_review(value=4, feasibility=4, testability=3, clarity=4))
        provider.push(_leader_reply())

        await driver.run_session(bench, session_id)
        await _wait(bench, session_id)
    finally:
        await client.aclose()

    record = await _get(bench, session_id)
    assert record is not None
    assert record.status == "converged_pending_human"
    assert record.decision_package is not None
    assert "功能列表" in record.decision_package.body_md
    assert record.participant_bot_ids == bots

    messages = await _messages(bench, session_id)
    kinds = [message["kind"] for message in messages]
    assert kinds.count("proposal") == 2
    assert kinds.count("review") == 2
    assert kinds.count("leader") == 1
    proposal_messages = [m for m in messages if m["kind"] == "proposal"]
    assert all(m["payload"]["truncated"] is False for m in proposal_messages)
    assert all(m["payload"]["round"] == 1 for m in proposal_messages)
    leader_message = next(m for m in messages if m["kind"] == "leader")
    assert leader_message["payload"]["action"] == "submit"

    payload_text = _payload_text(messages)
    assert "LEADER-BODY-MARKER" not in payload_text
    assert "ALICE-BODY-MARKER" not in payload_text

    leader_calls = [
        call
        for call in provider.calls
        if "需求规格综合与自查" in call["messages"][0]["content"]
    ]
    assert len(leader_calls) == 1
    synthesis_user = leader_calls[0]["messages"][-1]["content"]
    assert "LEADER-BODY-MARKER" in synthesis_user
    assert "ALICE-BODY-MARKER" in synthesis_user

@pytest.mark.asyncio
async def test_wide_spread_revises_then_converges_in_second_round(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, _bots, _project_id, session_id = await _setup(app, ["Leader", "Alice", "Bob"])
    try:
        provider.push(_proposal(LEADER_BODY))
        provider.push(_proposal(ALICE_BODY))
        # Round 1: average total 12 vs 19 -> spread 7 > 2, so another round.
        provider.push(_review(value=3, feasibility=3, testability=3, clarity=3))
        provider.push(_review(value=5, feasibility=5, testability=5, clarity=4))
        # Round 2 revised proposals.
        provider.push(_proposal(LEADER_BODY + " 第二版"))
        provider.push(_proposal(ALICE_BODY + " 第二版"))
        provider.push(_review(value=4, feasibility=4, testability=4, clarity=3))
        provider.push(_review(value=4, feasibility=4, testability=4, clarity=4))
        provider.push(_leader_reply(authors=["Alice", "Bob"]))

        await driver.run_session(bench, session_id)
        await _wait(bench, session_id)
    finally:
        await client.aclose()

    record = await _get(bench, session_id)
    assert record is not None
    assert record.current_round == 2
    assert record.status == "converged_pending_human"
    assert record.decision_package is not None

    messages = await _messages(bench, session_id)
    rounds = [m["round"] for m in messages if m["kind"] == "proposal"]
    assert rounds == [1, 1, 2, 2]
    round_started = [
        m
        for m in messages
        if m["kind"] == "system" and m["payload"]["event"] == "round_started"
    ]
    assert [m["round"] for m in round_started] == [1, 2]

    revise_calls = [
        call
        for call in provider.calls
        if "（修改轮）" in call["messages"][0]["content"]
    ]
    assert revise_calls
    for call in revise_calls:
        user = call["messages"][-1]["content"]
        assert "你的上一版方案" in user
        assert "他人方案" in user
        assert "你收到的评审" in user


@pytest.mark.asyncio
async def test_old_round_dissent_does_not_force_lint_retry(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, _bots, _project_id, session_id = await _setup(
        app, ["Leader", "Alice", "Bob"]
    )
    old_dissent = "第一轮已修复的分歧：是否支持跨校区。"
    try:
        provider.push(_proposal(LEADER_BODY))
        provider.push(_proposal(ALICE_BODY))
        # Round 1 fails convergence on spread and records a dissent.
        provider.push(
            _review(value=3, feasibility=3, testability=3, clarity=3, dissent=[old_dissent])
        )
        provider.push(_review(value=5, feasibility=5, testability=5, clarity=4))
        # Round 2 is clean: the dissent is gone from every fresh ballot.
        provider.push(_proposal(LEADER_BODY + " 第二版"))
        provider.push(_proposal(ALICE_BODY + " 第二版"))
        provider.push(_review())
        provider.push(_review())
        provider.push(_leader_reply(authors=["Alice", "Bob"]))
        await driver.run_session(bench, session_id)
        await _wait(bench, session_id)
    finally:
        await client.aclose()

    record = await _get(bench, session_id)
    assert record.current_round == 2
    assert record.status == "converged_pending_human"
    assert record.decision_package is not None
    assert record.checkpoint["synthesis_attempts"] == 1
    assert old_dissent not in record.decision_package.dissent_items
    messages = await _messages(bench, session_id)
    assert not any(
        message["payload"].get("event") == "leader_lint_retry"
        for message in messages
    )
    assert not any(
        message["payload"].get("event") == "leader_lint_failed"
        for message in messages
    )


@pytest.mark.asyncio
async def test_restart_with_exhausted_attempts_reuses_draft_without_placeholder(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, _bots, _project_id, session_id = await _setup(
        app, ["Leader", "Alice", "Bob"]
    )
    try:
        provider.push(_proposal(LEADER_BODY))
        provider.push(_proposal(ALICE_BODY))
        provider.push(_review())
        provider.push(_review())
        # Stop after reviews: converge, but do not run the Leader yet.
        assert await driver.step(bench, session_id)  # group
        assert await driver.step(bench, session_id)  # proposals
        assert await driver.step(bench, session_id)  # reviews + converge
    finally:
        await client.aclose()

    spec, verdict = driver._parse_leader_output(
        _leader_reply(authors=["Alice", "Bob"])
    )
    assert verdict is not None
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        locked = await store.get_locked(session_id)
        checkpoint = dict(locked.checkpoint or {})
        checkpoint.update(
            {
                "synthesis_attempts": 3,
                "synthesis_stage": "synthesizing",
                "synthesis_draft": {"round": 1, "spec": spec, "verdict": verdict},
            }
        )
        await store.save(locked.model_copy(update={"checkpoint": checkpoint}))
        await session.commit()

    await driver.run_session(bench, session_id)
    await _wait(bench, session_id)

    record = await _get(bench, session_id)
    assert record.status == "converged_pending_human"
    assert record.decision_package is not None
    assert record.decision_package.body_md == spec
    assert "（Leader 未输出可解析的规格）" not in record.decision_package.body_md
    assert record.checkpoint["synthesis_attempts"] == 3
    assert not any(
        "需求规格综合与自查" in call["messages"][0]["content"]
        for call in provider.calls
    )


@pytest.mark.asyncio
async def test_request_changes_resynthesizes_in_same_session_with_prior_revision(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, bots, _project_id, session_id = await _setup(app, ["Leader", "Alice"])
    try:
        provider.push(_proposal(LEADER_BODY))
        provider.push(_proposal(ALICE_BODY))
        provider.push(_review())
        provider.push(_review())
        provider.push(_leader_reply())
        await driver.run_session(bench, session_id)
        await _wait(bench, session_id)
        first = await _get(bench, session_id)
        assert first.decision_package is not None
        old_body = first.decision_package.body_md

        second = _leader_reply().replace(
            "自习座位预约系统，解决期末周抢座问题。",
            "自习座位预约系统 v2：补充隐私保留说明。",
        )
        provider.push(second)
        resolved = await client.post(
            f"/api/discussion-sessions/{session_id}/resolve",
            json={
                "decision": "request_changes",
                "comment": "补充隐私保留期限",
                "reopen_mode": "resynthesize",
            },
            headers=_headers(bots[0]),
        )
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["decision_package"] is None
        await _wait(bench, session_id)
    finally:
        await client.aclose()

    record = await _get(bench, session_id)
    assert record.status == "converged_pending_human"
    assert record.decision_package is not None
    assert [item.revision for item in record.decision_revisions] == [1, 2]
    assert record.decision_revisions[0].package.body_md == old_body
    assert record.decision_revisions[0].status == "changes_requested"
    assert "v2" in record.decision_package.body_md
    assert record.checkpoint["synthesis_attempts"] == 1

    leader_calls = [
        call
        for call in provider.calls
        if "需求规格综合与自查" in call["messages"][0]["content"]
    ]
    assert len(leader_calls) == 2
    last_user = leader_calls[-1]["messages"][-1]["content"]
    assert "上一版规格" in last_user
    assert "补充隐私保留期限" in last_user
    assert "自习座位预约系统" in last_user


@pytest.mark.asyncio
async def test_request_changes_revise_round_starts_extended_round(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, bots, _project_id, session_id = await _setup(
        app, ["Leader", "Alice"], budget={"max_rounds": 1, "score_gap_threshold": 2.0}
    )
    try:
        provider.push(_proposal(LEADER_BODY))
        provider.push(_proposal(ALICE_BODY))
        provider.push(_review())
        provider.push(_review())
        provider.push(_leader_reply())
        await driver.run_session(bench, session_id)
        await _wait(bench, session_id)

        resolved = await client.post(
            f"/api/discussion-sessions/{session_id}/resolve",
            json={
                "decision": "request_changes",
                "comment": "整体重做一轮",
                "reopen_mode": "revise_round",
            },
            headers=_headers(bots[0]),
        )
        assert resolved.status_code == 200, resolved.text
        payload = resolved.json()
        assert payload["status"] == "round_n_revise"
        assert payload["current_round"] == 2
        assert len(payload["human_round_extensions"]) == 1
        assert payload["budget"]["max_rounds"] == 1
        # Stop the freshly started round; the next proposal call has no script.
        await driver.pause_session(bench, session_id)
    finally:
        await client.aclose()

    record = await _get(bench, session_id)
    assert record.effective_max_rounds() == 2
    assert record.decision_revisions[0].status == "changes_requested"


@pytest.mark.asyncio
async def test_post_synthesis_review_runs_with_qa_and_backend(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, bots, _project_id, session_id = await _setup(
        app, ["Leader", "Bob", "Alice"], roles=["leader", "backend", "qa"]
    )
    try:
        provider.push(_proposal(LEADER_BODY))
        provider.push(_proposal(ALICE_BODY))
        provider.push(_review())
        provider.push(_review())
        provider.push(_leader_reply(authors=["Bob", "Alice"]))
        provider.push(_post_review())
        provider.push(_post_review())
        await driver.run_session(bench, session_id)
        await _wait(bench, session_id)
    finally:
        await client.aclose()

    record = await _get(bench, session_id)
    assert record.status == "converged_pending_human"
    assert record.decision_package is not None
    assert len(record.post_review_summary) == 2
    assert record.decision_revisions[0].lint_report is not None
    assert record.decision_revisions[0].lint_report["ok"] is True
    assert {item["reviewer_bot_id"] for item in record.post_review_summary} == {
        bots[1],
        bots[2],
    }
    messages = await _messages(bench, session_id)
    reviews = [
        m for m in messages if m["payload"].get("event") == "post_synthesis_review"
    ]
    assert len(reviews) == 1
    assert reviews[0]["payload"]["blocked"] is False
    post_calls = [
        call
        for call in provider.calls
        if "终稿独立评审" in call["messages"][0]["content"]
    ]
    assert len(post_calls) == 2


@pytest.mark.asyncio
async def test_post_review_high_risk_block_resynthesizes_then_passes(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, _bots, _project_id, session_id = await _setup(
        app, ["Leader", "Bob", "Alice"], roles=["leader", "backend", "qa"]
    )
    blocking = _post_review(
        approved=False,
        issues=[
            {
                "category": "missing_user_decision",
                "target": "F-02",
                "reason": "用户明确要求预约冲突拒绝，但终稿验收未体现。",
            }
        ],
        summary="阻塞",
    )
    try:
        provider.push(_proposal(LEADER_BODY))
        provider.push(_proposal(ALICE_BODY))
        provider.push(_review())
        provider.push(_review())
        provider.push(_leader_reply(authors=["Bob", "Alice"]))
        provider.push(blocking)  # qa blocks
        provider.push(_post_review())  # backend passes
        provider.push(_leader_reply(authors=["Bob", "Alice"]))
        provider.push(_post_review())  # qa passes after repair
        provider.push(_post_review())  # backend passes
        await driver.run_session(bench, session_id)
        await _wait(bench, session_id)
    finally:
        await client.aclose()

    record = await _get(bench, session_id)
    assert record.status == "converged_pending_human"
    assert record.decision_package is not None
    assert record.checkpoint["synthesis_attempts"] == 2
    messages = await _messages(bench, session_id)
    reviews = [
        m for m in messages if m["payload"].get("event") == "post_synthesis_review"
    ]
    assert [m["payload"]["blocked"] for m in reviews] == [True, False]
    assert reviews[0]["payload"]["issues"][0]["category"] == "missing_user_decision"


@pytest.mark.asyncio
async def test_post_review_blocks_share_global_attempt_cap(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, _bots, _project_id, session_id = await _setup(
        app, ["Leader", "Bob", "Alice"], roles=["leader", "backend", "qa"]
    )
    blocking = _post_review(
        approved=False,
        issues=[
            {
                "category": "internal_contradiction",
                "target": "验收标准",
                "reason": "验收与功能描述互相矛盾。",
            }
        ],
        summary="阻塞",
    )
    try:
        provider.push(_proposal(LEADER_BODY))
        provider.push(_proposal(ALICE_BODY))
        provider.push(_review())
        provider.push(_review())
        for _ in range(3):
            provider.push(_leader_reply(authors=["Bob", "Alice"]))
            provider.push(blocking)
            provider.push(_post_review())
        await driver.run_session(bench, session_id)
        await _wait(bench, session_id)
    finally:
        await client.aclose()

    record = await _get(bench, session_id)
    assert record.status == "converged_pending_human"
    assert record.decision_package is not None
    assert record.checkpoint["synthesis_attempts"] == 3
    assert record.checkpoint["synthesis_stage"] == "post_review_blocked"
    assert any(
        "终稿独立评审未通过" in item
        for item in record.decision_package.dissent_items
    )
    post_calls = [
        call
        for call in provider.calls
        if "终稿独立评审" in call["messages"][0]["content"]
    ]
    assert len(post_calls) == 6


@pytest.mark.asyncio
async def test_hollow_safe_ballot_is_rechecked_with_concrete_evidence(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, _bots, _project_id, session_id = await _setup(app, ["Leader", "Alice"])
    hollow = _review()
    hollow["score_justification"]["clarity"] = "结构清楚，内容完整。"
    concrete = _review()
    concrete["score_justification"]["clarity"] = "F-01 缺少失败路径边界，无法验证拒绝场景。"
    try:
        provider.push(_proposal(LEADER_BODY))
        provider.push(_proposal(ALICE_BODY))
        provider.push(hollow)
        provider.push(concrete)
        provider.push(_review())
        provider.push(_leader_reply())
        await driver.run_session(bench, session_id)
        await _wait(bench, session_id)
    finally:
        await client.aclose()

    record = await _get(bench, session_id)
    assert record.status == "converged_pending_human"
    review_calls = [
        call
        for call in provider.calls
        if "互评评委" in call["messages"][0]["content"]
    ]
    assert len(review_calls) == 3
    assert any(
        "空洞安全票检查未通过" in call["messages"][-1]["content"]
        for call in review_calls
    )
    messages = await _messages(bench, session_id)
    reviews = [m for m in messages if m["kind"] == "review"]
    assert len(reviews) == 2
    assert any(
        "F-01" in (m["payload"].get("summary") or "") for m in reviews
    )


@pytest.mark.asyncio
async def test_hollow_ballot_quality_retry_falls_back_to_first_valid_ballot(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, _bots, _project_id, session_id = await _setup(app, ["Leader", "Alice"])
    hollow = _review()
    hollow["score_justification"]["clarity"] = "结构清楚，内容完整。"
    hollow["score_justification"]["value"] = "结构清楚安全票。"
    try:
        provider.push(_proposal(LEADER_BODY))
        provider.push(_proposal(ALICE_BODY))
        provider.push(hollow)
        provider.push("不是 JSON")
        provider.push(_review())
        provider.push(_leader_reply())
        await driver.run_session(bench, session_id)
        await _wait(bench, session_id)
    finally:
        await client.aclose()

    record = await _get(bench, session_id)
    assert record.status == "converged_pending_human"
    messages = await _messages(bench, session_id)
    reviews = [m for m in messages if m["kind"] == "review"]
    assert len(reviews) == 2
    # The first hollow ballot is retained rather than losing the vote.
    assert any(
        "结构清楚" in (m["payload"].get("summary") or "") for m in reviews
    )


@pytest.mark.asyncio
async def test_standard_mode_excludes_leader_from_proposals_and_reviews(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, bots, _project_id, session_id = await _setup(
        app, ["Leader", "Alice", "Bob"]
    )
    try:
        provider.push(_proposal(ALICE_BODY))
        provider.push(_proposal(LEADER_BODY))
        provider.push(_review())
        provider.push(_review())
        provider.push(_leader_reply(authors=["Alice", "Bob"]))
        await driver.run_session(bench, session_id)
        await _wait(bench, session_id)
    finally:
        await client.aclose()

    record = await _get(bench, session_id)
    assert record.discussion_mode == "standard"
    assert record.proposer_bot_ids == bots[1:]
    assert record.status == "converged_pending_human"

    messages = await _messages(bench, session_id)
    proposal_authors = [m["bot_id"] for m in messages if m["kind"] == "proposal"]
    review_authors = [
        m["payload"]["reviewer_bot_id"] for m in messages if m["kind"] == "review"
    ]
    assert proposal_authors == bots[1:]
    assert set(review_authors) == set(bots[1:])
    assert bots[0] not in proposal_authors
    assert bots[0] not in review_authors
    assert len(review_authors) == 2


@pytest.mark.asyncio
async def test_two_bot_advisory_marks_mode_and_submits_after_one_round(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, bots, _project_id, session_id = await _setup(app, ["Leader", "Alice"])
    try:
        provider.push(_proposal(LEADER_BODY))
        provider.push(_proposal(ALICE_BODY))
        # Deliberately extreme spread: advisory mode still submits to a human.
        provider.push(_review(value=1, feasibility=1, testability=1, clarity=1))
        provider.push(_review(value=5, feasibility=5, testability=5, clarity=5))
        provider.push(_leader_reply())
        await driver.run_session(bench, session_id)
        await _wait(bench, session_id)
    finally:
        await client.aclose()

    record = await _get(bench, session_id)
    assert record.discussion_mode == "two_bot_advisory"
    assert record.current_round == 1
    assert record.status == "converged_pending_human"
    assert record.decision_package is not None

    messages = await _messages(bench, session_id)
    assert any(
        m["payload"].get("event") == "two_bot_advisory_mode"
        for m in messages
    )
    proposal_authors = [m["bot_id"] for m in messages if m["kind"] == "proposal"]
    assert set(proposal_authors) == set(bots)
    review_by_proposal: dict[str, int] = {}
    for message in messages:
        if message["kind"] != "review":
            continue
        proposal_id = message["payload"]["proposal_id"]
        review_by_proposal[proposal_id] = review_by_proposal.get(proposal_id, 0) + 1
    assert len(review_by_proposal) == 2
    assert all(count == 1 for count in review_by_proposal.values())
    assert not any(
        m["payload"].get("event") == "forced_submit" for m in messages
    )


@pytest.mark.asyncio
async def test_grouping_freezes_execution_snapshot_without_dimension_warning(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, bots, _project_id, session_id = await _setup(app, ["Leader", "Alice"])
    try:
        provider.push(_proposal(LEADER_BODY))
        provider.push(_proposal(ALICE_BODY))
        provider.push(_review())
        provider.push(_review())
        provider.push(_leader_reply())
        await driver.run_session(bench, session_id)
        await _wait(bench, session_id)

        record = await _get(bench, session_id)
        snapshot = record.execution_snapshot
        assert set(snapshot["participants"]) == set(bots)
        assert snapshot["participants"][bots[0]]["role_template"] == "developer"
        assert snapshot["participants"][bots[0]]["primary_dimension"] == "clarity"
        assert snapshot["prompts"]["leader_synthesis.md"]["version"] == 5
        assert len(snapshot["prompts"]["leader_synthesis.md"]["sha256"]) == 64
        assert "需求规格综合与自查" in snapshot["prompts"]["leader_synthesis.md"]["text"]
        assert set(record.tokens_by_phase) >= {
            "proposal",
            "review",
            "synthesis",
        }
        assert all(value >= 0 for value in record.tokens_by_phase.values())
        frozen = snapshot["participants"][bots[1]]

        patched = await client.patch(
            f"/api/bots/{bots[1]}",
            json={"role_template": "qa", "primary_dimension": "testability"},
        )
        assert patched.status_code == 200, patched.text
        reread = await _get(bench, session_id)
        assert reread.execution_snapshot["participants"][bots[1]] == frozen

        messages = await _messages(bench, session_id)
        assert not any(
            message["payload"].get("event") == "dimension_coverage_warning"
            for message in messages
        )
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_leader_lint_retry_repairs_and_rechecks_before_submit(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, _bots, _project_id, session_id = await _setup(app, ["Leader", "Alice"])
    broken = _leader_reply_with_features(
        [
            "- F-01 查看空位：学生可查看空位。来源：方案 Leader 的 F-01、方案 Alice 的 F-01。",
            "- F-02 上报空位：学生可上报空位。来源：方案 Leader 的 F-02、方案 Alice 的 F-02。",
        ]
    ).replace("## 概述\n自习座位预约系统。\n\n", "")
    try:
        provider.push(_proposal(LEADER_BODY))
        provider.push(_proposal(ALICE_BODY))
        provider.push(_review())
        provider.push(_review())
        provider.push(broken)
        provider.push(_leader_reply())
        await driver.run_session(bench, session_id)
        await _wait(bench, session_id)
    finally:
        await client.aclose()

    record = await _get(bench, session_id)
    assert record.status == "converged_pending_human"
    assert record.decision_package is not None
    assert record.checkpoint["synthesis_attempts"] == 2
    messages = await _messages(bench, session_id)
    retries = [
        message
        for message in messages
        if message["payload"].get("event") == "leader_lint_retry"
    ]
    assert len(retries) == 1
    report = retries[0]["payload"]["lint_report"]
    assert any(issue["code"] == "missing_section" for issue in report["issues"])
    synthesis_calls = [
        call
        for call in provider.calls
        if "需求规格综合与自查" in call["messages"][0]["content"]
    ]
    assert len(synthesis_calls) == 2


@pytest.mark.asyncio
async def test_leader_lint_failure_blocks_after_global_attempt_cap(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, _bots, _project_id, session_id = await _setup(app, ["Leader", "Alice"])
    broken = _leader_reply_with_features(
        [
            "- F-01 查看空位：学生可查看空位。来源：方案 Leader 的 F-01、方案 Alice 的 F-01。",
            "- F-02 上报空位：学生可上报空位。来源：方案 Leader 的 F-02、方案 Alice 的 F-02。",
        ]
    ).replace("## 概述\n自习座位预约系统。\n\n", "")
    try:
        provider.push(_proposal(LEADER_BODY))
        provider.push(_proposal(ALICE_BODY))
        provider.push(_review())
        provider.push(_review())
        for _ in range(3):
            provider.push(broken)
        await driver.run_session(bench, session_id)
        await _wait(bench, session_id)
    finally:
        await client.aclose()

    record = await _get(bench, session_id)
    assert record.status == "converged_pending_human"
    assert record.decision_package is not None
    assert record.checkpoint["synthesis_attempts"] == 3
    assert record.checkpoint["synthesis_stage"] == "lint_blocked"
    messages = await _messages(bench, session_id)
    failed = [
        message
        for message in messages
        if message["payload"].get("event") == "leader_lint_failed"
    ]
    assert len(failed) == 1
    assert failed[0]["payload"]["lint_report"]["ok"] is False
    assert any(
        issue["code"] == "missing_section"
        for issue in failed[0]["payload"]["lint_report"]["issues"]
    )
    assert any(
        "终稿 Linter 未通过" in item
        for item in record.decision_package.dissent_items
    )
    synthesis_calls = [
        call
        for call in provider.calls
        if "需求规格综合与自查" in call["messages"][0]["content"]
    ]
    assert len(synthesis_calls) == 3


def _leader_reply_with_features(features: list[str], *, ok: bool = True) -> str:
    spec = "## 概述\n自习座位预约系统。\n\n## 功能列表\n" + "\n".join(features) + "\n\n## 本版不做\n不做跨校区。\n\n"
    spec += "## 验收标准\n给定空位，当用户查看，则显示可用座位。\n\n"
    spec += "## 非功能需求\n本版不承诺额外非功能指标。\n\n"
    spec += "## 还没定的问题\n座位数据来源待定。\n"
    verdict = {"ok": ok, "reason": "六段齐全。", "dissent_items": []}
    return spec + "\n```json\n" + json.dumps(verdict, ensure_ascii=False) + "\n```"


@pytest.mark.asyncio
async def test_leader_dedup_retry_merges_duplicate_features(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, _bots, _project_id, session_id = await _setup(app, ["Leader", "Alice"])
    duplicate = _leader_reply_with_features(
        [
            "- F-01 查看空位：学生可查看空位。来源：方案 Leader 的 F-01。",
            "- F-02 查看座位状态：学生可查看座位状态。来源：方案 Alice 的 F-01。",
            "- F-03 上报空位：学生可上报空位。来源：方案 Leader 的 F-02、方案 Alice 的 F-02。",
        ]
    )
    deduped = _leader_reply_with_features(
        [
            "- F-01 查看空位：学生可查看空位。来源：方案 Leader 的 F-01、方案 Alice 的 F-01。",
            "- F-02 上报空位：学生可上报空位。来源：方案 Leader 的 F-02、方案 Alice 的 F-02。",
        ]
    )
    try:
        provider.push(_proposal(LEADER_BODY))
        provider.push(_proposal(ALICE_BODY))
        provider.push(_review())
        provider.push(_review())
        provider.push(duplicate)
        provider.push(deduped)
        await driver.run_session(bench, session_id)
        await _wait(bench, session_id)
    finally:
        await client.aclose()

    record = await _get(bench, session_id)
    assert record.status == "converged_pending_human"
    assert record.decision_package is not None
    body = record.decision_package.body_md
    entries = driver._feature_entries(body)
    assert [entry["code"] for entry in entries] == ["F-01", "F-02"]
    assert driver._duplicate_feature_groups(body) == []

    messages = await _messages(bench, session_id)
    assert any(
        message["payload"].get("event") == "leader_feature_dedup_retry"
        for message in messages
    )
    synthesis_calls = [
        call
        for call in provider.calls
        if "需求规格综合与自查" in call["messages"][0]["content"]
    ]
    assert len(synthesis_calls) == 2


@pytest.mark.asyncio
async def test_revisions_receive_only_reviews_of_their_own_previous_proposal(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    names = ["Leader", "Alice", "Bob"]
    proposers = names[1:]
    client, bots, _project_id, session_id = await _setup(app, names)
    pending = "F-02 数据来源需用户确认；确认前不承诺预约交付。"
    try:
        for round_no in range(1, 4):
            for name in proposers:
                provider.push(_proposal(f"{name}-round-{round_no}"))
            for reviewer in proposers:
                for author in proposers:
                    if reviewer == author:
                        continue
                    review = _review(dissent=[pending])
                    review["hard_gate_results"]["conflicts_closed_or_recorded"] = round_no == 3
                    review["score_justification"]["clarity"] = (
                        f"{reviewer}-to-{author}-round-{round_no}"
                    )
                    provider.push(review)
        provider.push(_leader_reply(dissent=[pending], authors=proposers))
        await driver.run_session(bench, session_id)
        await _wait(bench, session_id)
    finally:
        await client.aclose()

    record = await _get(bench, session_id)
    assert record.current_round == 3
    assert record.status == "converged_pending_human"
    assert record.decision_package is not None
    assert pending in record.decision_package.dissent_items
    assert record.decision_package.hard_gate_summary["conflicts_closed_or_recorded"] is True
    assert not any(
        item["payload"].get("event") == "forced_submit"
        for item in await _messages(bench, session_id)
    )

    revise_calls = [
        call for call in provider.calls
        if "（修改轮）" in call["messages"][0]["content"]
    ]
    assert len(revise_calls) == 4
    for round_no in (2, 3):
        for index, author in enumerate(proposers):
            user = revise_calls[(round_no - 2) * len(proposers) + index]["messages"][-1]["content"]
            own_proposal = user.split('<资料 name="你的上一版方案">\n', 1)[1].split("\n</资料>", 1)[0]
            assert f"{author}-round-{round_no - 1}" in own_proposal
            received = json.loads(
                user.split('<资料 name="你收到的评审">\n', 1)[1].split("\n</资料>", 1)[0]
            )
            assert len(received) == len(proposers) - 1
            assert {review["reviewer"] for review in received} == set(proposers) - {author}
            assert {review["proposal_author"] for review in received} == {author}
            assert {review["reviewer_bot_id"] for review in received} == set(bots[1:]) - {bots[1:][index]}
            assert {review["score_justification"]["clarity"] for review in received} == {
                f"{reviewer}-to-{author}-round-{round_no - 1}"
                for reviewer in proposers if reviewer != author
            }

    review_calls = [
        call
        for call in provider.calls
        if "互评评委" in call["messages"][0]["content"]
    ]
    memory_calls = [
        call
        for call in review_calls
        if '<资料 name="上一轮评审要点">' in call["messages"][-1]["content"]
    ]
    assert len(memory_calls) == 4
    for call in memory_calls:
        user = call["messages"][-1]["content"]
        material = json.loads(
            user.split('<资料 name="上一轮评审要点">\n', 1)[1].split(
                "\n</资料>", 1
            )[0]
        )
        assert material["previous_round"] in (1, 2)
        assert material["your_previous_dissent"]


@pytest.mark.asyncio
async def test_stalled_threshold_mode_forces_submit_only_at_round_limit(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, _bots, _project_id, session_id = await _setup(app, ["Leader", "Alice", "Bob"])
    try:
        for index in range(3):
            provider.push(_proposal(f"{LEADER_BODY} 第 {index + 1} 版"))
            provider.push(_proposal(f"{ALICE_BODY} 第 {index + 1} 版"))
            # Work order: Alice reviews Bob (low), Bob reviews Alice (high).
            provider.push(_uneven_review(2))
            provider.push(_uneven_review(5))
        provider.push(_leader_reply(authors=["Alice", "Bob"]))

        await driver.run_session(bench, session_id)
        await _wait(bench, session_id)
    finally:
        await client.aclose()

    record = await _get(bench, session_id)
    assert record is not None
    assert record.current_round == 3
    assert record.status == "converged_pending_human"
    assert record.decision_package is not None
    assert record.decision_package.body_md.strip()
    assert any(
        "未达成一致" in item for item in record.decision_package.dissent_items
    )

    messages = await _messages(bench, session_id)
    round_started = [
        m["round"]
        for m in messages
        if m["kind"] == "system" and m["payload"]["event"] == "round_started"
    ]
    assert round_started == [1, 2, 3]

    convergence_events = {
        m["round"]: m["payload"]["event"]
        for m in messages
        if m["kind"] == "system"
        and m["payload"]["event"] in {"converged", "forced_submit"}
    }
    assert 1 not in convergence_events
    assert 2 not in convergence_events
    assert convergence_events[3] == "forced_submit"

    forced = [
        m for m in messages if m["payload"].get("event") == "forced_submit"
    ]
    assert len(forced) == 1
    assert "已达第 3 轮上限" in forced[0]["payload"]["text"]
    assert "未达成一致" in forced[0]["payload"]["text"]


@pytest.mark.asyncio
async def test_leader_requests_revision_until_round_limit_forces_submit(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, bots, _project_id, session_id = await _setup(app, ["Leader", "Alice"])
    try:
        for index in range(3):
            provider.push(_proposal(f"{LEADER_BODY} 第 {index + 1} 版"))
            provider.push(_proposal(f"{ALICE_BODY} 第 {index + 1} 版"))
            provider.push(_review())
            provider.push(_review())
            provider.push(
                _leader_reply(
                    ok=False,
                    reason=f"第 {index + 1} 轮规格缺少来源标注",
                )
            )

        await driver.run_session(bench, session_id)
        await _wait(bench, session_id)
    finally:
        await client.aclose()

    record = await _get(bench, session_id)
    assert record is not None
    assert record.current_round == 3
    assert record.status == "converged_pending_human"
    assert record.decision_package is not None
    dissent = record.decision_package.dissent_items
    assert any("Leader 未满意" in item for item in dissent)

    messages = await _messages(bench, session_id)
    leader_actions = [
        m["payload"]["action"] for m in messages if m["kind"] == "leader"
    ]
    assert leader_actions == [
        "request_revision",
        "request_revision",
        "request_revision",
        "submit",
    ]
    system_events = [
        m["payload"]["event"] for m in messages if m["kind"] == "system"
    ]
    assert "forced_submit" in system_events

    record_before = await _get(bench, session_id)
    assert await driver.step(bench, session_id) is False
    record_after = await _get(bench, session_id)
    assert record_after.status == record_before.status


@pytest.mark.asyncio
async def test_rejected_session_feeds_previous_spec_and_comment_to_new_session(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, bots, project_id, first_id = await _setup(app, ["Leader", "Alice"])
    try:
        provider.push(_proposal(LEADER_BODY))
        provider.push(_proposal(ALICE_BODY))
        provider.push(_review())
        provider.push(_review())
        provider.push(_leader_reply())
        await driver.run_session(bench, first_id)
        await _wait(bench, first_id)

        async with bench.db_session() as session:
            rejected = await resolve_decision(
                first_id,
                "rejected",
                "请补充隐私与数据保留说明。",
                actor_bot_id=bots[0],
                bench=bench,
                session=session,
            )
            await session.commit()
        assert rejected.status == "rejected"

        created = await _create_session(
            client,
            project_id,
            bots[0],
            bots,
            previous_session_id=first_id,
        )
        assert created.status_code == 201, created.text
        second_id = created.json()["session_id"]
        assert created.json()["previous_session_id"] == first_id

        call_index = len(provider.calls)
        provider.push(_proposal(LEADER_BODY + " 第二次讨论"))
        provider.push(_proposal(ALICE_BODY + " 第二次讨论"))
        provider.push(_review())
        provider.push(_review())
        provider.push(_leader_reply())
        await driver.run_session(bench, second_id)
        await _wait(bench, second_id)
        second_calls = provider.calls[call_index:]
        second_record = await _get(bench, second_id)
    finally:
        await client.aclose()

    assert second_record is not None
    assert second_record.status == "converged_pending_human"
    assert second_record.decision_package is not None
    second_messages = await _messages(bench, second_id)
    assert any(
        message["payload"].get("event") == "restarted_after_rejection"
        for message in second_messages
    )
    assert len(second_calls) == 5
    proposal_calls = [
        call
        for call in second_calls
        if "独立写出一份完整方案" in call["messages"][-1]["content"]
    ]
    leader_calls = [
        call
        for call in second_calls
        if "需求规格综合与自查" in call["messages"][0]["content"]
    ]
    review_calls = [
        call
        for call in second_calls
        if "互评评委" in call["messages"][0]["content"]
    ]
    assert len(proposal_calls) == 2
    assert len(leader_calls) == 1
    assert len(review_calls) == 2
    for call in proposal_calls + review_calls + leader_calls:
        user = call["messages"][-1]["content"]
        assert "上一版规格" in user
        assert "自习座位预约系统，解决期末周抢座问题" in user
        assert "用户意见" in user
        assert "请补充隐私与数据保留说明。" in user
        assert "做一个期末周自习座位预约系统" in user


@pytest.mark.asyncio
async def test_proposal_failure_degrades_quorum_and_continues(app, monkeypatch) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, bots, _project_id, session_id = await _setup(
        app, ["Leader", "Bob", "Alice", "Carol"]
    )
    replies = {
        "Bob": iter([_proposal(LEADER_BODY)]),
        "Alice": iter([_proposal(ALICE_BODY)]),
        "Carol": iter([RuntimeError("upstream boom"), RuntimeError("upstream boom")]),
    }

    def reply_to_bot(_slot, messages, **_kwargs):
        name = messages[0]["content"].split("，", 1)[0].removeprefix("你是 ")
        item = next(replies[name])
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(provider, "next_item", reply_to_bot)
    try:
        for _ in range(4):
            record = await _get(bench, session_id)
            if record.status == "cross_review":
                break
            await driver.step(bench, session_id)
    finally:
        await client.aclose()

    record = await _get(bench, session_id)
    assert record.paused is False
    assert record.discussion_mode == "standard"
    assert record.proposer_bot_ids == bots[1:]
    assert record.status == "cross_review"
    assert record.checkpoint["round_1_absent"] == [bots[3]]

    messages = await _messages(bench, session_id)
    degraded = [
        m for m in messages if m["payload"].get("event") == "bot_degraded_quorum"
    ]
    assert len(degraded) == 1
    assert degraded[0]["payload"]["bot_id"] == bots[3]
    assert degraded[0]["payload"]["absent_bot_ids"] == [bots[3]]
    proposal_authors = [
        m["bot_id"] for m in messages if m["kind"] == "proposal"
    ]
    assert proposal_authors == [bots[1], bots[2]]
    assert bots[0] not in proposal_authors


@pytest.mark.asyncio
async def test_bot_failure_pauses_when_too_few_proposals(app, monkeypatch) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, bots, _project_id, session_id = await _setup(app, ["Leader", "Alice"])
    replies = {
        "Leader": iter([_proposal(LEADER_BODY)]),
        "Alice": iter([RuntimeError("upstream boom"), RuntimeError("upstream boom")]),
    }

    def reply_to_bot(_slot, messages, **_kwargs):
        name = messages[0]["content"].split("，", 1)[0].removeprefix("你是 ")
        item = next(replies[name])
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(provider, "next_item", reply_to_bot)
    try:
        await driver.run_session(bench, session_id)
        await _wait(bench, session_id)
    finally:
        await client.aclose()

    paused = await _get(bench, session_id)
    assert paused.paused is True
    assert paused.status == "round1_independent"
    messages = await _messages(bench, session_id)
    failed = [m for m in messages if m["payload"].get("event") == "bot_failed"]
    assert len(failed) == 1
    assert failed[0]["payload"]["bot_id"] == bots[1]
    assert failed[0]["payload"]["category"]


@pytest.mark.asyncio
async def test_invalid_review_json_abstains_without_crashing(app) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, _bots, _project_id, session_id = await _setup(
        app,
        ["Leader", "Alice"],
        budget={"max_rounds": 1, "score_gap_threshold": 2.0},
    )
    try:
        provider.push(_proposal(LEADER_BODY))
        provider.push(_proposal(ALICE_BODY))
        provider.push("抱歉，我无法按 JSON 输出。")
        provider.push("还是不行。")
        provider.push(_review())
        provider.push(_leader_reply())

        await driver.run_session(bench, session_id)
        await _wait(bench, session_id)
    finally:
        await client.aclose()

    record = await _get(bench, session_id)
    assert record is not None
    assert record.status == "converged_pending_human"
    assert record.decision_package is not None
    messages = await _messages(bench, session_id)
    abstained = [
        m for m in messages if m["payload"].get("event") == "review_abstained"
    ]
    assert len(abstained) == 1
    assert abstained[0]["payload"]["proposal_id"]


@pytest.mark.asyncio
async def test_terminate_stops_the_driver_and_emits_one_message(app) -> None:
    bench = app.state.workbench
    client, _bots, _project_id, session_id = await _setup(app, ["Leader", "Alice"])
    try:
        terminated = await driver.terminate_session(bench, session_id)
        assert terminated.status == "terminated"
        assert await driver.step(bench, session_id) is False
        again = await driver.terminate_session(bench, session_id)
        assert again.status == "terminated"
    finally:
        await client.aclose()

    messages = await _messages(bench, session_id)
    terminated_events = [
        m for m in messages if m["payload"].get("event") == "terminated"
    ]
    assert len(terminated_events) == 1


@pytest.mark.asyncio
async def test_overlong_proposals_are_rewritten_then_truncated(app, monkeypatch) -> None:
    bench = app.state.workbench
    provider = app.state.provider
    client, bots, _project_id, session_id = await _setup(
        app, ["Leader", "Bob", "Alice"]
    )
    compressed = _proposal(LEADER_BODY + " 压缩版")
    too_long = _proposal(ALICE_BODY) + "x" * 6100
    replies = {
        "Bob": iter([_proposal(LEADER_BODY) + "y" * 6100, compressed]),
        "Alice": iter([too_long, too_long]),
    }

    def reply_to_bot(_slot, messages, **_kwargs):
        name = messages[0]["content"].split("，", 1)[0].removeprefix("你是 ")
        return next(replies[name])

    monkeypatch.setattr(provider, "next_item", reply_to_bot)
    try:
        await driver.step(bench, session_id)
        await driver.step(bench, session_id)
    finally:
        await client.aclose()

    record = await _get(bench, session_id)
    assert record is not None
    assert record.status == "cross_review"

    messages = await _messages(bench, session_id)
    by_author = {
        message["bot_id"]: message
        for message in messages
        if message["kind"] == "proposal"
    }
    assert by_author[bots[1]]["payload"]["truncated"] is False
    assert by_author[bots[1]]["payload"]["chars"] == len(compressed.strip())
    assert by_author[bots[2]]["payload"]["truncated"] is True
    assert by_author[bots[2]]["payload"]["chars"] == 6000
    assert bots[0] not in by_author
    payload_text = _payload_text(messages)
    assert "y" * 100 not in payload_text
    assert "LEADER-BODY-MARKER" not in payload_text

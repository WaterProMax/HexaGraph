from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from app.agents.runtime import RoleRegistry
from app.discussion import driver
from app.discussion.models import DiscussionBudget
from app.discussion.session_store import DiscussionSessionStore
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.main import create_app
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.storage.models import DiscussionProposalRow


def _bot_body(name: str) -> dict:
    return {
        "display_name": name,
        "role_template": "coder",
        "provider_ref": "dashscope",
        "model": "qwen-plus",
        "slot": "coder",
        "secret_ref": "DASHSCOPE_API_KEY",
    }


def _headers(bot_id: str) -> dict[str, str]:
    return {"X-Bot-Id": bot_id}


def _clarification() -> dict:
    return {
        "items": [
            {
                "item_id": "R-001",
                "kind": "R",
                "text": "支持离线查看作业",
                "source": {
                    "source_type": "user_original",
                    "source_id": "original",
                    "excerpt": "必须支持离线查看",
                },
            },
            {
                "item_id": "X-001",
                "kind": "X",
                "text": "首版不包含社交",
                "source": {
                    "source_type": "user_original",
                    "source_id": "original",
                    "excerpt": "首版不做社交",
                },
            },
        ],
        "conditions": [],
    }


def _proposal_body(name: str) -> str:
    return (
        "## 概述\n作业规划。\n"
        "## 功能清单\n- F-01 R-001 离线查看；X-001 不包含社交。\n"
        "## 本版不做\n社交。\n## 风险与待定\n无。\n"
        "## 依赖与排序\n本地缓存。\n## 验收标准\n离线时显示作业。\n"
        f"\n<!-- {name} -->\n"
    )


@pytest.fixture
def app(tmp_path):
    provider = ScriptedProvider()
    application = create_app()
    application.state.workbench = Workbench(
        Gateway(load_models(), provider), RoleRegistry(load_roles()), tmp_path
    )
    application.state.provider = provider
    return application


async def _client(app) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
        timeout=10,
    )


async def _bounded_converged_session(
    app,
    monkeypatch,
    *,
    tokens_used: int,
    max_tokens: int = 1000,
    draft: dict | None = None,
    status: str = "converged_pending_human",
    current_round: int = 1,
    proposal_round: int = 1,
):
    bench = app.state.workbench
    project_id = bench.create_project("Budget")["id"]
    client = await _client(app)
    bots = []
    for name in ["Leader", "Alice", "Bob"]:
        response = await client.post("/api/bots", json=_bot_body(name))
        assert response.status_code == 201, response.text
        bots.append(response.json()["bot_id"])
    for index, bot_id in enumerate(bots):
        await client.post(
            f"/api/projects/{project_id}/memberships",
            json={"bot_id": bot_id, "role_in_project": "dev", "is_leader": index == 0},
        )
    created = await client.post(
        f"/api/projects/{project_id}/discussion-sessions",
        json={
            "leader_bot_id": bots[0],
            "participant_bot_ids": bots,
            "requirement_snapshot": "做一个作业规划应用，必须支持离线查看，首版不做社交。",
            "budget": {
                "max_rounds": 3,
                "max_tokens": max_tokens,
                "score_gap_threshold": 2.0,
            },
        },
        headers=_headers(bots[0]),
    )
    assert created.status_code == 201, created.text
    session_id = created.json()["session_id"]

    async def clarify_only(_bench, _sid, _bot, _messages, **_kwargs):
        return SimpleNamespace(text=json.dumps(_clarification(), ensure_ascii=False))

    monkeypatch.setattr(driver, "_call", clarify_only)
    clarified = await client.post(
        f"/api/discussion-sessions/{session_id}/scope/clarify",
        json={"expected_version": 0},
        headers=_headers(bots[0]),
    )
    assert clarified.status_code == 200, clarified.text

    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        record = await store.get_locked(session_id)
        assert record.requirement_scope is not None
        scope = record.requirement_scope.model_copy(update={"status": "adopted"})
        session.add(
            DiscussionProposalRow(
                proposal_id="proposal-leader",
                session_id=session_id,
                author_bot_id=bots[0],
                round=proposal_round,
                sealed=0,
                body_md=_proposal_body("Leader"),
            )
        )
        session.add(
            DiscussionProposalRow(
                proposal_id="proposal-alice",
                session_id=session_id,
                author_bot_id=bots[1],
                round=proposal_round,
                sealed=0,
                body_md=_proposal_body("Alice"),
            )
        )
        await store.save(
            record.model_copy(
                update={
                    "requirement_scope": scope,
                    "scope_versions": [scope],
                    "adopted_scope_version": scope.version,
                    "status": status,
                    "current_round": current_round,
                    "tokens_used": tokens_used,
                    "budget": DiscussionBudget(
                        max_rounds=3,
                        max_tokens=max_tokens,
                        score_gap_threshold=2.0,
                    ),
                    "checkpoint": (
                        {
                            "round": current_round,
                            "synthesis_attempts": 1,
                            "synthesis_stage": "synthesizing",
                            "synthesis_draft": draft,
                        }
                        if draft is not None
                        else {}
                    ),
                }
            )
        )
        await session.commit()
    return client, bots, session_id


async def _record(bench, session_id):
    async with bench.db_session() as session:
        return await DiscussionSessionStore(session).get(session_id)


def _assert_handoff(record, *, used: int, spec_marker: str | None = None) -> None:
    assert record.status == "converged_pending_human"
    assert record.decision_package is not None
    assert record.checkpoint["synthesis_stage"] == "budget_handoff"
    assert record.checkpoint["budget_handoff"] is True
    snapshot = record.checkpoint["budget_snapshot"]
    assert snapshot["used"] == used
    assert snapshot["limit"] == record.budget.max_tokens
    assert snapshot["remaining"] == max(record.budget.max_tokens - used, 0)
    assert snapshot["required"] > snapshot["available"]
    assert record.tokens_used == used
    report = record.final_requirement_report
    assert report is not None
    assert report["ready"] is False
    assert report["post_review_blocked"] is True
    assert report["budget_handoff"] is True
    assert report["budget_snapshot"]["used"] == used
    assert report["decision_body_sha256"]
    if spec_marker is not None:
        assert spec_marker in record.decision_package.body_md


@pytest.mark.asyncio
async def test_budget_low_before_synthesis_hands_off_without_calling_the_model(
    app, monkeypatch
) -> None:
    client, bots, session_id = await _bounded_converged_session(
        app, monkeypatch, tokens_used=900, max_tokens=1000
    )
    bench = app.state.workbench

    async def forbidden_call(*_args, **_kwargs):
        raise AssertionError("the model must not be called when synthesis+review cannot fit")

    monkeypatch.setattr(driver, "_call", forbidden_call)
    try:
        assert await driver.step(bench, session_id) is False
        record = await _record(bench, session_id)
        _assert_handoff(record, used=900)

        async with bench.db_session() as session:
            rows = await driver.LOG.after(session, session_id, 0)
        events = [dict(row.payload or {}) for row in rows]
        handoffs = [
            event for event in events if event.get("event") == "budget_handoff"
        ]
        assert len(handoffs) == 1
        payload = handoffs[0]
        assert payload["tokens_used"] == 900
        assert payload["max_tokens"] == 1000
        assert payload["budget"]["required"] > payload["budget"]["available"]

        approval = await client.post(
            f"/api/discussion-sessions/{session_id}/resolve",
            json={"decision": "approved"},
            headers=_headers(bots[0]),
        )
        assert approval.status_code == 409, approval.text
        assert approval.json()["error_category"] == "final_requirement_post_review_blocked"

        again = await driver.step(bench, session_id)
        assert again is False
        unchanged = await _record(bench, session_id)
        assert unchanged.decision_package.decision_id == record.decision_package.decision_id
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_budget_low_in_a_new_revise_round_hands_over_previous_proposals(
    app, monkeypatch
) -> None:
    client, bots, session_id = await _bounded_converged_session(
        app,
        monkeypatch,
        tokens_used=59_000,
        max_tokens=60_000,
        status="round_n_revise",
        current_round=2,
        proposal_round=1,
    )
    bench = app.state.workbench

    async def forbidden_call(*_args, **_kwargs):
        raise AssertionError("no proposal call may start after the round budget is short")

    monkeypatch.setattr(driver, "_call", forbidden_call)
    try:
        assert await driver.step(bench, session_id) is False
        record = await _record(bench, session_id)
        _assert_handoff(record, used=59_000, spec_marker="最近有效方案")
        # The package uses the real stored proposal IDs from round 1.
        assert record.decision_package.proposal_ids
        approval = await client.post(
            f"/api/discussion-sessions/{session_id}/resolve",
            json={"decision": "approved"},
            headers=_headers(bots[0]),
        )
        assert approval.status_code == 409, approval.text
        assert approval.json()["error_category"] == "final_requirement_post_review_blocked"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_budget_low_after_a_draft_preserves_the_unverified_spec(
    app, monkeypatch
) -> None:
    draft_spec = (
        "## 概述\n作业规划。\n## 功能列表\n- F-01 R-001 离线查看；X-001 不包含社交。\n"
        "## 本版不做\n社交。\n## 验收标准\n断网时显示作业。\n"
        "## 非功能需求\n本地保存。\n## 还没定的问题\n无。\n"
        "需求覆盖追踪：R-001 对应 F-01；X-001 对应本版不做。\n"
    )
    trace = [
        {
            "item_id": "R-001",
            "sections": ["功能列表", "验收标准"],
            "covered": True,
            "reason": "F-01",
        },
        {
            "item_id": "X-001",
            "sections": ["本版不做"],
            "covered": True,
            "reason": "排除社交",
        },
    ]
    client, bots, session_id = await _bounded_converged_session(
        app,
        monkeypatch,
        tokens_used=900,
        max_tokens=1000,
        draft={
            "round": 1,
            "spec": draft_spec,
            "verdict": {
                "ok": True,
                "reason": "覆盖完成",
                "dissent_items": [],
                "requirement_trace": trace,
            },
        },
    )
    bench = app.state.workbench

    async def forbidden_call(*_args, **_kwargs):
        raise AssertionError("handoff must reuse the persisted draft, not call a model")

    monkeypatch.setattr(driver, "_call", forbidden_call)
    try:
        assert await driver.step(bench, session_id) is False
        record = await _record(bench, session_id)
        _assert_handoff(record, used=900, spec_marker="断网时显示作业")
        assert record.decision_package.body_md == draft_spec.strip()
    finally:
        await client.aclose()

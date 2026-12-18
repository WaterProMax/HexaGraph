from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from app.agents.runtime import RoleRegistry
from app.discussion import driver
from app.discussion.models import DiscussionBudget
from app.discussion.session_store import DiscussionSessionStore
from app.discussion.spec_linter import SpecLintResult
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.llm.types import LLMResult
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


DRAFT_SPEC = (
    "## 概述\n作业规划。\n"
    "## 功能列表\n- F-01 R-001 离线查看。来源：方案 Leader 的 F-01\n"
    "## 本版不做\nX-001 不包含社交。\n"
    "## 验收标准\n断网时显示作业。\n"
    "## 非功能需求\n本地保存。\n"
    "## 还没定的问题\n无。\n"
    "需求覆盖追踪：R-001 对应 F-01；X-001 对应本版不做。\n"
)

DRAFT_VERDICT = {
    "ok": True,
    "reason": "覆盖完成",
    "dissent_items": [],
    "requirement_trace": [
        {
            "item_id": "R-001",
            "sections": ["功能列表", "验收标准"],
            "covered": True,
            "reason": "F-01 与验收第 1 条",
        },
        {"item_id": "X-001", "sections": ["本版不做"], "covered": True, "reason": "排除社交"},
    ],
}


@pytest.fixture
def app(tmp_path):
    provider = ScriptedProvider()
    application = create_app()
    application.state.workbench = Workbench(
        Gateway(load_models(), provider),
        RoleRegistry(load_roles()),
        tmp_path,
    )
    application.state.provider = provider
    return application


async def _setup_review_session(
    app, monkeypatch, *, max_tokens: int | None = None, stage: str = "post_review"
):
    bench = app.state.workbench
    project_id = bench.create_project("ReviewRecovery")["id"]
    client = AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
        timeout=10,
    )
    bots: list[str] = []
    for name in ("Leader", "Alice", "Bob"):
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
        },
        headers=_headers(bots[0]),
    )
    assert created.status_code == 201, created.text
    session_id = created.json()["session_id"]

    async def clarify_only(*_args, **_kwargs):
        return SimpleNamespace(text=json.dumps(_clarification(), ensure_ascii=False))

    with monkeypatch.context() as patch:
        patch.setattr(driver, "_call", clarify_only)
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
                round=1,
                sealed=0,
                body_md="## 功能清单\n- F-01 R-001 离线查看。\n",
            )
        )
        session.add(
            DiscussionProposalRow(
                proposal_id="proposal-alice",
                session_id=session_id,
                author_bot_id=bots[1],
                round=1,
                sealed=0,
                body_md="## 功能清单\n- F-01 R-001 离线查看。\n",
            )
        )
        await store.save(
            record.model_copy(
                update={
                    "requirement_scope": scope,
                    "scope_versions": [scope],
                    "adopted_scope_version": scope.version,
                    "status": "converged_pending_human",
                    "current_round": 1,
                    "budget": DiscussionBudget(
                        max_rounds=3,
                        max_tokens=max_tokens,
                        score_gap_threshold=2.0,
                    ),
                    "checkpoint": {
                        "round": 1,
                        "synthesis_attempts": 1,
                        "synthesis_stage": stage,
                        "synthesis_draft": {
                            "round": 1,
                            "spec": DRAFT_SPEC,
                            "verdict": DRAFT_VERDICT,
                            "boundary_version": scope.version,
                            "synthesis_attempt": 1,
                        },
                    },
                }
            )
        )
        await session.commit()
    return client, bench, bots, session_id, scope


def _post_review_payload(scope) -> dict:
    excerpts = {
        "C-R-001": "F-01 R-001 离线查看",
        "C-X-001": "X-001 不包含社交",
    }
    return {
        "approved": True,
        "blocking_issues": [],
        "non_blocking_notes": [],
        "dimension_verdicts": {"coverage": "pass"},
        "summary": "最终需求已覆盖",
        "boundary_version": scope.version,
        "condition_results": [
            {
                "condition_id": condition.condition_id,
                "verdict": "pass",
                "evidence": [
                    {
                        "artifact_kind": "final_spec",
                        "artifact_id": "final_spec",
                        "section": "功能列表",
                        "excerpt": excerpts[condition.condition_id],
                    }
                ],
                "rationale": "终稿原文可核验",
            }
            for condition in scope.conditions
        ],
        "boundary_challenges": [],
    }


@pytest.mark.asyncio
async def test_completed_first_reviewer_is_reused_after_restart(app, monkeypatch) -> None:
    client, bench, _bots, session_id, scope = await _setup_review_session(
        app, monkeypatch, max_tokens=None
    )
    monkeypatch.setattr(
        driver,
        "lint_synthesized_spec",
        lambda *_args, **_kwargs: SpecLintResult(ok=True),
    )
    reviewer_calls: list[str] = []
    persisted_first: str | None = None
    crashed_second = False
    payload = _post_review_payload(scope)

    async def fake_call(_bench, _sid, bot, _messages, **kwargs):
        nonlocal persisted_first, crashed_second
        operation = kwargs.get("operation")
        if operation != "post_review":
            raise AssertionError(f"unexpected operation {operation}")
        reviewer_calls.append(bot.bot_id)
        if persisted_first is None:
            persisted_first = bot.bot_id
            return SimpleNamespace(text=json.dumps(payload, ensure_ascii=False), parsed=None)
        if bot.bot_id == persisted_first:
            raise AssertionError("completed reviewer must be reused, not called again")
        if not crashed_second:
            crashed_second = True
            raise asyncio.CancelledError()
        return SimpleNamespace(text=json.dumps(payload, ensure_ascii=False), parsed=None)

    monkeypatch.setattr(driver, "_call", fake_call)
    try:
        with pytest.raises(asyncio.CancelledError):
            await driver.step(bench, session_id)
        record = await _get(bench, session_id)
        assert record.status == "converged_pending_human"
        assert record.decision_package is None
        saved = record.checkpoint.get("post_review_verdicts")
        assert isinstance(saved, dict)
        assert persisted_first in saved["reviewers"]
        assert len(saved["reviewers"]) == 1
        messages_before = len(await _messages(bench, session_id))
        calls_before = list(reviewer_calls)
        assert len(calls_before) == 2

        recovered = await driver.recover_interrupted_sessions(bench)
        assert recovered == [session_id]
        paused = await _get(bench, session_id)
        assert paused.paused is True
        assert paused.checkpoint.get("post_review_verdicts")
        resumed = await driver.resume_session(bench, session_id)
        assert resumed.paused is False
        deadline = asyncio.get_running_loop().time() + 10
        while driver.is_running(bench, session_id):
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(0.01)
        final = await _get(bench, session_id)
        assert final.status == "converged_pending_human"
        assert final.decision_package is not None
        assert len(final.post_review_summary) == 2
        assert final.final_requirement_report["ready"] is True
        assert final.final_requirement_report["decision_body_sha256"]
        assert reviewer_calls.count(persisted_first) == 1
        assert len(reviewer_calls) == 3
        messages_after = await _messages(bench, session_id)
        assert len(messages_after) > messages_before
        review_events = [
            message
            for message in messages_after
            if (message.get("payload") or {}).get("event") == "post_synthesis_review"
        ]
        assert len(review_events) == 1
    finally:
        task = driver._tasks(bench).get(session_id)
        if task is not None:
            task.cancel()
        await client.aclose()


@pytest.mark.asyncio
async def test_interrupted_synthesis_with_parsed_draft_reuses_it_before_review(
    app, monkeypatch
) -> None:
    client, bench, _bots, session_id, scope = await _setup_review_session(
        app, monkeypatch, max_tokens=None, stage="synthesizing"
    )
    monkeypatch.setattr(
        driver,
        "lint_synthesized_spec",
        lambda *_args, **_kwargs: SpecLintResult(ok=True),
    )
    calls: list[str] = []
    payload = _post_review_payload(scope)

    async def fake_call(_bench, _sid, _bot, _messages, **kwargs):
        operation = kwargs.get("operation")
        assert operation == "post_review"
        calls.append(operation)
        return SimpleNamespace(text=json.dumps(payload, ensure_ascii=False), parsed=None)

    monkeypatch.setattr(driver, "_call", fake_call)
    try:
        assert await driver.step(bench, session_id) is True
        record = await _get(bench, session_id)
        assert record.decision_package is not None
        assert record.final_requirement_report["ready"] is True
        assert len(record.post_review_summary) == 2
        # The parsed draft bound to attempt 1 is reused; only the two final
        # reviewers are called, never another paid Leader synthesis.
        assert calls == ["post_review", "post_review"]
    finally:
        await client.aclose()


async def _get(bench, session_id):
    async with bench.db_session() as session:
        return await DiscussionSessionStore(session).get(session_id)


async def _messages(bench, session_id):
    from app.discussion.messages import LOG, message_item

    async with bench.db_session() as session:
        rows = await LOG.after(session, session_id, 0)
        return [message_item(row) for row in rows]


@pytest.mark.asyncio
async def test_unknown_provider_usage_is_recorded_and_blocks_more_paid_calls(
    app, monkeypatch
) -> None:
    client, bench, bots, session_id, _scope = await _setup_review_session(
        app, monkeypatch, max_tokens=1000
    )
    try:
        async with bench.db_session() as session:
            record = await DiscussionSessionStore(session).get_locked(session_id)
            await DiscussionSessionStore(session).save(
                record.model_copy(
                    update={
                        "status": "round1_independent",
                        "checkpoint": {},
                        "tokens_used": 100,
                    }
                )
            )
            await session.commit()
        seeded = await _get(bench, session_id)
        driver._seed_metric(bench, session_id, seeded, force=True)
        calls = []

        async def complete(_slot, messages, **kwargs):
            calls.append(kwargs)
            return LLMResult(
                text="{}",
                parsed={},
                tokens_in=0,
                tokens_out=0,
                usage_known=False,
            )

        monkeypatch.setattr(bench.gateway, "complete", complete)
        bot = SimpleNamespace(
            bot_id=bots[1],
            slot="coder",
            model="qwen-plus",
            provider_ref="dashscope",
        )
        result = await driver._call(
            bench,
            session_id,
            bot,
            [{"role": "user", "content": "hello"}],
            operation="proposal",
            track_discussion_usage=True,
            checkpoint=False,
        )
        assert result.usage_known is False
        await driver._persist_usage(bench, session_id)
        stored = await _get(bench, session_id)
        assert stored.tokens_used == 100
        assert len(stored.usage_unknown) == 1
        assert stored.usage_unknown[0]["operation"] == "proposal"
        assert len(calls) == 1

        with pytest.raises(driver.BudgetLow) as caught:
            await driver._call(
                bench,
                session_id,
                bot,
                [{"role": "user", "content": "next"}],
                operation="proposal",
                track_discussion_usage=True,
                checkpoint=False,
            )
        assert "未返回 token 用量" in str(caught.value)
        assert len(calls) == 1
    finally:
        await client.aclose()

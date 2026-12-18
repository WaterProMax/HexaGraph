from __future__ import annotations

import asyncio
import hashlib
import json
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app.agents.runtime import RoleRegistry
from app.discussion import driver
from app.discussion.models import DiscussionBudget
from app.discussion.session_store import DiscussionSessionStore
from app.discussion.spec_linter import SpecLintResult
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.main import create_app
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.storage.models import DiscussionProposalRow, DiscussionReviewRow


@pytest.fixture
def app(tmp_path):
    application = create_app()
    application.state.workbench = Workbench(
        Gateway(load_models(), ScriptedProvider()), RoleRegistry(load_roles()), tmp_path
    )
    return application


def _bot(name: str) -> dict:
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


async def _client(app):
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://test", timeout=10)


async def _session(app):
    bench = app.state.workbench
    project_id = bench.create_project("Scope")["id"]
    client = await _client(app)
    bots = []
    for name in ["Leader", "Alice", "Bob", "Carol", "Dave"]:
        response = await client.post("/api/bots", json=_bot(name))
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
            "participant_bot_ids": bots[1:4],
            "requirement_snapshot": "做一个作业规划应用，必须支持离线查看，首版不做社交。",
        },
        headers=_headers(bots[0]),
    )
    assert created.status_code == 201, created.text
    return client, bots, created.json()


def _clarification(text: str = "支持离线查看作业") -> dict:
    return {
        "items": [
            {
                "item_id": "R-001",
                "kind": "R",
                "text": text,
                "source": {
                    "source_type": "user_original",
                    "source_id": "original",
                    "excerpt": "必须支持离线查看",
                },
                "blocking": True,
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


@pytest.mark.asyncio
async def test_scope_clarify_revise_adopt_and_all_start_gates(app, monkeypatch) -> None:
    client, bots, created = await _session(app)
    leader = bots[0]
    sid = created["session_id"]
    try:
        for method, path, body, actor in [
            ("post", f"/api/discussion-sessions/{sid}/run", {}, leader),
            ("post", f"/api/discussion-sessions/{sid}/group", {}, leader),
            ("post", f"/api/discussion-sessions/{sid}/rounds/start", {}, leader),
            ("post", f"/api/discussion-sessions/{sid}/proposals", {"author_bot_id": bots[1], "body_md": "A"}, bots[1]),
            ("post", f"/api/discussion-sessions/{sid}/reviews", {
                "reviewer_bot_id": bots[2], "proposal_id": "missing",
                "scores": {"coverage": 4}, "score_justification": {"coverage": "ok"},
                "hard_gate_results": {"coverage": True, "conflicts_closed_or_recorded": True, "evidence_complete": True},
                "dissent_items": [],
            }, bots[2]),
        ]:
            response = await getattr(client, method)(path, json=body, headers=_headers(actor))
            assert response.status_code == 409, (path, response.text)

        async def fake_call(_bench, _sid, _bot, messages, **_kwargs):
            return SimpleNamespace(text=json.dumps(_clarification(), ensure_ascii=False))

        monkeypatch.setattr(driver, "_call", fake_call)
        clarified = await client.post(
            f"/api/discussion-sessions/{sid}/scope/clarify",
            json={"expected_version": 0},
            headers=_headers(leader),
        )
        assert clarified.status_code == 200, clarified.text
        assert clarified.json()["requirement_scope"]["status"] == "ready"
        assert clarified.json()["status"] == "draft"
        assert clarified.json()["current_round"] == 0
        assert {c["condition_id"] for c in clarified.json()["requirement_scope"]["conditions"]} == {
            "C-R-001", "C-X-001"
        }

        async def no_driver(*_args, **_kwargs):
            return None

        monkeypatch.setattr(driver, "run_session", no_driver)
        stale = await client.post(
            f"/api/discussion-sessions/{sid}/scope/adopt",
            json={"version": 0}, headers=_headers(leader),
        )
        assert stale.status_code == 409
        adopted = await client.post(
            f"/api/discussion-sessions/{sid}/scope/adopt",
            json={"version": 1}, headers=_headers(leader),
        )
        assert adopted.status_code == 200, adopted.text
        assert adopted.json()["adopted_scope_version"] == 1
        repeated = await client.post(
            f"/api/discussion-sessions/{sid}/scope/adopt",
            json={"version": 1}, headers=_headers(leader),
        )
        assert repeated.status_code == 200
        assert len(repeated.json()["scope_adoptions"]) == 1

        async def revise_call(_bench, _sid, _bot, messages, **_kwargs):
            payload = json.loads(messages[1]["content"])
            supplement = payload["previous_scope"]["supplements"][-1]
            result = _clarification("离线查看并至少保存七天")
            result["items"][0]["source"] = {
                "source_type": "user_supplement",
                "source_id": supplement["supplement_id"],
                "excerpt": "至少保存七天",
            }
            return SimpleNamespace(text=json.dumps(result, ensure_ascii=False))

        monkeypatch.setattr(driver, "_call", revise_call)
        revised = await client.post(
            f"/api/discussion-sessions/{sid}/scope/clarify",
            json={"expected_version": 1, "text": "补充：离线数据至少保存七天"},
            headers=_headers(leader),
        )
        assert revised.status_code == 200, revised.text
        scope = revised.json()["requirement_scope"]
        assert scope["version"] == 2
        assert scope["status"] == "ready"
        assert scope["change_summary"]["changed"] == ["R-001"]
        assert revised.json()["adopted_scope_version"] == 1
        archived = {
            item["version"]: item for item in revised.json()["scope_versions"]
        }
        assert archived[1]["status"] == "adopted"
        blocked = await client.post(
            f"/api/discussion-sessions/{sid}/run", json={}, headers=_headers(leader)
        )
        assert blocked.status_code == 409
        adopted_v2 = await client.post(
            f"/api/discussion-sessions/{sid}/scope/adopt",
            json={"version": 2}, headers=_headers(leader),
        )
        assert adopted_v2.status_code == 200, adopted_v2.text
        assert adopted_v2.json()["adopted_scope_version"] == 2
        versions = {
            item["version"]: item for item in adopted_v2.json()["scope_versions"]
        }
        assert versions[1]["status"] == "adopted"
        assert versions[2]["status"] == "adopted"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_clarification_failure_preserves_feedback_and_allows_retry(app, monkeypatch) -> None:
    client, bots, created = await _session(app)
    sid = created["session_id"]
    leader = bots[0]
    try:
        async def fail(*_args, **_kwargs):
            raise RuntimeError("provider unavailable")

        monkeypatch.setattr(driver, "_call", fail)
        failed = await client.post(
            f"/api/discussion-sessions/{sid}/scope/clarify",
            json={"expected_version": 0, "text": "请保留离线验收要求"},
            headers=_headers(leader),
        )
        assert failed.status_code == 200, failed.text
        scope = failed.json()["requirement_scope"]
        assert scope["status"] == "failed"
        assert scope["version"] == 0
        assert scope["supplements"][0]["text"] == "请保留离线验收要求"
        assert scope["error"]

        async def retry(*_args, **_kwargs):
            return SimpleNamespace(text=json.dumps(_clarification(), ensure_ascii=False))

        monkeypatch.setattr(driver, "_call", retry)
        recovered = await client.post(
            f"/api/discussion-sessions/{sid}/scope/clarify",
            json={"expected_version": 0, "text": "请保留离线验收要求"},
            headers=_headers(leader),
        )
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["requirement_scope"]["status"] == "ready"
        # Retrying the same failed input reuses the persisted supplement instead
        # of appending a duplicate or posting a second user bubble.
        assert len(recovered.json()["requirement_scope"]["supplements"]) == 1
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_clarification_never_resets_persisted_budget_usage(app, monkeypatch) -> None:
    client, bots, created = await _session(app)
    sid = created["session_id"]
    leader = bots[0]
    bench = app.state.workbench
    async with bench.db_session() as db:
        store = DiscussionSessionStore(db)
        record = await store.get_locked(sid)
        await store.save(
            record.model_copy(
                update={"tokens_used": 123, "tokens_by_phase": {"proposal": 100}}
            )
        )
        await db.commit()

    async def fake_call(*_args, **_kwargs):
        return SimpleNamespace(text=json.dumps(_clarification(), ensure_ascii=False))

    monkeypatch.setattr(driver, "_call", fake_call)
    try:
        clarified = await client.post(
            f"/api/discussion-sessions/{sid}/scope/clarify",
            json={"expected_version": 0, "text": "保留已有预算记录"},
            headers=_headers(leader),
        )
        assert clarified.status_code == 200, clarified.text
        async with bench.db_session() as db:
            stored = await DiscussionSessionStore(db).get(sid)
        assert stored.tokens_used >= 123
        assert stored.tokens_by_phase["proposal"] == 100
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_only_one_clarification_can_run_for_a_generation(app, monkeypatch) -> None:
    client, bots, created = await _session(app)
    sid = created["session_id"]
    leader = bots[0]
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def slow(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        entered.set()
        await release.wait()
        return SimpleNamespace(text=json.dumps(_clarification(), ensure_ascii=False))

    monkeypatch.setattr(driver, "_call", slow)
    first = asyncio.create_task(
        client.post(
            f"/api/discussion-sessions/{sid}/scope/clarify",
            json={"expected_version": 0}, headers=_headers(leader),
        )
    )
    await entered.wait()
    second = await client.post(
        f"/api/discussion-sessions/{sid}/scope/clarify",
        json={"expected_version": 0}, headers=_headers(leader),
    )
    assert second.status_code == 409
    release.set()
    assert (await first).status_code == 200
    assert calls == 1
    await client.aclose()


@pytest.mark.asyncio
async def test_step_stops_after_the_hard_token_cap(app, monkeypatch) -> None:
    client, bots, created = await _session(app)
    sid = created["session_id"]
    bench = app.state.workbench
    called = False

    async def unexpected(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("model must not run after the token cap")

    monkeypatch.setattr(driver, "_call", unexpected)
    try:
        async with bench.db_session() as db:
            store = DiscussionSessionStore(db)
            record = await store.get_locked(sid)
            await store.save(
                record.model_copy(
                    update={
                        "protocol_version": 1,
                        "status": "round1_independent",
                        "tokens_used": 129001,
                        "budget": DiscussionBudget(max_rounds=3, max_tokens=129000),
                    }
                )
            )
            await db.commit()
        await driver.step(bench, sid)
        assert called is False
        async with bench.db_session() as db:
            stored = await DiscussionSessionStore(db).get(sid)
        assert stored.status == "budget_exhausted"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_forced_submit_without_final_report_is_materialized_as_unfinished(
    app, monkeypatch
) -> None:
    client, bots, created = await _session(app)
    sid = created["session_id"]
    leader = bots[0]
    bench = app.state.workbench

    async def fake_call(*_args, **_kwargs):
        return SimpleNamespace(text=json.dumps(_clarification(), ensure_ascii=False))

    monkeypatch.setattr(driver, "_call", fake_call)

    async def no_driver(*_args, **_kwargs):
        return None

    monkeypatch.setattr(driver, "run_session", no_driver)
    try:
        clarified = await client.post(
            f"/api/discussion-sessions/{sid}/scope/clarify",
            json={"expected_version": 0},
            headers=_headers(leader),
        )
        assert clarified.status_code == 200, clarified.text
        adopted = await client.post(
            f"/api/discussion-sessions/{sid}/scope/adopt",
            json={"version": 1},
            headers=_headers(leader),
        )
        assert adopted.status_code == 200, adopted.text

        spec = "## 概述\n作业规划。\nR-001 离线查看；X-001 不包含社交。\n"
        async with bench.db_session() as db:
            store = DiscussionSessionStore(db)
            record = await store.get_locked(sid)
            record = record.model_copy(
                update={"status": "converged_pending_human", "current_round": 1}
            )
            await store.save(record)
            await driver._ensure_final_requirement_report(store, record, spec)
            await db.commit()
        async with bench.db_session() as db:
            stored = await DiscussionSessionStore(db).get(sid)
        report = stored.final_requirement_report
        assert report is not None
        assert report["ready"] is False
        assert report["decision_body_sha256"] == hashlib.sha256(
            spec.encode("utf-8")
        ).hexdigest()
        assert {item["condition_id"] for item in report["items"]} == {
            "C-R-001",
            "C-X-001",
        }
        assert all(item["status"] == "missing" for item in report["items"])

        submitted = await driver._leader_submit(
            bench, sid, leader, spec, ["覆盖追踪未完成"], 1
        )
        assert submitted is True
        async with bench.db_session() as db:
            packaged = await DiscussionSessionStore(db).get(sid)
        assert packaged.decision_package is not None
        assert packaged.decision_package.body_md == spec
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_bounded_driver_reaches_human_approval_with_traceable_evidence(app, monkeypatch) -> None:
    client, bots, created = await _session(app)
    sid = created["session_id"]
    leader = bots[0]
    operations: list[str] = []
    proposal_body = (
        "## 概述\n作业规划。\n## 功能清单\n- F-01 R-001 离线查看；X-001 不包含社交。\n"
        "## 本版不做\n社交。\n## 风险与待定\n无。\n## 依赖与排序\n本地缓存。\n## 验收标准\n离线时显示作业。"
    )
    final_spec = (
        "## 概述\n作业规划。\n## 功能列表\n- F-01 R-001 离线查看。\n"
        "## 本版不做\nX-001 不包含社交。\n## 验收标准\n断网时显示作业。\n"
        "需求覆盖追踪：R-001 对应 F-01；X-001 对应本版不做。\n"
        "## 非功能需求\n本地保存。\n## 还没定的问题\n无。\n"
    )

    async def fake_call(bench, session_id, bot, messages, **kwargs):
        operation = kwargs["operation"]
        operations.append(operation)
        if operation == "clarification":
            return SimpleNamespace(text=json.dumps(_clarification(), ensure_ascii=False))
        if operation == "proposal":
            return SimpleNamespace(text=proposal_body)
        record = await driver._get(bench, session_id)
        scope = record.requirement_scope
        if operation == "review":
            async with bench.db_session() as db:
                rows = list((await db.execute(
                    select(DiscussionProposalRow).where(DiscussionProposalRow.session_id == session_id)
                )).scalars())
            context = "\n".join(message["content"] for message in messages)
            target = next(row for row in rows if row.proposal_id in context)
            results = [
                {
                    "condition_id": condition.condition_id,
                    "verdict": "pass",
                    "evidence": [{
                        "artifact_kind": "proposal", "artifact_id": target.proposal_id,
                        "section": "功能清单", "excerpt": "R-001 离线查看",
                    }],
                    "rationale": "功能和验收均可核验",
                }
                for condition in scope.conditions
            ]
            return SimpleNamespace(text=json.dumps({
                "scores": {"value": 5, "feasibility": 5, "testability": 5, "clarity": 5},
                "score_justification": {"value": "完整", "feasibility": "可实现", "testability": "可验收", "clarity": "清晰"},
                "hard_gate_results": {"coverage": True, "conflicts_closed_or_recorded": True, "evidence_complete": True},
                "dissent_items": [], "boundary_version": scope.version,
                "condition_results": results, "boundary_challenges": [],
            }, ensure_ascii=False), parsed=None)
        if operation in {"synthesis", "leader_synthesis"}:
            return SimpleNamespace(text=final_spec + "```json\n" + json.dumps({
                "ok": True, "reason": "覆盖完成", "dissent_items": [],
                "requirement_trace": [
                    {"item_id": "R-001", "section": "功能列表", "covered": True, "reason": "离线查看"},
                    {"item_id": "X-001", "section": "本版不做", "covered": True, "reason": "排除社交"},
                ],
            }, ensure_ascii=False) + "\n```")
        if operation == "post_review":
            return SimpleNamespace(text=json.dumps({
                "approved": True, "blocking_issues": [], "non_blocking_notes": [],
                "dimension_verdicts": {"coverage": "pass"}, "summary": "最终需求已覆盖",
                "boundary_version": scope.version,
                "condition_results": [{
                    "condition_id": condition.condition_id, "verdict": "pass",
                    "evidence": [{"artifact_kind": "final_spec", "artifact_id": "final_spec", "section": "功能列表", "excerpt": "R-001 离线查看"}],
                    "rationale": "终稿原文可核验",
                } for condition in scope.conditions],
                "boundary_challenges": [],
            }, ensure_ascii=False), parsed=None)
        raise AssertionError(f"unexpected operation {operation}")

    monkeypatch.setattr(driver, "_call", fake_call)
    monkeypatch.setattr(driver, "lint_synthesized_spec", lambda *_args, **_kwargs: SpecLintResult(ok=True))
    try:
        clarified = await client.post(
            f"/api/discussion-sessions/{sid}/scope/clarify",
            json={"expected_version": 0}, headers=_headers(leader),
        )
        assert clarified.status_code == 200, clarified.text
        adopted = await client.post(
            f"/api/discussion-sessions/{sid}/scope/adopt",
            json={"version": 1}, headers=_headers(leader),
        )
        assert adopted.status_code == 200, adopted.text
        current = None
        for _ in range(100):
            await asyncio.sleep(0.03)
            response = await client.get(f"/api/discussion-sessions/{sid}", headers=_headers(leader))
            current = response.json()
            if current.get("decision_package") or current.get("paused"):
                break
        message_list = await client.get(
            f"/api/discussion-sessions/{sid}/messages?after=0", headers=_headers(leader)
        )
        assert current is not None and current["decision_package"] is not None, (
            message_list.json().get("items", [])[-1].get("payload")
        )
        assert current["requirement_report"]["ready"] is True
        assert current["final_requirement_report"]["ready"] is True
        assert current["final_requirement_report"]["boundary_version"] == 1
        assert current["final_requirement_report"]["decision_body_sha256"]
        proposal_calls = operations.count("proposal")
        assert proposal_calls == 4
        async with app.state.workbench.db_session() as db:
            proposal_rows = list((await db.execute(
                select(DiscussionProposalRow).where(DiscussionProposalRow.session_id == sid)
            )).scalars())
            review_rows = list((await db.execute(
                select(DiscussionReviewRow).where(DiscussionReviewRow.session_id == sid)
            )).scalars())
        assert len(proposal_rows) == proposal_calls
        assert len(review_rows) == len(proposal_rows) * (len(proposal_rows) - 1)
        assert len({(row.reviewer_bot_id, row.proposal_id) for row in review_rows}) == len(review_rows)
        proposals = await client.get(
            f"/api/discussion-sessions/{sid}/proposals?include_history=true", headers=_headers(leader)
        )
        assert all(item["boundary_version"] == 1 for item in proposals.json()["items"])
        approved = await client.post(
            f"/api/discussion-sessions/{sid}/resolve",
            json={"decision": "approved"}, headers=_headers(leader),
        )
        assert approved.status_code == 200, approved.text
        assert approved.json()["status"] == "approved"
    finally:
        tasks = driver._tasks(app.state.workbench)
        task = tasks.get(sid)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await client.aclose()


@pytest.mark.asyncio
async def test_scope_adoption_after_proposals_starts_a_new_round(app, monkeypatch) -> None:
    client, bots, created = await _session(app)
    sid = created["session_id"]
    leader = bots[0]
    bench = app.state.workbench

    async def fake_call(*_args, **_kwargs):
        return SimpleNamespace(text=json.dumps(_clarification(), ensure_ascii=False))

    async def no_driver(*_args, **_kwargs):
        return None

    monkeypatch.setattr(driver, "_call", fake_call)
    monkeypatch.setattr(driver, "run_session", no_driver)
    try:
        clarified = await client.post(
            f"/api/discussion-sessions/{sid}/scope/clarify",
            json={"expected_version": 0},
            headers=_headers(leader),
        )
        assert clarified.status_code == 200, clarified.text
        adopted = await client.post(
            f"/api/discussion-sessions/{sid}/scope/adopt",
            json={"version": 1},
            headers=_headers(leader),
        )
        assert adopted.status_code == 200, adopted.text

        async with bench.db_session() as db:
            store = DiscussionSessionStore(db)
            record = await store.get_locked(sid)
            await store.save(
                record.model_copy(
                    update={"status": "round1_independent", "current_round": 1}
                )
            )
            db.add(
                DiscussionProposalRow(
                    proposal_id="proposal-round-1",
                    session_id=sid,
                    author_bot_id=bots[1],
                    round=1,
                    sealed=1,
                    body_md="第一轮方案",
                    payload={},
                )
            )
            await db.commit()

        revised = await client.post(
            f"/api/discussion-sessions/{sid}/scope/clarify",
            json={"expected_version": 1, "text": "补充：增加离线查看"},
            headers=_headers(leader),
        )
        assert revised.status_code == 200, revised.text
        adopted_v2 = await client.post(
            f"/api/discussion-sessions/{sid}/scope/adopt",
            json={"version": 2},
            headers=_headers(leader),
        )
        assert adopted_v2.status_code == 200, adopted_v2.text
        body = adopted_v2.json()
        assert body["current_round"] == 2
        assert body["status"] == "round_n_revise"
        assert body["scope_adoptions"][-1]["round"] == 2
        async with bench.db_session() as db:
            row = (
                await db.execute(
                    select(DiscussionProposalRow).where(
                        DiscussionProposalRow.proposal_id == "proposal-round-1"
                    )
                )
            ).scalar_one()
        assert (row.payload or {}).get("stale") is True
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_budget_exhaustion_hands_an_unfinished_package_to_human(
    app, monkeypatch
) -> None:
    client, bots, created = await _session(app)
    sid = created["session_id"]
    leader = bots[0]
    bench = app.state.workbench

    async def fake_call(*_args, **_kwargs):
        return SimpleNamespace(text=json.dumps(_clarification(), ensure_ascii=False))

    async def no_driver(*_args, **_kwargs):
        return None

    monkeypatch.setattr(driver, "_call", fake_call)
    monkeypatch.setattr(driver, "run_session", no_driver)
    try:
        clarified = await client.post(
            f"/api/discussion-sessions/{sid}/scope/clarify",
            json={"expected_version": 0},
            headers=_headers(leader),
        )
        assert clarified.status_code == 200, clarified.text
        adopted = await client.post(
            f"/api/discussion-sessions/{sid}/scope/adopt",
            json={"version": 1},
            headers=_headers(leader),
        )
        assert adopted.status_code == 200, adopted.text

        async with bench.db_session() as db:
            store = DiscussionSessionStore(db)
            record = await store.get_locked(sid)
            await store.save(
                record.model_copy(
                    update={
                        "status": "cross_review",
                        "current_round": 1,
                        "tokens_used": 129_001,
                        "budget": DiscussionBudget(
                            max_rounds=3, max_tokens=129_000
                        ),
                    }
                )
            )
            db.add(
                DiscussionProposalRow(
                    proposal_id="proposal-budget",
                    session_id=sid,
                    author_bot_id=bots[1],
                    round=1,
                    sealed=0,
                    body_md="## 功能清单\n- F-01 R-001 离线查看。",
                    payload={},
                )
            )
            await db.commit()

        async def unexpected(*_args, **_kwargs):
            raise AssertionError("model must not run after the token cap")

        monkeypatch.setattr(driver, "_call", unexpected)
        assert await driver.step(bench, sid) is False

        async with bench.db_session() as db:
            stored = await DiscussionSessionStore(db).get(sid)
        assert stored.status == "converged_pending_human"
        assert stored.decision_package is not None
        assert "预算耗尽" in stored.decision_package.body_md
        report = stored.final_requirement_report
        assert report is not None
        assert report["ready"] is False
        assert report["post_review_blocked"] is True
    finally:
        await client.aclose()

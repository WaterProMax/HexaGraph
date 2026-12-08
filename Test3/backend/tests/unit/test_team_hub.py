"""Team board, inbox, ask_peer quotas, and peer-bot selection."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.execution.peer_select import choose_peer_bot
from app.execution.team_hub import ExecutionTeamHub


def _run() -> SimpleNamespace:
    return SimpleNamespace(
        id="run-1",
        limits={"orchestrator": {"max_peer_questions_per_task": 2, "max_peer_consult_steps": 2}},
        artifacts={},
        tasks={
            "W1-01": {
                "state": "running",
                "card": {"write_set": ["index.html"], "module": "M1"},
                "assignment": {"assignee_bot_id": "bot-a", "assignee_name": "Ada"},
                "last_coder_summary": "页面初稿",
            },
            "W1-02": {
                "state": "running",
                "card": {"write_set": ["tests/test_index.py"], "module": "M1"},
                "assignment": {"assignee_bot_id": "bot-b", "assignee_name": "Bea"},
                "last_coder_summary": "",
            },
        },
        events=[],
    )


def _hub(run: SimpleNamespace, consult=None) -> ExecutionTeamHub:
    def emit(target, kind, subject="", payload=None, actor="system"):
        target.events.append({"kind": kind, "subject": subject, "payload": payload or {}})

    return ExecutionTeamHub(run, emit=emit, consult_runner=consult, secrets=lambda: {"super-secret-value"})


def test_board_notes_roundtrip_and_secret_redaction() -> None:
    run = _run()
    hub = _hub(run)
    posted = hub.post_note(
        run,
        {"task_code": "W1-01", "bot_id": "bot-a", "name": "Ada", "role": "coder"},
        "routes",
        "接口在 /hello，密钥 super-secret-value，还有 sk-live-token-value",
        ["index.html"],
    )
    assert posted["seq"] == 1
    assert posted["thread_id"] == "board"
    assert "super-secret-value" not in posted["content"]
    assert "sk-live-token-value" not in posted["content"]
    assert run.artifacts["team_messages"][0]["content"] == posted["content"]
    notes = hub.read_notes(run, since_seq=0, limit=20)
    assert [item["seq"] for item in notes] == [1]
    assert run.events[-1]["kind"] == "team.message"


def test_read_notes_returns_the_newest_page() -> None:
    run = _run()
    hub = _hub(run)
    ctx = {"task_code": "W1-01", "bot_id": "bot-a", "name": "Ada", "role": "coder"}
    for index in range(25):
        hub.post_note(run, ctx, f"n{index}", f"约定 {index}", [])
    notes = hub.read_notes(run, since_seq=0, limit=10)
    assert [item["seq"] for item in notes] == list(range(16, 26))
    assert "约定 24" in notes[-1]["content"]


def test_direct_message_lands_in_inbox_and_drain_marks_it_read() -> None:
    run = _run()
    hub = _hub(run)
    hub.send_direct(
        run,
        {"task_code": "W1-01", "bot_id": "bot-a", "name": "Ada", "role": "coder"},
        "W1-02",
        "请确认测试文件名",
        kind="question",
    )
    first = hub.drain_inbox("W1-02", "bot-b")
    assert len(first) == 1
    assert "测试文件名" in first[0]["content"]
    assert hub.drain_inbox("W1-02", "bot-b") == []


@pytest.mark.asyncio
async def test_ask_peer_blocks_cycles_and_quota() -> None:
    run = _run()
    calls: list[str] = []

    async def consult(run, target, question, call_stack):
        calls.append(question)
        return f"用 index.html，回声 {question} sk-live-token-value"

    hub = _hub(run, consult)
    caller = {"task_code": "W1-01", "bot_id": "bot-a", "name": "Ada", "role": "coder"}
    blocked = await hub.ask_peer(run, caller, "W1-02", "文件名？", ["W1-01", "W1-02"])
    assert blocked["ok"] is False
    assert "循环" in blocked["error"]
    assert calls == []

    ok = await hub.ask_peer(run, caller, "Bea", "文件名？密钥 super-secret-value", ["W1-01"])
    assert ok["ok"] is True
    assert "super-secret-value" not in ok["answer"]
    assert "sk-live-token-value" not in ok["answer"]
    assert calls == ["文件名？密钥 [REDACTED]"]
    assert "super-secret-value" not in calls[0]
    again = await hub.ask_peer(run, caller, "W1-02", "再问一次", ["W1-01"])
    assert again["ok"] is True
    denied = await hub.ask_peer(run, caller, "W1-02", "第三次", ["W1-01"])
    assert denied["ok"] is False
    assert "次数" in denied["error"]
    kinds = [item["kind"] for item in run.artifacts["team_messages"]]
    assert "question" in kinds and "answer" in kinds
    inbox = hub.drain_inbox("W1-02", "bot-b")
    assert len(inbox) >= 2


def test_choose_peer_bot_prefers_another_role_and_falls_back_to_the_only_bot() -> None:
    bots = [
        {"bot_id": "dev", "blob": "developer coder", "active": True},
        {"bot_id": "qa", "blob": "tester qa", "active": True},
    ]
    multi = choose_peer_bot(
        bots,
        assignee="dev",
        preferred_roles=("tester", "qa", "reviewer", "architect", "developer"),
        exclude_bot_ids={"dev"},
        allow_same_bot=True,
        frozen_ids={"dev", "qa"},
    )
    assert multi.bot_id == "qa"
    assert multi.same_bot_fallback is False

    single = choose_peer_bot(
        [{"bot_id": "dev", "blob": "developer", "active": True}],
        assignee="dev",
        preferred_roles=("tester", "qa", "reviewer", "architect", "developer"),
        exclude_bot_ids={"dev"},
        allow_same_bot=True,
        frozen_ids={"dev"},
    )
    assert single.bot_id == "dev"
    assert single.same_bot_fallback is True

    nobody = choose_peer_bot(
        [],
        assignee="",
        preferred_roles=("developer",),
        exclude_bot_ids=set(),
        allow_same_bot=True,
        frozen_ids=set(),
    )
    assert nobody.bot_id is None

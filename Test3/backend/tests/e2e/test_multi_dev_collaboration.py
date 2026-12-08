"""Scripted Hello collaboration: review dialogue, then a cross-task fix. No live model."""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.execution.peer_fix import perform_peer_fix
from app.main import create_app
from app.schemas.common import AcceptanceCheck
from app.schemas.docs import TaskCard, TaskGraph
from tests.e2e.test_must_fixes import _bench

INDEX = "<html><body><h1>Hello</h1></body></html>\n"
INDEX_WITH_TITLE = "<html><head><title>Hello</title></head><body><h1>Hello</h1></body></html>\n"
INDEX_TESTS = """from pathlib import Path

HTML = Path("index.html").read_text(encoding="utf-8")


def test_has_html():
    assert "<html" in HTML


def test_has_body():
    assert "<body" in HTML


def test_has_hello():
    assert "Hello" in HTML


def test_not_empty():
    assert len(HTML) > 10


def test_has_h1():
    assert "<h1>" in HTML


def test_closes_html():
    assert "</html>" in HTML


def test_closes_body():
    assert "</body>" in HTML


def test_hello_visible():
    assert "Hello" in HTML
"""
WAVE2 = """from pathlib import Path


def test_title():
    assert "<title>Hello</title>" in Path("index.html").read_text(encoding="utf-8")
"""


def _page(code: str, *, write_set: list[str], acceptance: str, depends_on: list[str] | None = None) -> TaskCard:
    return TaskCard(
        code=code,
        title=code,
        kind="impl",
        module="M1",
        sources=["F1"],
        description="Hello page",
        write_set=write_set,
        outputs=write_set,
        acceptance=[AcceptanceCheck(cmd=["python", "-m", "pytest", acceptance, "-q"], pass_criteria="passed", from_criterion="F1")],
        depends_on=depends_on or [],
        points=1,
        priority="P0",
        role="coder",
    )


def _run(bench, cards: list[TaskCard]):
    project = bench.create_project("hello")
    run = bench.create_run(project["id"], "hello")
    run.artifacts["plan"] = TaskGraph(tasks=cards).model_dump()
    run.artifacts["spec"] = {
        "features": [{"code": "F1", "kind": "功能", "title": "hello", "priority": "P0", "acceptance": ["page"], "sources": ["初步做法"]}],
        "nonfunc": [],
        "scenarios": [],
        "chapters": [],
    }
    bench._materialize_tasks(run)
    return run


def _writes(*pairs: tuple[str, str]) -> dict:
    return {
        "tool_calls": [
            {"name": "write_file", "arguments": {"path": path, "content": content}}
            for path, content in pairs
        ]
    }


@pytest.mark.asyncio
async def test_hello_review_dialogue_merges_real_files(tmp_path: Path) -> None:
    message = "请补上 title 元素，内容为 Hello"
    w1 = _page("W1-01", write_set=["index.html", "tests/test_index.py"], acceptance="tests/test_index.py")
    w2 = _page("W2-01", write_set=["tests/test_wave2.py"], acceptance="tests/test_wave2.py", depends_on=["W1-01"])
    bench, _provider = _bench(
        tmp_path,
        [
            _writes(("index.html", INDEX), ("tests/test_index.py", INDEX_TESTS)),
            {"done": True, "summary": "初稿页面", "files": ["index.html", "tests/test_index.py"]},
            {"tool_calls": [{"name": "request_changes", "arguments": {"message": message, "issues": [{"text": message}]}}]},
            _writes(("index.html", INDEX_WITH_TITLE)),
            {"done": True, "summary": "补上 title", "files": ["index.html"]},
            {"tool_calls": [{"name": "approve_review", "arguments": {"summary": "title 已补上，验收通过"}}]},
            _writes(("tests/test_wave2.py", WAVE2)),
            {"done": True, "summary": "第二波测试", "files": ["tests/test_wave2.py"]},
            {"verdict": "pass", "issues": []},
        ],
    )
    run = _run(bench, [w1, w2])
    first = await bench.execute_task(run, "W1-01")
    assert run.tasks["W1-01"]["state"] == "done", (first, run.tasks["W1-01"].get("last_error"))
    assert run.tasks["W2-01"]["state"] == "ready"
    second = await bench.execute_task(run, "W2-01")
    assert run.tasks["W2-01"]["state"] == "done", (second, run.tasks["W2-01"].get("last_error"))
    assert run.skip_continue == set()
    assert all(task["state"] == "done" for task in run.tasks.values())
    repo = bench.run_directory(run) / "repo"
    assert "<title>Hello</title>" in (repo / "index.html").read_text(encoding="utf-8")
    assert (repo / "tests" / "test_index.py").is_file()
    assert (repo / "tests" / "test_wave2.py").is_file()
    notes = run.artifacts.get("team_messages") or []
    assert any(message in str(item.get("content") or "") for item in notes)
    app = create_app()
    app.state.workbench = bench
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(f"/api/runs/{run.id}/team-messages", params={"after_seq": 0})
    assert response.status_code == 200
    body = response.json()
    assert any(message in str(item.get("content") or "") for item in body["items"])
    await bench.close()


@pytest.mark.asyncio
async def test_downstream_peer_fix_wakes_the_owner_and_syncs(tmp_path: Path) -> None:
    w1 = _page("W1-01", write_set=["index.html", "tests/test_index.py"], acceptance="tests/test_index.py")
    w2 = _page("W2-01", write_set=["tests/test_wave2.py"], acceptance="tests/test_wave2.py", depends_on=["W1-01"])
    bench, _provider = _bench(
        tmp_path,
        [
            _writes(("index.html", INDEX), ("tests/test_index.py", INDEX_TESTS)),
            {"done": True, "summary": "页面初稿，还没有 title", "files": ["index.html", "tests/test_index.py"]},
            {"verdict": "pass", "issues": []},
            {
                "tool_calls": [
                    {
                        "name": "request_peer_fix",
                        "arguments": {
                            "target_task": "W1-01",
                            "reason": "页面缺少 title",
                            "expected_behavior": "index.html 包含 <title>Hello</title>",
                            "evidence": "tests/test_wave2.py 需要这个标题",
                        },
                    }
                ]
            },
            _writes(("index.html", INDEX_WITH_TITLE)),
            {"done": True, "summary": "补上 title", "files": ["index.html"]},
            {"verdict": "pass", "issues": []},
            _writes(("tests/test_wave2.py", WAVE2)),
            {"done": True, "summary": "第二波看到 title", "files": ["tests/test_wave2.py"]},
            {"verdict": "pass", "issues": []},
        ],
    )
    run = _run(bench, [w1, w2])
    first = await bench.execute_task(run, "W1-01")
    assert run.tasks["W1-01"]["state"] == "done", (first, run.tasks["W1-01"].get("last_error"))
    second = await bench.execute_task(run, "W2-01")
    assert run.tasks["W2-01"]["state"] == "done", (second, run.tasks["W2-01"].get("last_error"))
    assert run.skip_continue == set()
    repo = bench.run_directory(run) / "repo"
    assert "<title>Hello</title>" in (repo / "index.html").read_text(encoding="utf-8")
    assert "title" in (repo / "tests" / "test_wave2.py").read_text(encoding="utf-8")
    kinds = {str(item.get("kind") or "") for item in (run.artifacts.get("team_messages") or [])}
    assert "fix_request" in kinds
    assert "fix_done" in kinds
    assert any(event["kind"] == "task.peer_fix_completed" for event in run.events)
    await bench.close()


@pytest.mark.asyncio
async def test_peer_fix_without_a_file_change_is_not_success(tmp_path: Path) -> None:
    w1 = _page("W1-01", write_set=["index.html", "tests/test_index.py"], acceptance="tests/test_index.py")
    w2 = _page("W2-01", write_set=["tests/test_wave2.py"], acceptance="tests/test_wave2.py", depends_on=["W1-01"])
    bench, provider = _bench(
        tmp_path,
        [
            _writes(("index.html", INDEX), ("tests/test_index.py", INDEX_TESTS)),
            {"done": True, "summary": "初稿", "files": ["index.html", "tests/test_index.py"]},
            {"verdict": "pass", "issues": []},
            {"done": True, "summary": "不用改", "files": []},
        ],
    )
    run = _run(bench, [w1, w2])
    first = await bench.execute_task(run, "W1-01")
    assert run.tasks["W1-01"]["state"] == "done", first
    provider.queue.append({"verdict": "fail", "issues": [{"text": "不应该被调用", "blocking": True, "kind": "缺陷"}]})
    result = await perform_peer_fix(
        bench,
        run,
        "W2-01",
        target_task="W1-01",
        reason="页面缺少 title",
        expected_behavior="有 title",
        evidence="测试要标题",
        call_stack=["W2-01"],
    )
    assert result["ok"] is False
    assert "没有改动" in result["error"]
    kinds = {str(item.get("kind") or "") for item in (run.artifacts.get("team_messages") or [])}
    assert "fix_done" not in kinds
    assert "<title>" not in (bench.run_directory(run) / "repo" / "index.html").read_text(encoding="utf-8")
    await bench.close()


@pytest.mark.asyncio
async def test_peer_fix_review_rejection_does_not_merge(tmp_path: Path) -> None:
    w1 = _page("W1-01", write_set=["index.html", "tests/test_index.py"], acceptance="tests/test_index.py")
    w2 = _page("W2-01", write_set=["tests/test_wave2.py"], acceptance="tests/test_wave2.py", depends_on=["W1-01"])
    changed = INDEX.replace("<h1>Hello</h1>", "<h1>Hello</h1><!-- rejected -->")
    bench, _provider = _bench(
        tmp_path,
        [
            _writes(("index.html", INDEX), ("tests/test_index.py", INDEX_TESTS)),
            {"done": True, "summary": "初稿", "files": ["index.html", "tests/test_index.py"]},
            {"verdict": "pass", "issues": []},
            _writes(("index.html", changed)),
            {"done": True, "summary": "改坏了", "files": ["index.html"]},
            {"verdict": "fail", "issues": [{"text": "不要改标题文案", "blocking": False, "kind": "缺陷"}]},
        ],
    )
    run = _run(bench, [w1, w2])
    first = await bench.execute_task(run, "W1-01")
    assert run.tasks["W1-01"]["state"] == "done", first
    result = await perform_peer_fix(
        bench,
        run,
        "W2-01",
        target_task="W1-01",
        reason="改文案",
        expected_behavior="保持 Hello",
        evidence="页面被改坏",
        call_stack=["W2-01"],
    )
    assert result["ok"] is False
    assert "评审" in result["error"]
    assert "rejected" not in (bench.run_directory(run) / "repo" / "index.html").read_text(encoding="utf-8")
    assert not any(event["kind"] == "task.peer_fix_completed" for event in run.events)
    await bench.close()


@pytest.mark.asyncio
async def test_peer_fix_does_not_commit_files_outside_the_write_set(tmp_path: Path) -> None:
    w1 = _page("W1-01", write_set=["index.html", "tests/test_index.py"], acceptance="tests/test_index.py")
    w2 = _page("W2-01", write_set=["tests/test_wave2.py"], acceptance="tests/test_wave2.py", depends_on=["W1-01"])
    leaking = '''from pathlib import Path

def test_leaks():
    Path("secret.txt").write_text("nope", encoding="utf-8")
    assert Path("index.html").exists()
'''
    bench, _provider = _bench(
        tmp_path,
        [
            _writes(("index.html", INDEX), ("tests/test_index.py", INDEX_TESTS)),
            {"done": True, "summary": "初稿", "files": ["index.html", "tests/test_index.py"]},
            {"verdict": "pass", "issues": []},
            {
                "tool_calls": [
                    {"name": "write_file", "arguments": {"path": "tests/test_index.py", "content": leaking}},
                    {"name": "run_command", "arguments": {"cmd": ["python", "-m", "pytest", "tests/test_index.py", "-q"]}},
                ]
            },
            {"done": True, "summary": "跑了会写集外文件的测试", "files": ["tests/test_index.py"]},
        ],
    )
    run = _run(bench, [w1, w2])
    first = await bench.execute_task(run, "W1-01")
    assert run.tasks["W1-01"]["state"] == "done", first
    result = await perform_peer_fix(
        bench,
        run,
        "W2-01",
        target_task="W1-01",
        reason="补测试",
        expected_behavior="只改写集内文件",
        evidence="secret.txt",
        call_stack=["W2-01"],
    )
    assert result["ok"] is False
    assert "写集外" in result["error"]
    repo = bench.run_directory(run) / "repo"
    assert not (repo / "secret.txt").exists()
    assert "secret.txt" not in (repo / "tests" / "test_index.py").read_text(encoding="utf-8")
    await bench.close()


@pytest.mark.asyncio
async def test_fix_request_sent_while_target_is_running_survives_done(tmp_path: Path) -> None:
    w1 = _page("W1-01", write_set=["index.html", "tests/test_index.py"], acceptance="tests/test_index.py")
    w2 = _page("W2-01", write_set=["tests/test_wave2.py"], acceptance="tests/test_wave2.py", depends_on=["W1-01"])
    bench, _provider = _bench(
        tmp_path,
        [
            _writes(("index.html", INDEX), ("tests/test_index.py", INDEX_TESTS)),
            {"done": True, "summary": "初稿", "files": ["index.html", "tests/test_index.py"]},
            {"verdict": "pass", "issues": []},
            _writes(("index.html", INDEX_WITH_TITLE)),
            {"done": True, "summary": "补上 title", "files": ["index.html"]},
            {"verdict": "pass", "issues": []},
        ],
    )
    run = _run(bench, [w1, w2])
    run.tasks["W1-01"]["state"] = "running"
    pending = await perform_peer_fix(
        bench,
        run,
        "W2-01",
        target_task="W1-01",
        reason="页面缺少 title",
        expected_behavior="<title>Hello</title>",
        evidence="下游测试",
        call_stack=["W2-01"],
    )
    assert pending["ok"] is True
    assert pending["pending"] is True
    assert run.artifacts["pending_peer_fixes"]["W1-01"]
    result = await bench.execute_task(run, "W1-01")
    assert run.tasks["W1-01"]["state"] == "done", (result, run.tasks["W1-01"].get("last_error"))
    text = (bench.run_directory(run) / "repo" / "index.html").read_text(encoding="utf-8")
    assert "<title>Hello</title>" in text
    kinds = {str(item.get("kind") or "") for item in (run.artifacts.get("team_messages") or [])}
    assert "fix_request" in kinds
    assert "fix_done" in kinds
    await bench.close()

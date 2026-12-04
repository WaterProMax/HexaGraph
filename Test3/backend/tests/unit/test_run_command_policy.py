from __future__ import annotations

from pathlib import Path

import pytest

from app.docs.checks import check_task_graph
from app.errors import CommandDenied
from app.schemas.common import AcceptanceCheck, Budget
from app.schemas.docs import DesignDoc, Module, SpecDoc, SpecItem, TaskCard, TaskGraph
from app.settings import load_profile


def _graph(cmd: list[str]) -> list[str]:
    spec = SpecDoc(
        features=[
            SpecItem(
                code="F1",
                kind="功能",
                title="t",
                scenario="S1",
                priority="P0",
                impact="x",
                acceptance=["a"],
                sources=["初步做法"],
            )
        ],
        scenarios=[{"code": "S1"}],
    )
    design = DesignDoc(modules=[Module(code="M1", name="m", responsibility="r", sources=["F1"])])
    tasks = []
    for code, kind in (("T1", "impl"), ("T2", "test")):
        tasks.append(
            TaskCard(
                code=code,
                title=code,
                kind=kind,
                module="M1",
                sources=["F1"],
                description="d",
                write_set=[f"{code}.py"],
                outputs=[f"{code}.py"],
                acceptance=[AcceptanceCheck(cmd=cmd, pass_criteria="ok", from_criterion="F1")],
                points=1,
                priority="P0",
                role="coder" if kind == "impl" else "tester",
                budget=Budget(),
            )
        )
    return check_task_graph(TaskGraph(tasks=tasks), spec, design, 40)


async def _run(cmd: list[str], tmp_path: Path, **extra):
    from app.tools.sandbox import run_command

    profile = load_profile()
    return await run_command(
        cmd,
        cwd=tmp_path,
        whitelist=list(profile["whitelist_prefixes"]),
        timeout=20,
        env_allow=["PATH"],
        forbidden=list(profile["forbidden_prefixes"]),
        **extra,
    )


@pytest.mark.asyncio
async def test_tier_c_is_denied_before_subprocess(tmp_path: Path, monkeypatch) -> None:
    def boom(*_args, **_kwargs):
        raise AssertionError("subprocess started")

    monkeypatch.setattr("app.tools.sandbox.asyncio.create_subprocess_exec", boom)
    with pytest.raises(CommandDenied, match="安全策略拒绝"):
        await _run(["node", "-e", "1"], tmp_path)


@pytest.mark.asyncio
async def test_tier_b_without_permission_is_denied(tmp_path: Path) -> None:
    with pytest.raises(CommandDenied, match="需要用户同意"):
        await _run(["npm", "install"], tmp_path)


@pytest.mark.asyncio
async def test_tier_b_permission_hook(tmp_path: Path, monkeypatch) -> None:
    calls: list[tuple] = []

    async def fake_exec(*args, **_kwargs):
        calls.append(args)

        class Proc:
            returncode = 0
            pid = 1

            def kill(self) -> None:
                return None

            async def wait(self) -> int:
                return 0

            async def communicate(self):
                return b"ok", None

        return Proc()

    monkeypatch.setattr("app.tools.sandbox.asyncio.create_subprocess_exec", fake_exec)

    async def allow(_argv, _verdict) -> bool:
        return True

    result = await _run(["npm", "install"], tmp_path, permission=allow)
    assert result["exit_code"] == 0
    assert len(calls) == 1

    async def deny(_argv, _verdict) -> bool:
        return False

    with pytest.raises(CommandDenied, match="需要用户同意"):
        await _run(["npm", "install"], tmp_path, permission=deny)


@pytest.mark.asyncio
async def test_tier_a_pytest_runs(tmp_path: Path) -> None:
    result = await _run(["pytest", "--version"], tmp_path)
    assert result["exit_code"] == 0


def test_plan_rejects_tier_b_and_c_acceptance_commands() -> None:
    for cmd in (["npx", "x"], ["node", "-e", "1"]):
        assert any("验收命令不可执行" in error for error in _graph(cmd)), cmd
    for cmd in (["npm", "test"], ["npm", "run", "build"]):
        assert not any("验收命令不可执行" in error for error in _graph(cmd)), cmd

from __future__ import annotations

from pathlib import Path

import pytest

from app.agents.runtime import RoleRegistry
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.services.runtime import Workbench, skip_reason_text
from app.settings import load_models, load_roles
from app.tools.command_policy import Classification


def test_skip_reason_separates_timeout_denial_and_skipped_tests() -> None:
    assert skip_reason_text("", {}, "安装项目依赖") == '因你拒绝了"安装项目依赖"，该任务被跳过'
    assert skip_reason_text("", {}, "", "安装项目依赖") == "有一步操作等你确认，超时未处理，该任务被跳过"
    assert skip_reason_text("", {"all_skipped": True}) == "测试全部被跳过，没有真正跑起来，已跳过"
    assert skip_reason_text("", {"zero_tests": True}) == "Agent 没有产出可验证的内容，已跳过"
    assert skip_reason_text("", {}) == "Agent 反复遇到同一个问题，已跳过"


@pytest.mark.asyncio
async def test_permission_timeout_does_not_look_like_a_refusal(tmp_path: Path) -> None:
    bench = Workbench(Gateway(load_models(), ScriptedProvider()), RoleRegistry(load_roles()), tmp_path)
    project = bench.create_project("perms")
    run = bench.create_run(project["id"], "idea")
    run.tasks["T-01"] = {"last_permission_denied": "旧的拒绝"}
    ask = bench._command_permission(run, "T-01")

    async def expired(*_args, **_kwargs):
        return "expired"

    bench.permissions.request = expired  # type: ignore[method-assign]
    verdict = Classification("B", "需要确认", "安装项目依赖")
    assert await ask(["npm", "install"], verdict) is False
    assert "last_permission_denied" not in run.tasks["T-01"]
    assert run.tasks["T-01"]["last_permission_expired"] == "安装项目依赖"

    async def allowed(*_args, **_kwargs):
        return "allowed"

    bench.permissions.request = allowed  # type: ignore[method-assign]
    assert await ask(["npm", "install"], verdict) is True
    assert "last_permission_denied" not in run.tasks["T-01"]
    assert "last_permission_expired" not in run.tasks["T-01"]
    await bench.close()


@pytest.mark.asyncio
async def test_manual_skip_records_the_reason(tmp_path: Path) -> None:
    bench = Workbench(Gateway(load_models(), ScriptedProvider()), RoleRegistry(load_roles()), tmp_path)
    project = bench.create_project("skip")
    run = bench.create_run(project["id"], "idea")
    run.tasks["T-01"] = {"code": "T-01", "state": "needs_human", "revision": 1}
    await bench.control_task(run, "T-01", "skip", 1, "范围不对，先不做")
    assert run.tasks["T-01"]["state"] == "skipped"
    assert run.tasks["T-01"]["skip_reason"] == "范围不对，先不做"
    assert "T-01" in run.skip_continue
    await bench.close()

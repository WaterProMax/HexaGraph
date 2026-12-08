from __future__ import annotations

import asyncio

import pytest

from app.policy.permissions import PermissionBroker


def _broker(timeout_s: float = 1.0) -> tuple[PermissionBroker, list]:
    events: list[tuple] = []
    broker = PermissionBroker(emit=lambda kind, task, payload: events.append((kind, task, payload)), timeout_s=timeout_s)
    return broker, events


async def _wait_pending(broker: PermissionBroker, run_id: str):
    for _ in range(50):
        pending = broker.pending(run_id)
        if pending:
            return pending[0]
        await asyncio.sleep(0.01)
    raise AssertionError("permission request did not become pending")


@pytest.mark.asyncio
async def test_allow_once_asks_again() -> None:
    broker, _events = _broker()
    first = asyncio.create_task(broker.request("run", "T-01", ["npm", "install"], "安装项目依赖", "B"))
    item = await _wait_pending(broker, "run")
    assert broker.resolve("run", item.id, "allow_once").status == "allowed_once"
    assert await first == "allowed"
    second = asyncio.create_task(broker.request("run", "T-01", ["npm", "install"], "安装项目依赖", "B"))
    again = await _wait_pending(broker, "run")
    broker.resolve("run", again.id, "deny")
    assert await second == "denied"


@pytest.mark.asyncio
async def test_allow_run_skips_later_waits() -> None:
    broker, events = _broker()
    first = asyncio.create_task(broker.request("run", "T-01", ["npm", "install", "left-pad"], "安装项目依赖", "B"))
    item = await _wait_pending(broker, "run")
    broker.resolve("run", item.id, "allow_run", actor="owner")
    assert await first == "allowed"
    assert await broker.request("run", "T-01", ["npm", "install", "left-pad"], "安装项目依赖", "B") == "allowed"
    other = asyncio.create_task(broker.request("run", "T-01", ["npm", "install", "other"], "安装项目依赖", "B"))
    again = await _wait_pending(broker, "run")
    broker.resolve("run", again.id, "deny")
    assert await other == "denied"
    assert any(event[0] == "permission.resolved" and event[2]["decision"] == "allow_run" for event in events)
    assert broker.deny_all("run") == 0
    asked_again = asyncio.create_task(
        broker.request("run", "T-01", ["npm", "install", "left-pad"], "安装项目依赖", "B")
    )
    pending = await _wait_pending(broker, "run")
    broker.resolve("run", pending.id, "deny")
    assert await asked_again == "denied"


@pytest.mark.asyncio
async def test_deny_timeout_and_deny_all() -> None:
    broker, events = _broker(timeout_s=0.05)
    denied = asyncio.create_task(broker.request("run", "T-01", ["npm", "install"], "安装", "B"))
    item = await _wait_pending(broker, "run")
    broker.resolve("run", item.id, "deny")
    assert await denied == "denied"

    expired = await broker.request("run", "T-02", ["node", "server.js"], "运行项目脚本", "B")
    assert expired == "expired"
    assert broker.pending("run") == []
    assert any(event[0] == "permission.expired" for event in events)

    broker.timeout_s = 1
    hung = asyncio.create_task(broker.request("run", "T-03", ["npx", "pkg"], "下载并运行外部程序", "B"))
    await _wait_pending(broker, "run")
    assert broker.deny_all("run") == 1
    assert await asyncio.wait_for(hung, 1) == "denied"
    assert any(
        event[0] == "permission.resolved" and event[2]["decision"] == "deny" and event[2]["actor"] == "system"
        for event in events
    )
    assert not any(item.run_id == "run" for item in broker._items.values())
    assert not broker._allow_run


@pytest.mark.asyncio
async def test_resolve_rejects_duplicates_and_unknown_ids() -> None:
    broker, _events = _broker()
    waiting = asyncio.create_task(broker.request("run", "T-01", ["npm", "install"], "安装", "B"))
    item = await _wait_pending(broker, "run")
    broker.resolve("run", item.id, "allow_once")
    await waiting
    with pytest.raises(ValueError, match="already resolved"):
        broker.resolve("run", item.id, "deny")
    with pytest.raises(KeyError):
        broker.resolve("run", "missing", "deny")


@pytest.mark.asyncio
async def test_argv_display_redacts_secrets() -> None:
    broker, _events = _broker()
    secret = "sk-abcdefghijklmnopqrstuvwxyz"
    waiting = asyncio.create_task(broker.request("run", "T-01", ["npm", "install", secret], "安装", "B"))
    item = await _wait_pending(broker, "run")
    assert secret not in item.argv_display
    broker.resolve("run", item.id, "deny")
    await waiting

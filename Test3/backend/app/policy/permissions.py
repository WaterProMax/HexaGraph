from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Literal

from app.execution.trace_log import redact_text

Decision = Literal["allow_once", "allow_run", "deny"]
Outcome = Literal["allowed", "denied", "expired"]


@dataclass
class PermissionRequest:
    id: str
    run_id: str
    task_code: str
    argv_display: str
    summary: str
    tier: str
    created_at: str
    status: str = "pending"


class PermissionBroker:
    """In-memory approval queue. Waiting never takes the run write lock."""

    def __init__(self, *, emit: Callable[[str, str, dict], None], timeout_s: float = 300.0) -> None:
        self._emit = emit
        self.timeout_s = timeout_s
        self._items: dict[str, PermissionRequest] = {}
        self._futures: dict[str, asyncio.Future[bool]] = {}
        self._keys: dict[str, tuple[str, ...]] = {}
        self._allow_run: set[tuple[str, ...]] = set()
        self._closed: dict[str, str] = {}

    @staticmethod
    def _cache_key(run_id: str, argv: list[str]) -> tuple[str, ...]:
        return (run_id, *argv)

    def _remember_closed(self, request_id: str, run_id: str) -> None:
        self._closed[request_id] = run_id
        self._items.pop(request_id, None)
        self._futures.pop(request_id, None)
        self._keys.pop(request_id, None)

    def _forget_run(self, run_id: str) -> None:
        for request_id, item in list(self._items.items()):
            if item.run_id == run_id:
                self._items.pop(request_id, None)
                self._futures.pop(request_id, None)
                self._keys.pop(request_id, None)
        self._closed = {request_id: owner for request_id, owner in self._closed.items() if owner != run_id}
        self._allow_run = {key for key in self._allow_run if key[0] != run_id}

    async def request(self, run_id: str, task_code: str, argv: list[str], summary: str, tier: str) -> Outcome:
        key = self._cache_key(run_id, argv)
        if key in self._allow_run:
            return "allowed"
        request_id = uuid.uuid4().hex
        display = redact_text(" ".join(argv))[:300]
        item = PermissionRequest(
            id=request_id,
            run_id=run_id,
            task_code=task_code,
            argv_display=display,
            summary=summary,
            tier=tier,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._items[request_id] = item
        self._futures[request_id] = future
        self._keys[request_id] = key
        self._emit(
            "permission.requested",
            task_code,
            {"id": request_id, "run_id": run_id, "summary": summary, "argv_display": display, "tier": tier},
        )
        try:
            allowed = await asyncio.wait_for(future, self.timeout_s)
        except TimeoutError:
            if item.status == "pending":
                item.status = "expired"
                self._emit("permission.expired", task_code, {"id": request_id, "run_id": run_id, "argv_display": display})
            self._remember_closed(request_id, run_id)
            return "expired"
        self._remember_closed(request_id, run_id)
        return "allowed" if allowed else "denied"

    def resolve(
        self,
        run_id: str,
        request_id: str,
        decision: Decision,
        *,
        actor: str = "owner",
    ) -> PermissionRequest:
        if request_id in self._closed:
            raise ValueError("already resolved")
        item = self._items.get(request_id)
        if item is None or item.run_id != run_id:
            raise KeyError(request_id)
        if item.status != "pending":
            raise ValueError("already resolved")
        if decision == "allow_run":
            self._allow_run.add(self._keys[request_id])
            item.status = "allowed_run"
            allowed = True
        elif decision == "allow_once":
            item.status = "allowed_once"
            allowed = True
        elif decision == "deny":
            item.status = "denied"
            allowed = False
        else:
            raise ValueError("already resolved")
        self._emit(
            "permission.resolved",
            item.task_code,
            {"id": request_id, "run_id": run_id, "decision": decision, "argv_display": item.argv_display, "actor": actor},
        )
        future = self._futures.get(request_id)
        if future is not None and not future.done():
            future.set_result(allowed)
        self._remember_closed(request_id, run_id)
        return item

    def pending(self, run_id: str) -> list[PermissionRequest]:
        return [item for item in self._items.values() if item.run_id == run_id and item.status == "pending"]

    def deny_all(self, run_id: str) -> int:
        count = 0
        for item in list(self._items.values()):
            if item.run_id != run_id or item.status != "pending":
                continue
            item.status = "denied"
            self._emit(
                "permission.resolved",
                item.task_code,
                {
                    "id": item.id,
                    "run_id": run_id,
                    "decision": "deny",
                    "argv_display": item.argv_display,
                    "actor": "system",
                },
            )
            future = self._futures.get(item.id)
            if future is not None and not future.done():
                future.set_result(False)
            count += 1
        self._forget_run(run_id)
        return count

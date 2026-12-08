"""Shared team board and inboxes for one legacy execution run.

Messages live on ``run.artifacts["team_messages"]`` so snapshots restore them.
The hub never writes another task's files; consult sessions are read-only and
run in the caller's turn, not inside the target's tool loop.
"""

from __future__ import annotations

import asyncio
import re
import threading
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.memory.store import SecretInBody, assert_no_secrets
from app.workspace.environment_plan import safe_text

TeamKind = Literal["note", "question", "answer", "review", "optimize", "fix_request", "fix_done", "handoff"]
_SK_TOKEN = re.compile(r"sk-[A-Za-z0-9_\-]{4,}")


class TeamMessage(BaseModel):
    seq: int
    run_id: str
    thread_id: str
    kind: TeamKind
    from_bot_id: str = ""
    from_name: str = ""
    from_task_code: str = ""
    from_role: str = ""
    to_bot_id: str = ""
    to_name: str = ""
    to_task_code: str = ""
    content: str
    refs: list[str] = Field(default_factory=list)
    created_at: str


class ExecutionTeamHub:
    def __init__(
        self,
        run: Any,
        *,
        emit: Callable[..., None],
        consult_runner: Callable[..., Awaitable[str]] | None = None,
        secrets: Callable[[], set[str]] | set[str] | None = None,
    ) -> None:
        self.run = run
        self.emit = emit
        self.consult_runner = consult_runner
        self.secrets = secrets
        self._async_lock = asyncio.Lock()
        self._data = threading.Lock()

    def list_team(self, run: Any | None = None) -> dict[str, Any]:
        target = run or self.run
        bots: dict[str, dict[str, str]] = {}
        tasks: list[dict[str, Any]] = []
        for code, task in (getattr(target, "tasks", None) or {}).items():
            card = task.get("card") or {}
            assignment = task.get("assignment") or {}
            bot_id = str(assignment.get("assignee_bot_id") or "")
            name = str(assignment.get("assignee_name") or "")
            if bot_id:
                bots[bot_id] = {"bot_id": bot_id, "name": name}
            tasks.append(
                {
                    "code": str(code),
                    "state": str(task.get("state") or ""),
                    "assignee_bot_id": bot_id,
                    "assignee_name": name,
                    "write_set": list(card.get("write_set") or []),
                    "module": str(card.get("module") or ""),
                    "last_coder_summary": str(task.get("last_coder_summary") or ""),
                }
            )
        return {"bots": list(bots.values()), "tasks": tasks}

    def read_notes(self, run: Any | None = None, since_seq: int = 0, limit: int = 20) -> list[dict[str, Any]]:
        target = run or self.run
        notes = [
            item
            for item in self._messages(target)
            if item.get("kind") == "note" and int(item.get("seq") or 0) > int(since_seq or 0)
        ]
        limit_n = max(int(limit or 0), 0)
        if limit_n == 0:
            return []
        return notes[-limit_n:]

    def post_note(self, run: Any, from_ctx: dict[str, Any], topic: str, content: str, files: list[str] | None = None) -> dict[str, Any]:
        title = str(topic or "").strip()
        body = content if not title else f"{title}\n{content}"
        return self._append(
            run,
            thread_id="board",
            kind="note",
            from_ctx=from_ctx,
            to_task="",
            content=body,
            refs=list(files or []),
        )

    def record(
        self,
        run: Any,
        from_ctx: dict[str, Any],
        *,
        kind: TeamKind,
        thread_id: str,
        content: str,
        to_task: str = "",
        to_bot_id: str = "",
        to_name: str = "",
        refs: list[str] | None = None,
    ) -> dict[str, Any]:
        message = self._append(
            run,
            thread_id=thread_id,
            kind=kind,
            from_ctx=from_ctx,
            to_task=to_task,
            to_bot_id=to_bot_id,
            to_name=to_name,
            content=content,
            refs=list(refs or []),
        )
        if to_task:
            self._deliver(run, to_task, int(message["seq"]))
        return message

    def send_direct(
        self,
        run: Any,
        from_ctx: dict[str, Any],
        target_task: str,
        content: str,
        *,
        kind: TeamKind = "question",
        to_bot_id: str = "",
        to_name: str = "",
    ) -> dict[str, Any]:
        message = self._append(
            run,
            thread_id=f"peer:{from_ctx.get('task_code') or ''}:{target_task}",
            kind=kind,
            from_ctx=from_ctx,
            to_task=target_task,
            to_bot_id=to_bot_id,
            to_name=to_name,
            content=content,
            refs=[],
        )
        self._deliver(run, target_task, int(message["seq"]))
        return message

    def drain_inbox(self, task_code: str, bot_id: str = "") -> list[dict[str, Any]]:
        _ = bot_id
        with self._data:
            box = self._inbox(self.run)
            seqs = [int(item) for item in (box.get(task_code) or [])]
            box[task_code] = []
            by_seq = {int(item["seq"]): item for item in self._messages(self.run)}
        return [by_seq[seq] for seq in seqs if seq in by_seq]

    async def ask_peer(
        self,
        run: Any,
        caller_ctx: dict[str, Any],
        target: str,
        question: str,
        call_stack: list[str] | None,
    ) -> dict[str, Any]:
        async with self._async_lock:
            resolved = self._resolve(run, target)
            if resolved is None:
                return {"ok": False, "error": "找不到对方任务或成员"}
            stack = [str(item) for item in (call_stack or [])]
            target_keys = {resolved["task_code"], resolved["bot_id"], resolved["name"]}
            if any(key and key in stack for key in target_keys):
                return {"ok": False, "error": "检测到循环提问，已阻止"}
            caller = str(caller_ctx.get("task_code") or "")
            limit = self._limit(run, "max_peer_questions_per_task", 5)
            used = int(self._quota(run, "questions").get(caller) or 0)
            if used >= limit:
                return {"ok": False, "error": "本任务的同伴提问次数已用尽"}
            self._quota(run, "questions")[caller] = used + 1
            question = self.redact(run, question)
            self.send_direct(run, caller_ctx, resolved["task_code"], question, kind="question", to_bot_id=resolved["bot_id"], to_name=resolved["name"])
            answer = "对方暂时无法回答"
            if self.consult_runner is not None:
                answer = str(await self.consult_runner(run, resolved, question, stack))
            answer = self.redact(run, answer)
            self.send_direct(
                run,
                {
                    "task_code": resolved["task_code"],
                    "bot_id": resolved["bot_id"],
                    "name": resolved["name"],
                    "role": "peer_consult",
                },
                caller,
                answer,
                kind="answer",
                to_bot_id=str(caller_ctx.get("bot_id") or ""),
                to_name=str(caller_ctx.get("name") or ""),
            )
            # The target should also see the answer that was given on its behalf.
            self._deliver(run, resolved["task_code"], int(self._messages(run)[-1]["seq"]))
            return {"ok": True, "answer": answer, "target": resolved["task_code"]}

    def note_fix_request(self, run: Any, caller: str) -> str | None:
        limit = self._limit(run, "max_peer_fix_requests_per_task", 2)
        used = int(self._quota(run, "fixes").get(caller) or 0)
        if used >= limit:
            return "本任务的跨任务修复请求次数已用尽"
        self._quota(run, "fixes")[caller] = used + 1
        return None

    def _append(
        self,
        run: Any,
        *,
        thread_id: str,
        kind: TeamKind,
        from_ctx: dict[str, Any],
        to_task: str,
        content: str,
        refs: list[str],
        to_bot_id: str = "",
        to_name: str = "",
    ) -> dict[str, Any]:
        clean = self._clean(run, content)
        with self._data:
            messages = self._messages(run)
            seq = int(messages[-1]["seq"]) + 1 if messages else 1
            message = TeamMessage(
                seq=seq,
                run_id=str(getattr(run, "id", "") or ""),
                thread_id=thread_id,
                kind=kind,
                from_bot_id=str(from_ctx.get("bot_id") or ""),
                from_name=str(from_ctx.get("name") or ""),
                from_task_code=str(from_ctx.get("task_code") or ""),
                from_role=str(from_ctx.get("role") or ""),
                to_bot_id=to_bot_id,
                to_name=to_name,
                to_task_code=to_task,
                content=clean,
                refs=[str(item) for item in refs],
                created_at=datetime.now(timezone.utc).isoformat(),
            )
            payload = message.model_dump()
            messages.append(payload)
        self.emit(
            run,
            "team.message",
            thread_id,
            {
                "seq": payload["seq"],
                "kind": kind,
                "thread_id": thread_id,
                "from_task_code": payload["from_task_code"],
                "to_task_code": to_task,
                "content": clean,
            },
        )
        return payload

    def redact(self, run: Any, content: str) -> str:
        """Redact before a model sees the text, not only before it is stored."""
        return self._clean(run, content)

    def _clean(self, run: Any, content: str) -> str:
        secrets = self._secrets(run)
        text = safe_text(str(content or ""), secrets)
        text = _SK_TOKEN.sub("[REDACTED]", text)
        try:
            assert_no_secrets({"content": text})
        except SecretInBody:
            text = "[REDACTED]"
        return text[:3000]

    def _secrets(self, run: Any) -> set[str]:
        provider = self.secrets
        if provider is None:
            return set()
        if isinstance(provider, set):
            return provider
        try:
            return set(provider() or [])
        except Exception:
            return set()

    def _messages(self, run: Any) -> list[dict[str, Any]]:
        artifacts = run.artifacts if isinstance(getattr(run, "artifacts", None), dict) else {}
        if not isinstance(getattr(run, "artifacts", None), dict):
            run.artifacts = artifacts
        return artifacts.setdefault("team_messages", [])

    def _inbox(self, run: Any) -> dict[str, list[int]]:
        artifacts = run.artifacts
        return artifacts.setdefault("team_inbox", {})

    def _quota(self, run: Any, name: str) -> dict[str, int]:
        quotas = run.artifacts.setdefault("team_quotas", {})
        return quotas.setdefault(name, {})

    def _deliver(self, run: Any, task_code: str, seq: int) -> None:
        if not task_code:
            return
        with self._data:
            box = self._inbox(run)
            items = box.setdefault(task_code, [])
            if seq not in items:
                items.append(seq)

    def _resolve(self, run: Any, target: str) -> dict[str, str] | None:
        wanted = str(target or "").strip()
        if not wanted:
            return None
        tasks = getattr(run, "tasks", None) or {}
        if wanted in tasks:
            return self._task_target(wanted, tasks[wanted])
        for code, task in tasks.items():
            assignment = task.get("assignment") or {}
            if wanted in {str(assignment.get("assignee_bot_id") or ""), str(assignment.get("assignee_name") or "")}:
                return self._task_target(str(code), task)
        return None

    @staticmethod
    def _task_target(code: str, task: dict[str, Any]) -> dict[str, str]:
        assignment = task.get("assignment") or {}
        return {
            "task_code": code,
            "bot_id": str(assignment.get("assignee_bot_id") or ""),
            "name": str(assignment.get("assignee_name") or code),
        }

    @staticmethod
    def _limit(run: Any, key: str, default: int) -> int:
        limits = getattr(run, "limits", None) or {}
        orch = limits.get("orchestrator") or {}
        try:
            return int(orch.get(key) or default)
        except (TypeError, ValueError):
            return default

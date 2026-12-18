"""Durable candidate-generation requests waiting for a safe run boundary."""
from __future__ import annotations

import asyncio
import hashlib
import json
from contextvars import Context
from pathlib import Path
from typing import Any

from app.execution.run_profile import run_approved_baseline_hashes
from app.schemas.rework import DecisionSubmit
from app.workspace.atomic import write_text_atomic

WAITING = {"waiting", "running"}


class ReworkDecisionQueue:
    def __init__(self, bench: Any):
        self.bench = bench
        self.jobs: dict[str, dict] = {}
        self.workers: dict[str, asyncio.Task] = {}
        for run in bench.runs.values():
            for path in self.directory(run).glob("*.json"):
                record = json.loads(path.read_text(encoding="utf-8"))
                if record.get("run_id") == run.id:
                    self.jobs[record["request_id"]] = record

    def directory(self, run: Any) -> Path:
        return self.bench.run_directory(run) / "requests" / "rework-decisions"

    def persist(self, job: dict) -> None:
        write_text_atomic(self.directory(self.bench.runs[job["run_id"]]) / f"{job['request_id']}.json",
                          json.dumps(job, ensure_ascii=False, indent=2))

    def has_pending(self, run_id: str) -> bool:
        return any(job["run_id"] == run_id and job["status"] in WAITING for job in self.jobs.values())

    def preview(self, run_id: str, problem_id: str) -> dict | None:
        rows = [job for job in self.jobs.values() if job["run_id"] == run_id and job["problem_id"] == problem_id]
        if not rows:
            return None
        job = max(rows, key=lambda row: row["updated_at"])
        return {key: job.get(key) for key in ("request_id", "status", "message", "candidate_id")}

    async def enqueue(self, problem_id: str, body: DecisionSubmit, actor: str) -> dict:
        from app.workflow.rework.service import ReworkConflict, ReworkInvalid, ReworkService

        service = ReworkService(self.bench)
        preview = await service.preview(problem_id)
        problem = preview["problem"]
        run = self.bench.runs[problem["run_id"]]
        if problem["revision"] != body.expected_revision:
            raise ReworkConflict("问题版本已改变，请重新核对修订差异")
        if body.decision != "approve" or preview["plan"]["route"] != "plan_rework" or not body.reason.strip():
            raise ReworkInvalid("只有已明确确认的局部候选生成请求可等待安全切换点")
        if not any(change.get("field_changes") for change in preview.get("plan_changes", [])) or preview.get("candidate"):
            raise ReworkConflict("需要有效的 Agent 局部建议，且尚未生成候选")
        frozen = {"run_id": run.id, "problem_id": problem_id, "body": body.model_dump(),
                  "actor": actor, "baseline_hashes": dict(run_approved_baseline_hashes(run))}
        request_id = hashlib.sha256(json.dumps(frozen, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if any(job["problem_id"] == problem_id and job["status"] in WAITING and job["request_id"] != request_id for job in self.jobs.values()):
            raise ReworkConflict("此问题已有待生成请求，请等待原请求完成，不能重复登记不同内容")
        old = self.jobs.get(request_id)
        if not old or old["status"] not in WAITING | {"succeeded"}:
            job = {**frozen, "request_id": request_id, "status": "waiting",
                "message": "请求已登记，等待当前批次结束后自动生成候选；不会自动批准或启动", "updated_at": self.bench.clock()}
            self.persist(job)
            self.jobs[request_id] = job
        self.start(request_id)
        return {"queued": True, "run_id": run.id, **self.preview(run.id, problem_id), "executed": False, "adopted": False}

    def start(self, request_id: str) -> None:
        if self.jobs[request_id]["status"] not in WAITING:
            return
        worker = self.workers.get(request_id)
        if not worker or worker.done():
            # A deferred worker must acquire the real lock, never inherit a
            # scheduler's reentrant scope or execution lease context.
            self.workers[request_id] = asyncio.create_task(self.process(request_id), context=Context())

    def recover(self) -> None:
        for request_id in self.jobs:
            self.start(request_id)

    async def process(self, request_id: str) -> None:
        from app.workflow.rework.service import ReworkConflict, ReworkForbidden, ReworkInvalid, ReworkService

        job = self.jobs[request_id]
        run = self.bench.runs[job["run_id"]]
        try:
            async with self.bench._run_locks.write_scope(run.id):
                service = ReworkService(self.bench)
                detail = await service.get(job["problem_id"])
                body = DecisionSubmit.model_validate(job["body"])
                # A crash after the decision commit must not generate twice.
                prior = next((decision for decision in detail["decisions"] if decision["actor"] == job["actor"]
                              and decision["expected_revision"] == body.expected_revision and decision["reason"] == body.reason
                              and decision["decision"] == "approve" and decision.get("candidate_id")), None)
                if prior:
                    candidate_id = prior["candidate_id"]
                else:
                    if dict(run_approved_baseline_hashes(run)) != job["baseline_hashes"]:
                        raise ReworkConflict("等待期间批准基线已改变，请重新审查建议")
                    if any(task.get("state") in {"running", "verifying"} for task in run.tasks.values()):
                        raise ReworkConflict("仍有未结束的任务，请核实后重新提交")
                    job.update(status="running", message="正在生成待审查候选", updated_at=self.bench.clock())
                    self.persist(job)
                    result = await service.decide(job["problem_id"], body, actor=job["actor"], actor_kind="human")
                    candidate_id = result["decision"]["candidate_id"]
                job.update(status="succeeded", message="候选已生成，请审查差异并人工批准", candidate_id=candidate_id,
                           updated_at=self.bench.clock())
                self.persist(job)
        except asyncio.CancelledError:
            job.update(status="waiting", message="服务已重启，原请求将在安全切换点继续处理", updated_at=self.bench.clock())
            self.persist(job)
            raise
        except Exception as exc:
            detail = str(exc) if isinstance(exc, (ReworkConflict, ReworkInvalid, ReworkForbidden)) else "候选生成失败，请查看返工详情"
            job.update(status="failed", message=detail, updated_at=self.bench.clock())
            self.persist(job)

    async def close(self) -> None:
        workers = [task for task in self.workers.values() if not task.done()]
        for task in workers:
            task.cancel()
        await asyncio.gather(*workers, return_exceptions=True)


def queue_for(bench: Any) -> ReworkDecisionQueue:
    queue = getattr(bench, "_rework_decision_queue", None)
    if queue is None:
        queue = bench._rework_decision_queue = ReworkDecisionQueue(bench)
    return queue

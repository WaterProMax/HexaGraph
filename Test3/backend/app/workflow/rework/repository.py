"""Persistence for the rework closed loop (RW-02).

``defects`` is the single problem store; this module adapts old payload-only
rows instead of maintaining a second lifecycle.  Every write here participates
in the caller's transaction.  Command receipts are idempotent by
``(run_id, command_id, idempotency_key)`` and the execution table carries a DB
uniqueness constraint for the one-active-execution rule.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.rework import (
    CommandReceipt,
    DiagnosisRecord,
    ProblemRecord,
    ReworkDecision,
    ReworkExecution,
    TaskBlocker,
    VerificationRecord,
)
from app.storage.models import (
    CommandReceiptRow,
    DefectRow,
    ReworkDecisionRow,
    ReworkDiagnosisRow,
    ReworkExecutionRow,
    ReworkVerificationRow,
    TaskBlockerRow,
)
from app.workflow.rework.policy import next_problem_state


class ProblemNotFound(LookupError):
    pass


class RevisionMismatch(ValueError):
    pass


class ActiveExecutionExists(ValueError):
    pass


class IdempotencyConflict(ValueError):
    pass


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def request_fingerprint(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _legacy_payload(row: DefectRow) -> dict[str, Any]:
    return dict(row.payload or {})


def problem_from_row(row: DefectRow) -> ProblemRecord:
    payload = _legacy_payload(row)
    task_code = row.task_code if row.task_code is not None else payload.get("task_code")
    source_refs = payload.get("source_refs") or []
    baseline = payload.get("baseline_hashes") or {}
    source_attempt = str(payload.get("source_attempt") or "")
    legacy_unbound = bool(
        payload.get("legacy_unbound")
        or (
            not source_refs
            and not source_attempt
            and not baseline
            and not payload.get("observed_commit")
        )
    )
    state = str(row.workflow_state or payload.get("workflow_state") or "reported")
    old_status = str(payload.get("status") or "")
    if old_status == "resolved" and state not in {"resolved"}:
        state = "resolved"
    elif legacy_unbound and state in {"reported", "planned", "fixing"}:
        state = "needs_triage"
    kind = str(row.kind or payload.get("kind") or ("unknown" if legacy_unbound else "implementation_defect"))
    return ProblemRecord(
        problem_id=row.defect_id,
        run_id=row.run_id,
        project_id=str(row.project_id or payload.get("project_id") or ""),
        kind=kind,  # type: ignore[arg-type]
        workflow_state=state,  # type: ignore[arg-type]
        severity=payload.get("severity") or "major",
        title=str(payload.get("title") or payload.get("detail") or ""),
        detail=str(payload.get("detail") or ""),
        source_refs=source_refs,
        source_attempt=source_attempt,
        baseline_hashes={str(k): str(v) for k, v in baseline.items()},
        observed_commit=str(payload.get("observed_commit") or ""),
        evidence_refs=list(payload.get("evidence_uris") or payload.get("evidence_refs") or []),
        signature=str(row.signature or payload.get("signature") or ""),
        revision=int(row.revision or payload.get("revision") or 1),
        schema_version=int(row.schema_version or payload.get("schema_version") or 1),
        task_code=str(task_code) if task_code else None,
        module_id=str(payload.get("module_id") or ""),
        related_requirement_id=payload.get("related_requirement_id"),
        legacy_unbound=legacy_unbound,
        latest_diagnosis_id=str(payload.get("latest_diagnosis_id") or ""),
        latest_decision_id=str(payload.get("latest_decision_id") or ""),
        latest_execution_id=str(payload.get("latest_execution_id") or ""),
        route_plan=payload.get("route_plan") if isinstance(payload.get("route_plan"), dict) else None,
        created_at=str(payload.get("created_at") or getattr(row, "created_at", "") or utcnow()),
        updated_at=str(payload.get("updated_at") or getattr(row, "updated_at", "") or utcnow()),
    )


def _write_problem(row: DefectRow, problem: ProblemRecord) -> None:
    row.run_id = problem.run_id
    row.task_code = problem.task_code
    row.project_id = problem.project_id
    row.kind = problem.kind
    row.workflow_state = problem.workflow_state
    row.signature = problem.signature
    row.revision = problem.revision
    row.schema_version = problem.schema_version
    row.updated_at = datetime.now(timezone.utc)
    row.payload = problem.model_dump(mode="json")


class ProblemRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, problem: ProblemRecord) -> ProblemRecord:
        if not problem.problem_id:
            problem.problem_id = str(uuid.uuid4())
        row = DefectRow(
            defect_id=problem.problem_id,
            run_id=problem.run_id,
            task_code=problem.task_code,
            payload={},
            project_id=problem.project_id,
            kind=problem.kind,
            workflow_state=problem.workflow_state,
            signature=problem.signature,
            revision=problem.revision,
            schema_version=problem.schema_version,
        )
        _write_problem(row, problem)
        self.session.add(row)
        await self.session.flush()
        return problem

    async def get(self, problem_id: str) -> ProblemRecord:
        row = await self.session.get(DefectRow, problem_id)
        if row is None:
            raise ProblemNotFound(problem_id)
        return problem_from_row(row)

    async def find_duplicate(self, run_id: str, signature: str) -> ProblemRecord | None:
        if not signature:
            return None
        rows = (
            (
                await self.session.execute(
                    select(DefectRow).where(
                        DefectRow.run_id == run_id,
                        DefectRow.signature == signature,
                    )
                )
            )
            .scalars()
            .all()
        )
        for row in rows:
            record = problem_from_row(row)
            if record.workflow_state not in {"resolved", "rejected", "accepted_risk"}:
                return record
        return None

    async def list(self, run_id: str, *, include_closed: bool = True) -> list[ProblemRecord]:
        rows = (
            (await self.session.execute(select(DefectRow).where(DefectRow.run_id == run_id)))
            .scalars()
            .all()
        )
        records = [problem_from_row(row) for row in rows]
        if not include_closed:
            records = [
                item
                for item in records
                if item.workflow_state not in {"resolved", "rejected", "accepted_risk"}
            ]
        records.sort(key=lambda item: (item.created_at, item.problem_id))
        return records

    async def transition(
        self,
        problem_id: str,
        event: str,
        *,
        expected_revision: int | None = None,
        patch: dict[str, Any] | None = None,
        reason: str = "",
        actor: str = "",
    ) -> ProblemRecord:
        row = await self.session.get(DefectRow, problem_id)
        if row is None:
            raise ProblemNotFound(problem_id)
        problem = problem_from_row(row)
        if expected_revision is not None and problem.revision != expected_revision:
            raise RevisionMismatch(
                f"problem revision changed: expected {expected_revision}, actual {problem.revision}"
            )
        problem.workflow_state = next_problem_state(problem.workflow_state, event)
        problem.revision += 1
        problem.updated_at = utcnow()
        if patch:
            for key, value in patch.items():
                if hasattr(problem, key):
                    setattr(problem, key, value)
        problem.detail = problem.detail or reason
        _write_problem(row, problem)
        await self.session.flush()
        return problem

    async def update_fields(self, problem_id: str, **fields: Any) -> ProblemRecord:
        row = await self.session.get(DefectRow, problem_id)
        if row is None:
            raise ProblemNotFound(problem_id)
        problem = problem_from_row(row)
        for key, value in fields.items():
            if hasattr(problem, key):
                setattr(problem, key, value)
        problem.updated_at = utcnow()
        _write_problem(row, problem)
        await self.session.flush()
        return problem


class DiagnosisRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(
        self, diagnosis: DiagnosisRecord, *, run_id: str = ""
    ) -> DiagnosisRecord:
        if not diagnosis.diagnosis_id:
            diagnosis.diagnosis_id = str(uuid.uuid4())
        self.session.add(
            ReworkDiagnosisRow(
                diagnosis_id=diagnosis.diagnosis_id,
                problem_id=diagnosis.problem_id,
                run_id=run_id,
                payload=diagnosis.model_dump(mode="json"),
                created_at=datetime.now(timezone.utc),
            )
        )
        await self.session.flush()
        return diagnosis

    async def latest(self, problem_id: str) -> DiagnosisRecord | None:
        row = (
            await self.session.execute(
                select(ReworkDiagnosisRow)
                .where(ReworkDiagnosisRow.problem_id == problem_id)
                .order_by(
                    ReworkDiagnosisRow.created_at.desc(),
                    text("rowid DESC"),
                )
            )
        ).scalars().first()
        return DiagnosisRecord.model_validate(row.payload) if row else None

    async def list(self, problem_id: str) -> list[DiagnosisRecord]:
        rows = (
            await self.session.execute(
                select(ReworkDiagnosisRow).where(ReworkDiagnosisRow.problem_id == problem_id)
            )
        ).scalars().all()
        return [DiagnosisRecord.model_validate(row.payload) for row in rows]


class DecisionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(self, decision: ReworkDecision, *, run_id: str = "") -> ReworkDecision:
        if not decision.decision_id:
            decision.decision_id = str(uuid.uuid4())
        if not decision.revision:
            decision.revision = 1
        self.session.add(
            ReworkDecisionRow(
                decision_id=decision.decision_id,
                problem_id=decision.problem_id,
                run_id=run_id,
                payload=decision.model_dump(mode="json"),
                created_at=datetime.now(timezone.utc),
            )
        )
        await self.session.flush()
        return decision

    async def latest(self, problem_id: str) -> ReworkDecision | None:
        row = (
            await self.session.execute(
                select(ReworkDecisionRow)
                .where(ReworkDecisionRow.problem_id == problem_id)
                .order_by(
                    ReworkDecisionRow.created_at.desc(),
                    text("rowid DESC"),
                )
            )
        ).scalars().first()
        return ReworkDecision.model_validate(row.payload) if row else None

    async def list(self, problem_id: str) -> list[ReworkDecision]:
        rows = (
            await self.session.execute(
                select(ReworkDecisionRow).where(ReworkDecisionRow.problem_id == problem_id)
            )
        ).scalars().all()
        return [ReworkDecision.model_validate(row.payload) for row in rows]

    async def bind_candidate(self, decision_id: str, candidate_id: str) -> None:
        """Attach the adopted candidate/CR to an already-approved decision."""
        row = await self.session.get(ReworkDecisionRow, decision_id)
        if row is None:
            return
        payload = dict(row.payload or {})
        payload["candidate_id"] = candidate_id
        row.payload = payload


class ExecutionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def active_for(self, problem_id: str) -> ReworkExecution | None:
        row = (
            await self.session.execute(
                select(ReworkExecutionRow).where(ReworkExecutionRow.active_problem_id == problem_id)
            )
        ).scalars().first()
        return ReworkExecution.model_validate(row.payload) if row else None

    async def add(self, execution: ReworkExecution, *, run_id: str = "") -> ReworkExecution:
        if not execution.execution_id:
            execution.execution_id = str(uuid.uuid4())
        existing = await self.active_for(execution.problem_id)
        if existing is not None:
            raise ActiveExecutionExists(execution.problem_id)
        execution.status = execution.status or "pending"
        row = ReworkExecutionRow(
            execution_id=execution.execution_id,
            problem_id=execution.problem_id,
            run_id=run_id,
            active_problem_id=execution.problem_id,
            status=execution.status,
            payload=execution.model_dump(mode="json"),
        )
        self.session.add(row)
        try:
            await self.session.flush()
        except IntegrityError as exc:  # pragma: no cover - race path, still guarded
            raise ActiveExecutionExists(execution.problem_id) from exc
        return execution

    async def update(self, execution: ReworkExecution) -> ReworkExecution:
        row = await self.session.get(ReworkExecutionRow, execution.execution_id)
        if row is None:
            raise ProblemNotFound(execution.execution_id)
        terminal = execution.status in {"succeeded", "failed", "cancelled", "unknown"}
        row.active_problem_id = None if terminal else execution.problem_id
        row.status = execution.status
        row.payload = execution.model_dump(mode="json")
        row.updated_at = datetime.now(timezone.utc)
        await self.session.flush()
        return execution

    async def list(self, problem_id: str) -> list[ReworkExecution]:
        rows = (
            await self.session.execute(
                select(ReworkExecutionRow).where(ReworkExecutionRow.problem_id == problem_id)
            )
        ).scalars().all()
        return [ReworkExecution.model_validate(row.payload) for row in rows]

    async def list_for_run(self, run_id: str) -> list[ReworkExecution]:
        rows = (
            await self.session.execute(
                select(ReworkExecutionRow).where(ReworkExecutionRow.run_id == run_id)
            )
        ).scalars().all()
        return [ReworkExecution.model_validate(row.payload) for row in rows]


class BlockerRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(self, blocker: TaskBlocker) -> TaskBlocker:
        if not blocker.blocker_id:
            blocker.blocker_id = str(uuid.uuid4())
        self.session.add(
            TaskBlockerRow(
                blocker_id=blocker.blocker_id,
                run_id=blocker.run_id,
                problem_id=blocker.problem_id,
                task_code=blocker.task_code,
                owner_kind=blocker.owner_kind,
                owner_id=blocker.owner_id,
                reason=blocker.reason,
                generation=blocker.generation,
                active=1 if blocker.active else 0,
                payload=blocker.model_dump(mode="json"),
            )
        )
        await self.session.flush()
        return blocker

    async def list(self, run_id: str, *, active_only: bool = True) -> list[TaskBlocker]:
        stmt = select(TaskBlockerRow).where(TaskBlockerRow.run_id == run_id)
        if active_only:
            stmt = stmt.where(TaskBlockerRow.active == 1)
        rows = (await self.session.execute(stmt)).scalars().all()
        return [TaskBlocker.model_validate(row.payload) for row in rows]

    async def active_for_task(self, run_id: str, task_code: str) -> list[TaskBlocker]:
        rows = (
            await self.session.execute(
                select(TaskBlockerRow).where(
                    TaskBlockerRow.run_id == run_id,
                    TaskBlockerRow.active == 1,
                    TaskBlockerRow.task_code.in_(["", task_code]),
                )
            )
        ).scalars().all()
        return [TaskBlocker.model_validate(row.payload) for row in rows]

    async def release(self, problem_id: str, *, owner_kind: str = "problem") -> int:
        rows = (
            await self.session.execute(
                select(TaskBlockerRow).where(
                    TaskBlockerRow.problem_id == problem_id,
                    TaskBlockerRow.owner_kind == owner_kind,
                    TaskBlockerRow.active == 1,
                )
            )
        ).scalars().all()
        for row in rows:
            payload = dict(row.payload or {})
            payload["active"] = False
            row.payload = payload
            row.active = 0
            row.updated_at = datetime.now(timezone.utc)
        await self.session.flush()
        return len(rows)


class VerificationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(self, record: VerificationRecord, *, run_id: str = "") -> VerificationRecord:
        if not record.verification_id:
            record.verification_id = str(uuid.uuid4())
        self.session.add(
            ReworkVerificationRow(
                verification_id=record.verification_id,
                problem_id=record.problem_id,
                run_id=run_id,
                check_id=record.check_id,
                task_code=record.task_code,
                payload=record.model_dump(mode="json"),
            )
        )
        await self.session.flush()
        return record

    async def list(self, problem_id: str) -> list[VerificationRecord]:
        rows = (
            await self.session.execute(
                select(ReworkVerificationRow).where(ReworkVerificationRow.problem_id == problem_id)
            )
        ).scalars().all()
        return [VerificationRecord.model_validate(row.payload) for row in rows]


class ReceiptRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def find(self, run_id: str, command_id: str, key: str) -> CommandReceipt | None:
        row = (
            await self.session.execute(
                select(CommandReceiptRow).where(
                    CommandReceiptRow.run_id == run_id,
                    CommandReceiptRow.command_id == command_id,
                    CommandReceiptRow.idempotency_key == key,
                )
            )
        ).scalars().first()
        return CommandReceipt.model_validate(row.payload) if row else None

    async def update_result(self, receipt_id: str, result: dict[str, Any], *, status: str) -> None:
        row = await self.session.get(CommandReceiptRow, receipt_id)
        if row is None:
            return
        payload = dict(row.payload or {})
        payload["result"] = result
        payload["status"] = status
        row.payload = payload
        row.status = status
        await self.session.flush()

    async def add(self, receipt: CommandReceipt) -> CommandReceipt:
        if not receipt.receipt_id:
            receipt.receipt_id = str(uuid.uuid4())
        self.session.add(
            CommandReceiptRow(
                receipt_id=receipt.receipt_id,
                run_id=receipt.run_id,
                command_id=receipt.command_id,
                idempotency_key=receipt.idempotency_key,
                request_hash=receipt.request_hash,
                expected_revision=receipt.expected_revision,
                status=receipt.status,
                active_execution_id=receipt.active_execution_id,
                payload=receipt.model_dump(mode="json"),
            )
        )
        try:
            await self.session.flush()
        except IntegrityError as exc:  # pragma: no cover - race path
            raise IdempotencyConflict(receipt.idempotency_key) from exc
        return receipt


__all__ = [
    "ActiveExecutionExists",
    "BlockerRepository",
    "DecisionRepository",
    "DiagnosisRepository",
    "ExecutionRepository",
    "IdempotencyConflict",
    "ProblemNotFound",
    "ProblemRepository",
    "ReceiptRepository",
    "RevisionMismatch",
    "VerificationRepository",
    "problem_from_row",
    "request_fingerprint",
    "utcnow",
]
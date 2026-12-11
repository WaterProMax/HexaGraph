"""Human module acceptance and defect back-flow (P5, contracts C.4 / C.5.7).

Acceptance and defects are a new domain beside the legacy whole-run acceptance
path.  ``Workbench.accept()``, force-pass and takeover are untouched: a defect
never becomes ``resolved`` automatically and an acceptance never triggers
``schedule`` / ``execute_task``.

Evidence rules:

* ``accepted`` requires non-empty ``evidence_uris`` and every task code must be
  successful; the URIs must already exist on those tasks.
* ``rejected`` also requires evidence (a review without evidence is not a
  review) and produces one open defect per task code.
* ``pending`` is recorded without evidence requirements.
* ``model_self_review=true`` is never accepted as proof; the HTTP layer rejects
  it before this service is reached.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.execution.dag import SUCCESS_STATES
from app.schemas.rework import ArtifactRef, ProblemRecord
from app.storage.models import DefectRow, ModuleAcceptanceRow
from app.workflow.rework.repository import ProblemRepository

ModuleAcceptanceStatus = Literal["pending", "accepted", "rejected"]
DefectStatus = Literal["open", "reopened", "resolved"]


class ModuleAcceptance(BaseModel):
    acceptance_id: str
    run_id: str
    module_id: str
    task_codes: list[str]
    status: ModuleAcceptanceStatus
    evidence_uris: list[str]
    reviewer: str
    comment: str = ""


class DefectRecord(BaseModel):
    defect_id: str
    run_id: str
    task_code: str
    module_id: str
    related_requirement_id: str | None = None
    evidence_uris: list[str]
    status: DefectStatus
    detail: str


class ModuleAcceptanceCreate(BaseModel):
    module_id: str
    task_codes: list[str] = Field(default_factory=list)
    status: ModuleAcceptanceStatus
    evidence_uris: list[str] = Field(default_factory=list)
    reviewer: str = ""
    comment: str = ""
    # Explicit problem coverage.  An acceptance without coverage records the
    # module fact but must not bulk-close every problem on the task.
    covers: list[str] = Field(default_factory=list)


class DefectCreate(BaseModel):
    task_code: str
    module_id: str
    related_requirement_id: str | None = None
    evidence_uris: list[str] = Field(default_factory=list)
    detail: str


class AcceptanceValidation(Exception):
    """Bad request payload: HTTP 400 validation_error."""


class AcceptanceForbidden(Exception):
    """Caller may not act for this reviewer: HTTP 403 forbidden."""


def _evidence_paths(task: dict[str, Any]) -> set[str]:
    paths: set[str] = set()
    for item in task.get("evidence") or []:
        if isinstance(item, dict):
            for key in ("path", "uri"):
                value = item.get(key)
                if value:
                    paths.add(str(value))
        elif item:
            paths.add(str(item))
    return paths


def _require_existing_evidence(run: Any, task_codes: list[str], evidence_uris: list[str]) -> None:
    if not task_codes:
        raise AcceptanceValidation("task_codes must not be empty")
    if not evidence_uris:
        raise AcceptanceValidation("evidence_uris is required")
    available: set[str] = set()
    for code in task_codes:
        task = run.tasks.get(code)
        if task is None:
            raise AcceptanceValidation(f"task not found: {code}")
        available |= _evidence_paths(task)
    missing = [uri for uri in evidence_uris if uri not in available]
    if missing:
        raise AcceptanceValidation(f"evidence not found on task: {', '.join(missing)}")


def _require_successful(run: Any, task_codes: list[str]) -> None:
    failing = [code for code in task_codes if (run.tasks.get(code) or {}).get("state") not in SUCCESS_STATES]
    if failing:
        raise AcceptanceValidation(f"task has no successful evidence: {', '.join(failing)}")


async def record_acceptance(
    session: AsyncSession,
    run: Any,
    data: ModuleAcceptanceCreate,
    *,
    actor: str,
) -> tuple[ModuleAcceptance, list[DefectRecord]]:
    if data.status == "accepted":
        _require_existing_evidence(run, data.task_codes, data.evidence_uris)
        _require_successful(run, data.task_codes)
    elif data.status == "rejected":
        _require_existing_evidence(run, data.task_codes, data.evidence_uris)

    acceptance = ModuleAcceptance(
        acceptance_id=str(uuid.uuid4()),
        run_id=str(run.id),
        module_id=data.module_id,
        task_codes=list(data.task_codes),
        status=data.status,
        evidence_uris=list(data.evidence_uris),
        reviewer=data.reviewer or actor,
        comment=data.comment,
    )
    session.add(
        ModuleAcceptanceRow(
            acceptance_id=acceptance.acceptance_id,
            run_id=acceptance.run_id,
            module_id=acceptance.module_id,
            payload=acceptance.model_dump(),
        )
    )
    if data.status == "accepted":
        await _resolve_open_defects(
            session, run, data.task_codes, acceptance.acceptance_id, covers=set(data.covers)
        )
    defects: list[DefectRecord] = []
    if data.status == "rejected":
        for code in data.task_codes:
            defects.append(
                await _insert_defect(
                    session,
                    run,
                    task_code=code,
                    module_id=data.module_id,
                    related_requirement_id=None,
                    evidence_uris=data.evidence_uris,
                    detail=data.comment or "module acceptance rejected",
                )
            )
    await session.flush()
    return acceptance, defects


async def create_defect(session: AsyncSession, run: Any, data: DefectCreate, *, actor: str) -> DefectRecord:
    task = run.tasks.get(data.task_code)
    if task is None:
        raise AcceptanceValidation(f"task not found: {data.task_code}")
    if not data.evidence_uris:
        raise AcceptanceValidation("evidence_uris is required")
    available = _evidence_paths(task)
    missing = [uri for uri in data.evidence_uris if uri not in available]
    if missing:
        raise AcceptanceValidation(f"evidence not found on task: {', '.join(missing)}")
    defect = await _insert_defect(
        session,
        run,
        task_code=data.task_code,
        module_id=data.module_id,
        related_requirement_id=data.related_requirement_id,
        evidence_uris=data.evidence_uris,
        detail=data.detail,
    )
    await session.flush()
    return defect


async def _insert_defect(
    session: AsyncSession,
    run: Any,
    *,
    task_code: str,
    module_id: str,
    related_requirement_id: str | None,
    evidence_uris: list[str],
    detail: str,
) -> DefectRecord:
    task = run.tasks.get(task_code) or {}
    attempt = task.get("attempt") or {}
    try:
        from app.execution.run_profile import run_approved_baseline_hashes

        baseline = dict(run_approved_baseline_hashes(run))
    except Exception:  # noqa: BLE001 - acceptance must remain total offline
        baseline = {}
    problem = ProblemRecord(
        problem_id=str(uuid.uuid4()),
        run_id=str(run.id),
        project_id=str(getattr(run, "project_id", "") or ""),
        kind="implementation_defect",
        workflow_state="reported",
        title=detail[:80],
        detail=detail,
        source_refs=[ArtifactRef(kind="task", id=task_code)],
        source_attempt=str(attempt.get("attempt_id") or ""),
        baseline_hashes=baseline,
        evidence_refs=list(evidence_uris),
        task_code=task_code,
        module_id=module_id,
        related_requirement_id=related_requirement_id,
    )
    await ProblemRepository(session).create(problem)
    defect = DefectRecord(
        defect_id=problem.problem_id,
        run_id=problem.run_id,
        task_code=task_code,
        module_id=module_id,
        related_requirement_id=related_requirement_id,
        evidence_uris=list(evidence_uris),
        status="open",
        detail=detail,
    )
    return defect


async def _resolve_open_defects(
    session: AsyncSession,
    run: Any,
    task_codes: list[str],
    acceptance_id: str,
    *,
    covers: set[str] | None = None,
) -> None:
    """Resolve only explicitly covered problems, never a whole task's backlog."""
    if not task_codes or not covers:
        return
    rows = (
        (
            await session.execute(
                select(DefectRow).where(
                    DefectRow.run_id == str(run.id),
                    DefectRow.defect_id.in_(sorted(covers)),
                )
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        payload = dict(row.payload or {})
        if payload.get("status") == "resolved" or row.workflow_state in {"resolved", "rejected", "accepted_risk"}:
            continue
        # Old payload-only rows have no source/attempt/baseline; they must be
        # located before any automatic acceptance can close them.
        if payload.get("legacy_unbound") or (
            not payload.get("source_refs")
            and not payload.get("source_attempt")
            and not payload.get("baseline_hashes")
        ):
            continue
        if row.task_code and row.task_code not in task_codes:
            continue
        payload["status"] = "resolved"
        payload["resolved_by_acceptance_id"] = acceptance_id
        payload["resolved_at"] = datetime.now(timezone.utc).isoformat()
        row.payload = payload
        row.workflow_state = "resolved"
        row.revision = int(row.revision or 1) + 1
    await session.flush()


async def list_acceptances(session: AsyncSession, run_id: str) -> list[ModuleAcceptance]:
    rows = (
        (await session.execute(select(ModuleAcceptanceRow).where(ModuleAcceptanceRow.run_id == run_id)))
        .scalars()
        .all()
    )
    return [ModuleAcceptance.model_validate(row.payload) for row in rows]


async def list_defects(session: AsyncSession, run_id: str) -> list[DefectRecord]:
    """Legacy response projection: only task-bound problems keep their shape."""
    problems = await ProblemRepository(session).list(run_id)
    items: list[DefectRecord] = []
    for problem in problems:
        if not problem.task_code:
            continue
        status: DefectStatus = "resolved" if problem.workflow_state == "resolved" else "open"
        items.append(
            DefectRecord(
                defect_id=problem.problem_id,
                run_id=problem.run_id,
                task_code=problem.task_code,
                module_id=problem.module_id,
                related_requirement_id=problem.related_requirement_id,
                evidence_uris=list(problem.evidence_refs),
                status=status,
                detail=problem.detail,
            )
        )
    return items


__all__ = [
    "AcceptanceForbidden",
    "AcceptanceValidation",
    "DefectCreate",
    "DefectRecord",
    "DefectStatus",
    "ModuleAcceptance",
    "ModuleAcceptanceCreate",
    "ModuleAcceptanceStatus",
    "create_defect",
    "list_acceptances",
    "list_defects",
    "record_acceptance",
]

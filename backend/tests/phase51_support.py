"""Shared isolated fixture for Phase 5.1 standard-entry reverify tests.

The Workbench here deliberately uses the default ExecutionPolicy: no
simulated executor and no local_execution_authorized test bypass.
"""

from __future__ import annotations

import copy
import subprocess
from pathlib import Path
from typing import Any

from app.agents.runtime import RoleRegistry
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.schemas.common import AcceptanceCheck, Budget
from app.schemas.docs import DesignDoc, SpecDoc, SpecItem, TaskCard, TaskGraph
from app.schemas.rework import (
    ProblemCreate,
    ReworkExecution,
    TaskBlocker,
)
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.storage.models import ProjectRow, RunRow
from app.workflow.rework.repository import (
    BlockerRepository,
    ExecutionRepository,
    ProblemRepository,
)
from app.workflow.rework.service import ReworkService


def _card(code: str, *, depends_on: list[str] | None = None) -> TaskCard:
    return TaskCard.model_validate({
        "code": code, "title": code, "kind": "impl", "module": "M1", "sources": ["F1"],
        "description": "Phase 5.1 fixture task", "write_set": [f"src/{code.lower()}.js", f"tests/test_{code.lower()}.js"],
        "outputs": [f"src/{code.lower()}.js", f"tests/test_{code.lower()}.js"],
        "acceptance": [AcceptanceCheck(
            cmd=["node", "--test", f"tests/test_{code.lower()}.js"],
            pass_criteria="passes", from_criterion="F1",
        )],
        "depends_on": list(depends_on or []), "points": 1, "priority": "P0",
        "role": "coder", "budget": Budget(),
    })


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=False,
        env={
            "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "GIT_AUTHOR_NAME": "Phase51", "GIT_AUTHOR_EMAIL": "phase51@example.invalid",
            "GIT_COMMITTER_NAME": "Phase51", "GIT_COMMITTER_EMAIL": "phase51@example.invalid",
            "HOME": str(repo.parent),
        },
    )
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr}")
    return result.stdout.strip()


async def seed_standard_phase51(
    root: Path,
    *,
    extra_problem: bool = False,
    plan_gap: bool = False,
) -> dict[str, Any]:
    data_dir = root / "data"
    projects_root = root / "projects"
    provider = ScriptedProvider()
    bench = Workbench(
        Gateway(load_models(), provider, data_dir=data_dir),
        RoleRegistry(load_roles()),
        data_dir,
        execution_policy=ExecutionPolicy(),
        projects_root=projects_root,
        project_auto_push=False,
    )
    await bench._ensure_db()
    project = bench.create_project("Phase 5.1 Standard Reverifiy")
    run = bench.create_run(project["id"], "Offline bookkeeping")
    async with bench.db_session() as session:
        session.add(ProjectRow(id=project["id"], name=project["name"]))
        session.add(RunRow(id=run.id, project_id=project["id"], idea="phase51", limits_json="{}"))
        await session.commit()
    run.artifacts["spec"] = SpecDoc(features=[SpecItem(
        code="F1", kind="功能", title="bookkeeping", priority="P0",
        acceptance=["records work"], sources=[],
    )]).model_dump()
    design = DesignDoc.model_validate({
        "modules": [{"code": "M1", "name": "records", "responsibility": "records",
                     "sources": ["F1"], "depends_on": [], "provides": [], "data": []}],
        "interfaces": [],
    })
    run.artifacts["design"] = design.model_dump()
    tasks = [_card("T01"), _card("T02", depends_on=["T01"]), _card("T03")]
    run.artifacts["plan"] = TaskGraph(tasks=tasks).model_dump()
    for key in ("SPEC", "DESIGN", "PLAN"):
        bench._record_approved_baseline(run, key, run.artifacts[key.lower()])
    bench._materialize_tasks(run)

    repo = bench.run_directory(run) / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    for code in ("T01", "T02", "T03"):
        (repo / "src").mkdir(exist_ok=True)
        (repo / "tests").mkdir(exist_ok=True)
        (repo / "src" / f"{code.lower()}.js").write_text(f"module.exports = '{code}';\n")
        (repo / "tests" / f"test_{code.lower()}.js").write_text(
            "const {test} = require('node:test'); const assert = require('node:assert/strict');\n"
            f"test('{code}', () => assert.equal(require('../src/{code.lower()}'), '{code}'));\n"
        )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "seed phase51")
    head = _git(repo, "rev-parse", "HEAD")

    service = ReworkService(bench)
    problem_ids: list[str] = []
    execution_ids: dict[str, str] = {}
    attempt_ids: dict[str, str] = {}

    if plan_gap:
        response = await service.report(
            run.id,
            ProblemCreate(
                kind="plan_gap", title="T01 plan gap", detail="T01 test scope missing",
                task_code="T01", source_refs=[{"kind": "task", "id": "T01"}],
                evidence_refs=["file://phase51-plan-gap.log"], signature="phase51-plan-gap",
            ),
            actor="planner",
        )
        problem_id = response["problem"]["problem_id"]
        await service.submit_diagnosis(problem_id, {
            "candidate_kind": "plan_gap",
            "target_candidates": [{"kind": "task", "id": "T01"}],
            "facts": ["T01 test scope missing"],
        }, actor="planner")
        old_attempt = {
            "attempt_id": "attempt-T01-old", "purpose": "implementation", "status": "finished_ok",
            "baseline_hashes": dict(run.approved_baseline_hashes),
            "integration_ref": "refs/heads/main", "integration_head": head,
            "commit": head, "repo": str(repo),
        }
        run.tasks["T01"].update(
            state="done", attempt=copy.deepcopy(old_attempt),
            attempt_history=[copy.deepcopy(old_attempt)],
        )
        run.tasks["T02"].update(
            state="blocked", blocked_by=[], waiting_on=[], rework_blocked_by=[problem_id],
        )
        candidate_id = "candidate-phase51-plan"
        run.artifacts.setdefault("workflow_candidates", {})[candidate_id] = {
            "candidate_id": candidate_id, "status": "adopted", "changed_keys": ["PLAN"],
            "rework_problem_id": problem_id, "source_kind": "rework",
        }
        run.artifacts.setdefault("rework_candidate_links", {})[problem_id] = candidate_id
        # Historical runs keep a non-active automation artifact; scoped
        # reverify must not require a whole-run lease for its own task.
        run.artifacts["automation"] = {
            "status": "waiting_decision", "gate_id": "gate-phase51-plan",
            "plan_hash": "", "revision": run.revision,
        }
        async with bench.db_session() as session:
            await ProblemRepository(session).update_fields(
                problem_id, workflow_state="fixing",
            )
            for blocker_code in ("T01", "T02"):
                await BlockerRepository(session).add(TaskBlocker(
                    run_id=run.id, problem_id=problem_id, task_code=blocker_code,
                    owner_kind="problem", owner_id=problem_id, reason="rework required",
                    generation="gen-plan-gap",
                ))
            await session.commit()
        bench.rework_blockers.setdefault(run.id, {})
        for blocker_code in ("T01", "T02"):
            bench.rework_blockers[run.id].setdefault(blocker_code, {})[problem_id] = "rework required"
        run.tasks["T01"]["rework_blocked_by"] = [problem_id]
        bench._refresh_ready(run)
        bench._persist_snapshot(run)
        return {
            "bench": bench,
            "run": run,
            "project": project,
            "repo": repo,
            "head": head,
            "problem_id": problem_id,
            "second_problem_id": "",
            "execution_ids": execution_ids,
            "attempt_ids": attempt_ids,
            "provider": provider,
        }

    async def seed_problem(code: str, signature: str) -> str:
        response = await service.report(
            run.id,
            ProblemCreate(
                kind="implementation_defect", title=f"{code} failed", detail=f"{code} acceptance failure",
                task_code=code, source_refs=[{"kind": "task", "id": code}],
                evidence_refs=["file://phase51.log"], signature=signature,
            ),
            actor="reviewer",
        )
        problem_id = response["problem"]["problem_id"]
        await service.submit_diagnosis(problem_id, {
            "candidate_kind": "implementation_defect",
            "target_candidates": [{"kind": "task", "id": code}],
            "facts": [f"{code} acceptance failed"],
        }, actor="reviewer")
        attempt_id = f"attempt-{code}"
        attempt = {
            "attempt_id": attempt_id, "purpose": "repair", "status": "finished_ok",
            "baseline_hashes": dict(run.approved_baseline_hashes),
            "integration_ref": "refs/heads/main", "integration_head": head,
            "commit": head, "repo": str(repo),
        }
        task = run.tasks[code]
        task.update(state="done", attempt=copy.deepcopy(attempt), attempt_history=[copy.deepcopy(attempt)])
        execution_id = f"exec-{code}"
        async with bench.db_session() as session:
            execution = ReworkExecution(
                execution_id=execution_id, problem_id=problem_id,
                decision_id=f"decision-{code}", repair_task_codes=[code],
                attempt_ids=[attempt_id], generation=f"gen-{code}", round=1, status="pending",
            )
            executions = ExecutionRepository(session)
            await executions.add(execution, run_id=run.id)
            execution.status = "succeeded"
            await executions.update(execution)
            current = await ProblemRepository(session).get(problem_id)
            await ProblemRepository(session).update_fields(
                problem_id, workflow_state="fixing", latest_execution_id=execution_id,
            )
            for blocker_code in (code, "T02") if code == "T01" else (code,):
                await BlockerRepository(session).add(TaskBlocker(
                    run_id=run.id, problem_id=problem_id, task_code=blocker_code,
                    owner_kind="problem", owner_id=problem_id, reason="rework required",
                    generation=f"gen-{code}",
                ))
            await session.commit()
        bench.rework_blockers.setdefault(run.id, {})
        for blocker_code in (code, "T02") if code == "T01" else (code,):
            bench.rework_blockers[run.id].setdefault(blocker_code, {})[problem_id] = "rework required"
        task["rework_blocked_by"] = [problem_id]
        problem_ids.append(problem_id)
        execution_ids[problem_id] = execution_id
        attempt_ids[problem_id] = attempt_id
        return problem_id

    first_problem = await seed_problem("T01", "phase51-A")
    run.tasks["T02"].update(state="blocked", blocked_by=[], waiting_on=[], rework_blocked_by=[first_problem])
    second_problem = ""
    if extra_problem:
        second_problem = await seed_problem("T03", "phase51-B")
        run.tasks["T03"]["tokens_used"] = 777
    bench._refresh_ready(run)
    bench._persist_snapshot(run)
    return {
        "bench": bench,
        "run": run,
        "project": project,
        "repo": repo,
        "head": head,
        "problem_id": first_problem,
        "second_problem_id": second_problem,
        "execution_ids": execution_ids,
        "attempt_ids": attempt_ids,
        "provider": provider,
    }

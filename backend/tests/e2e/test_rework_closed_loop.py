"""End-to-end HTTP closed loop on an isolated workbench.

This fixture uses the product HTTP routes and a *simulated* executor.  It proves
the rule/state/verification mechanics, not real model accuracy or real Git
tooling; those are reported separately in the acceptance notes.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.agents.runtime import RoleRegistry
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.main import create_app
from app.schemas.common import AcceptanceCheck, Budget
from app.schemas.docs import TaskCard, TaskGraph
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.storage.models import ProjectRow, RunRow

EVIDENCE = "file://logs/rework-e2e.log"


def _card(code: str, depends_on: list[str] | None = None) -> dict:
    return TaskCard.model_validate(
        {
            "code": code,
            "title": code,
            "kind": "impl",
            "module": "M1",
            "sources": ["F1"],
            "description": "d",
            "write_set": [f"src/{code.lower()}.py"],
            "outputs": [f"src/{code.lower()}.py"],
            "acceptance": [
                AcceptanceCheck(
                    cmd=["python", "-m", "pytest", f"tests/test_{code.lower()}.py", "-q"],
                    pass_criteria="ok",
                    from_criterion="F1",
                )
            ],
            "depends_on": list(depends_on or []),
            "points": 2,
            "priority": "P0",
            "role": "coder",
            "budget": Budget(),
        }
    ).model_dump()


async def setup(tmp_path: Path):
    data = tmp_path / "data"
    bench = Workbench(
        Gateway(load_models(), ScriptedProvider()),
        RoleRegistry(load_roles()),
        data,
        execution_policy=ExecutionPolicy(simulated=True, local_execution_authorized=True),
    )
    project = bench.create_project("Rework E2E")
    run = bench.create_run(project["id"], "rework")
    run.artifacts["plan"] = TaskGraph.model_validate(
        {"tasks": [_card("T-01"), _card("T-02", ["T-01"])]}
    ).model_dump()
    bench._materialize_tasks(run)
    run.tasks["T-01"]["state"] = "done"
    run.tasks["T-01"]["evidence"] = [{"kind": "command", "summary": "ok", "path": EVIDENCE}]
    app = create_app()
    app.state.workbench = bench
    await bench._ensure_db()
    async with bench.db_session() as session:
        session.add(ProjectRow(id=project["id"], name=project["name"]))
        session.add(RunRow(id=run.id, project_id=project["id"], idea="rework", limits_json="{}"))
        await session.commit()
    return app, bench, run


@pytest.mark.asyncio
async def test_http_closed_loop_and_restart(tmp_path: Path) -> None:
    app, bench, run = await setup(tmp_path)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
        ) as client:
            reported = await client.post(
                f"/api/runs/{run.id}/problems",
                json={
                    "kind": "implementation_defect",
                    "detail": "T-01 violates C-02",
                    "task_code": "T-01",
                    "source_refs": [{"kind": "task", "id": "T-01"}],
                    "evidence_refs": [EVIDENCE],
                    "signature": "e2e-sig",
                },
                headers={"X-Bot-Id": "reviewer"},
            )
            assert reported.status_code == 201, reported.text
            problem_id = reported.json()["problem"]["problem_id"]
            diagnosed = await client.post(
                f"/api/problems/{problem_id}/diagnoses",
                json={
                    "candidate_kind": "implementation_defect",
                    "target_candidates": [{"kind": "task", "id": "T-01"}],
                    "facts": ["check failed"],
                },
                headers={"X-Bot-Id": "reviewer"},
            )
            assert diagnosed.status_code == 201, diagnosed.text
            revision = diagnosed.json()["problem"]["revision"]
            decided = await client.post(
                f"/api/problems/{problem_id}/decisions",
                json={
                    "decision": "approve",
                    "reason": "same-baseline repair",
                    "expected_revision": revision,
                    "target_refs": [{"kind": "task", "id": "T-01"}],
                },
                headers={"X-Actor": "owner"},
            )
            assert decided.status_code == 201, decided.text
            revision = decided.json()["problem"]["revision"]
            executed = await client.post(
                f"/api/problems/{problem_id}/execute",
                json={"expected_revision": revision, "idempotency_key": "e2e-exec"},
                headers={"X-Actor": "owner"},
            )
            assert executed.status_code == 202, executed.text
            assert executed.json()["execution"]["status"] == "succeeded"

        assert bench.runs[run.id].tasks["T-01"]["attempt"]["purpose"] == "repair"
        bench._refresh_ready(bench.runs[run.id])
        # T-02 consumes T-01; it must stay blocked until the problem is verified,
        # not become ready as soon as the repair attempt finishes.
        assert bench.runs[run.id].tasks["T-02"]["state"] == "blocked"

        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
        ) as client:
            verified = await client.post(
                f"/api/problems/{problem_id}/verifications",
                json={
                    "check_id": "T-01:acceptance",
                    "task_code": "T-01",
                    "attempt_id": bench.runs[run.id].tasks["T-01"]["attempt"]["attempt_id"],
                    "evidence_refs": [EVIDENCE],
                    "result": "passed",
                    "input_fingerprint": "i",
                    "integration_sha": "sha",
                    "reviewer": "independent",
                    "reviewer_kind": "independent_reviewer",
                },
                headers={"X-Actor": "owner"},
            )
            assert verified.status_code == 201, verified.text
            assert verified.json()["problem"]["workflow_state"] == "resolved"
            assert bench.runs[run.id].tasks["T-02"]["state"] == "ready"
            listed = await client.get(f"/api/runs/{run.id}/reworks")
            assert listed.json()["items"][0]["workflow_state"] == "resolved"
    finally:
        await bench.close()
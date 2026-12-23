"""Isolated browser fixture for Phase 5.1 standard-entry reverify authorization.

Uses the default ExecutionPolicy (no simulated executor, no local test
authorization bypass, no automation lease).  Only the temporary fixture data,
repo and real Node acceptance command are created here.
"""

from __future__ import annotations

import argparse
import os
import tempfile
from contextlib import asynccontextmanager
from contextlib import nullcontext
from pathlib import Path

import uvicorn
from fastapi import HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.execution.authorization import local_execution_test_authorized
from app.main import create_app
from app.workflow.rework.repository import BlockerRepository, ProblemRepository, ExecutionRepository
from tests.phase51_support import seed_standard_phase51


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--port", type=int, default=int(os.environ.get("TEST3_E2E_API_PORT", "8785")))
    args = parser.parse_args()
    temp_dir = (
        tempfile.TemporaryDirectory(prefix="hexagraph-phase51-e2e-")
        if args.data_dir is None else nullcontext(None)
    )
    with temp_dir as tmp:
        root = args.data_dir or Path(tmp)

        @asynccontextmanager
        async def lifespan(app):
            seeded = await seed_standard_phase51(root)
            app.state.workbench = seeded["bench"]
            app.state.seeded = seeded
            print(f"PHASE51_RUN_ID={seeded['run'].id}", flush=True)
            try:
                yield
            finally:
                await seeded["bench"].close()

        app = create_app()
        app.router.lifespan_context = lifespan

        @app.get("/api/e2e/phase51", include_in_schema=False)
        async def phase51_state():
            bench = app.state.workbench
            seeded = app.state.seeded
            run = seeded["run"]
            async with bench.db_session() as session:
                problems = await ProblemRepository(session).list(run.id, include_closed=True)
                blockers = await BlockerRepository(session).list(run.id)
                executions = await ExecutionRepository(session).list_for_run(run.id)
            return {
                "run_id": run.id,
                "project_id": run.project_id,
                "problem_id": seeded["problem_id"],
                "tasks": {code: task.get("state") for code, task in run.tasks.items()},
                "rework_blocked_by": {code: task.get("rework_blocked_by") for code, task in run.tasks.items()},
                "problems": [{"problem_id": item.problem_id, "state": item.workflow_state} for item in problems],
                "active_blockers": [item.model_dump(mode="json") for item in blockers],
                "executions": [item.model_dump(mode="json") for item in executions],
                "local_execution_authorized": local_execution_test_authorized(bench),
                "simulated": bench.simulated_executor is not None,
                "automation_leases": len(bench.automation.leases),
            }

        dist = Path(__file__).resolve().parents[3] / "frontend/dist"
        if dist.is_dir():
            app.mount("/assets", StaticFiles(directory=dist / "assets"), name="phase51-assets")

            @app.get("/{path:path}", include_in_schema=False)
            async def frontend(path: str):
                if path.startswith("api/"):
                    raise HTTPException(404)
                return FileResponse(dist / "index.html")

        uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()

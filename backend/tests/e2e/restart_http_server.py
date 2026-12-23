"""Isolated browser fixture: real timeout, owner resume, real Node/Git/HTTP."""
from __future__ import annotations

import asyncio
import os
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn

from app.main import create_app
from tests.e2e.test_project_automation import body, setup


def main():
    @asynccontextmanager
    async def lifespan(app):
        bench, run, _project, gate, _provider = await setup(Path(tempfile.mkdtemp(prefix="hexagraph-restart-e2e-")))
        app.state.workbench = bench
        app.state.run_id = run.id
        original = bench.prepare_automation_environment

        async def interrupted_prepare(_run, _repo, **_kwargs):
            task = run.tasks["T01"]
            bench._set_state(run, task, "scheduled")
            bench._begin_attempt(run, task, "T01", repo=bench._ensure_run_repo(run), branch=bench._task_branch(run, "T01"))
            await asyncio.Event().wait()

        bench.prepare_automation_environment = interrupted_prepare
        bench.automation.timeout_s = .05
        await bench.automation.start(run, **{k: v for k, v in body(run, gate).items() if k != "confirm_local_execution"})
        await bench.automation.tasks[run.id]
        assert bench.automation.state(run)["status"] == "blocked"
        assert run.tasks["T01"]["needs_reconciliation"]
        assert run.tasks["T01"]["state"] == "ready"
        bench.prepare_automation_environment = original
        bench.automation.timeout_s = 120
        try:
            yield
        finally:
            await bench.close()

    app = create_app()
    app.router.lifespan_context = lifespan

    @app.get("/api/e2e/restart", include_in_schema=False)
    async def state():
        return {"run_id": app.state.run_id}

    port = int(os.environ.get("TEST3_E2E_API_PORT", "8783"))
    uvicorn.run(app, host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()

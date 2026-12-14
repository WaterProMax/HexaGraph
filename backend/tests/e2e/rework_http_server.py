"""Dedicated browser server for the rework closed-loop spec.

Test-only.  It never registers routes into production ``create_app``; the small
``/api/e2e/rework`` state route lives only on the local app object created here.
"""

from __future__ import annotations

import argparse
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.execution.baseline import hash_artifact
from app.main import create_app
from app.schemas.docs import SpecDoc
from app.workflow.rework.failures import record_failure
from app.workflow.rework.plan_repair import repair_plan_dependencies
from app.workflow.rework.task_revision import TaskRevisionProposal, propose_revision
from tests.e2e.test_rework_closed_loop import setup
from tests.unit.test_recovery_plan_dependencies import recovery_design, recovery_graph


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--port", type=int, default=8782)
    args = parser.parse_args()
    root = args.data_dir or Path(tempfile.mkdtemp(prefix="hexagraph-rework-e2e-"))

    @asynccontextmanager
    async def lifespan(app):
        app_obj, bench, run = await setup(root)
        app.state.workbench = bench
        project = bench.create_project("Recovery browser")
        recovery = bench.create_run(project["id"], "accounting dependency recovery")
        recovery.artifacts.update(plan=recovery_graph().model_dump(), design=recovery_design().model_dump(),
            spec=SpecDoc(features=[{"code": "F1", "kind": "功能", "title": "accounting", "acceptance": ["works"], "sources": ["S1"], "priority": "P0"}]).model_dump())
        for key in ("SPEC", "DESIGN", "PLAN"):
            bench._record_approved_baseline(recovery, key, recovery.artifacts[key.lower()])
        bench._materialize_tasks(recovery)
        recovery.engine.current = "6"
        recovery.tasks["CORE"]["state"] = "failed"
        recovery.tasks["CORE"]["last_error"] = "command_unavailable: grep"
        recovery.tasks["FIXTURE"]["state"] = "done"
        recovery.tasks["FIXTURE"]["tokens_used"] = 123
        app.state.recovery_run_id = recovery.id
        local = bench.create_run(project["id"], "local task revision review")
        graph, _ = repair_plan_dependencies(recovery_graph(), recovery_design())
        local.artifacts.update(plan=graph.model_dump(), design=recovery_design().model_dump(), spec=recovery.artifacts["spec"])
        for key in ("SPEC", "DESIGN", "PLAN"):
            bench._record_approved_baseline(local, key, local.artifacts[key.lower()])
        bench._materialize_tasks(local)
        local.engine.current = "6"
        local.artifacts["automation"] = {"status": "waiting_decision"}
        local.tasks["FIXTURE"].update(state="done", tokens_used=123)
        problem_ids, patches = [], []
        for code in ("CORE", "BUSINESS"):
            task = local.tasks[code]
            task.update(state="needs_human", tokens_used=456, attempt_history=[{"attempt_id": f"{code}-history"}])
            if code == "CORE":
                task["needs_reconciliation"] = True
            problem = await record_failure(bench, local, task, "任务描述问题", "missing behavioral test path")
            problem_ids.append(problem["problem_id"])
            path = f"tests/{code.lower()}.test.js"
            patches.append({"task_code": code, "expected_card_hash": hash_artifact(task["card"]), "description": "明确真实模块输入输出契约，补齐行为断言",
                "write_set": [*task["card"]["write_set"], path], "acceptance": [{"cmd": ["node", "--test", path], "pass_criteria": "real assertions pass", "from_criterion": "F1"}]})
        await propose_revision(bench, local, TaskRevisionProposal(expected_revision=local.revision,
            expected_plan_hash=hash_artifact(local.artifacts["plan"]), problem_ids=problem_ids, patches=patches, reason="review both bounded task changes"), actor="planner")
        app.state.local_revision_run_id = local.id
        app.state.local_revision_problem_ids = problem_ids
        print(f"REWORK_RUN_ID={run.id}", flush=True)
        try:
            yield
        finally:
            await bench.close()

    app = create_app()
    app.router.lifespan_context = lifespan
    @app.get("/api/e2e/rework", include_in_schema=False)
    async def e2e_state():
        bench = app.state.workbench
        run = next(iter(bench.runs.values()))
        return {"run_id": run.id, "project_id": run.project_id, "recovery_run_id": app.state.recovery_run_id,
                "local_revision_run_id": app.state.local_revision_run_id, "local_revision_problem_ids": app.state.local_revision_problem_ids}

    dist = Path(__file__).resolve().parents[3] / "frontend/dist"
    if (dist / "index.html").is_file():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="rework-assets")

        @app.get("/{path:path}", include_in_schema=False)
        async def frontend(path: str):
            if path.startswith("api/"):
                raise HTTPException(404)
            return FileResponse(dist / "index.html")

    uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()

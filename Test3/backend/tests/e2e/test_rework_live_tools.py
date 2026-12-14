"""Live end-to-end rework loop with real model, Git and pytest.

Opt-in only:

```bash
set -a; . ../.env; set +a
cd Test3/backend
uv run pytest -q -m live tests/e2e/test_rework_live_tools.py -s
```

It creates a temporary project with a deliberately wrong `src/calc.py`, then
drives: report -> real `rework_diagnosis` -> decision -> real coder tool agent
-> real pytest -> code review/merge -> verification -> resolved.  Nothing in the
user's project directory is touched.  A failure is a real model/tool failure,
not a fixture pass.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.agents.runtime import RoleRegistry
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway, build_provider
from app.schemas.common import AcceptanceCheck, Budget
from app.schemas.docs import TaskCard, TaskGraph
from app.schemas.rework import DecisionSubmit, ExecuteSubmit, ProblemCreate, VerificationSubmit
from app.services.runtime import Workbench
from app.settings import get_settings, load_models, load_roles
from app.workflow.rework.service import ReworkService
from app.workspace.projects import checked_git

pytestmark = pytest.mark.live
EVIDENCE = "file://logs/real-rework.log"


def _require_key() -> None:
    if not get_settings().dashscope_api_key:
        pytest.skip("DASHSCOPE_API_KEY is not configured")


@pytest.mark.asyncio
async def test_real_model_real_git_and_real_pytest_closed_loop(tmp_path: Path) -> None:
    _require_key()
    models = load_models()
    bench = Workbench(
        Gateway(models, build_provider("dashscope", models)),
        RoleRegistry(load_roles()),
        tmp_path / "data",
        execution_policy=ExecutionPolicy(local_execution_authorized=True),
    )
    await bench._ensure_db()
    try:
        project = bench.create_project("real-rework-loop")
        repo = bench._project_repo(project["id"])
        (repo / "src" / "calc.py").write_text("def add(a, b):\n    return 4\n", encoding="utf-8")
        (repo / "tests" / "test_calc.py").write_text(
            "from src.calc import add\n\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n",
            encoding="utf-8",
        )
        checked_git(repo, "add", "-A")
        checked_git(repo, "commit", "-m", "seed failing calc")
        run = bench.create_run(project["id"], "real rework loop")
        card = TaskCard.model_validate(
            {
                "code": "T-01",
                "title": "修复 add 函数",
                "kind": "impl",
                "module": "M1",
                "sources": ["F1"],
                "description": "src/calc.py 的 add 返回固定 4，应返回 a+b；只改 src/calc.py。",
                "write_set": ["src/calc.py"],
                "outputs": ["src/calc.py"],
                "acceptance": [
                    AcceptanceCheck(
                        cmd=["python", "-m", "pytest", "-q"],
                        pass_criteria="all tests pass",
                        from_criterion="F1",
                    )
                ],
                "depends_on": [],
                "points": 2,
                "priority": "P0",
                "role": "coder",
                "budget": Budget(),
            }
        )
        run.artifacts["plan"] = TaskGraph(tasks=[card]).model_dump()
        bench._materialize_tasks(run)
        run.tasks["T-01"]["state"] = "done"
        run.tasks["T-01"]["evidence"] = [{"kind": "command", "summary": "seeded failing state", "path": EVIDENCE}]
        run.tasks["T-01"]["last_error"] = (
            "FAILED tests/test_calc.py::test_add - AssertionError: assert 4 == 5"
        )
        run.tasks["T-01"]["diff"] = (
            "diff --git a/src/calc.py b/src/calc.py\n"
            "-def add(a, b): return a + b\n"
            "+def add(a, b): return 4\n"
        )

        service = ReworkService(bench)
        reported = await service.report(
            run.id,
            ProblemCreate(
                kind="implementation_defect",
                detail="add(2,3) 返回 4，应为 5。",
                task_code="T-01",
                source_refs=[
                    {"kind": "task", "id": "T-01"},
                    {"kind": "check", "id": "T-01:acceptance"},
                ],
                evidence_refs=[EVIDENCE],
                signature="real-loop-sig",
            ),
            actor="live-reviewer",
        )
        problem_id = reported["problem"]["problem_id"]
        diagnosed = await service.diagnose_with_model(problem_id, actor="live-reviewer")
        assert diagnosed["model"]["used"] is True
        assert diagnosed["plan"]["route"] == "task_repair"
        revision = diagnosed["problem"]["revision"]
        decided = await service.decide(
            problem_id,
            DecisionSubmit(
                decision="approve",
                reason="真实模型诊断，真实 coder 修复",
                expected_revision=revision,
                target_refs=[{"kind": "task", "id": "T-01"}],
            ),
            actor="owner",
        )
        revision = decided["problem"]["revision"]
        executed = await service.execute(
            problem_id,
            ExecuteSubmit(expected_revision=revision, idempotency_key="real-loop-exec"),
            actor="owner",
        )
        assert executed["execution"]["status"] == "succeeded"
        task = run.tasks["T-01"]
        attempt = task["attempt"]
        assert attempt["purpose"] == "repair"
        assert "return a + b" in (bench.run_directory(run) / "repo" / "src" / "calc.py").read_text(encoding="utf-8")
        assert any("2 passed" in str(item.get("summary") or "") for item in task.get("evidence") or [])

        verified = await service.verify(
            problem_id,
            VerificationSubmit(
                check_id="T-01:acceptance",
                task_code="T-01",
                attempt_id=attempt["attempt_id"],
                input_fingerprint="real-loop-input",
                integration_sha=attempt.get("integration_head") or attempt.get("commit") or "",
                evidence_refs=[EVIDENCE],
                result="passed",
                reviewer="independent-reviewer",
                reviewer_kind="independent_reviewer",
            ),
            actor="owner",
        )
        assert verified["problem"]["workflow_state"] == "resolved"
    finally:
        await bench.close()
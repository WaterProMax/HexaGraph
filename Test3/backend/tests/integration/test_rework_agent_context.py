from __future__ import annotations

from pathlib import Path

import pytest

from app.schemas.rework import ArtifactRef, DiagnosisRecord, ProblemRecord
from app.workflow.rework.diagnosis import (
    DiagnosisInvalid,
    build_diagnosis_context,
    facts_from_run,
    parse_diagnosis,
    role_for_kind,
)
from tests.p1_support import install_plan, make_bench


@pytest.fixture
async def bench(tmp_path: Path):
    bench = make_bench(tmp_path / "context")
    try:
        yield bench
    finally:
        await bench.close()


async def _run(bench):
    project = bench.create_project("context")
    run = bench.create_run(project["id"], "idea")
    install_plan(bench, run, ["T-01"])
    return run


@pytest.mark.asyncio
async def test_context_contains_only_current_run_targets(bench) -> None:
    run = await _run(bench)
    facts = facts_from_run(run)
    problem = ProblemRecord(
        problem_id="P-1",
        run_id=run.id,
        source_refs=[ArtifactRef(kind="task", id="T-01")],
        detail="x",
    )
    context = build_diagnosis_context(problem, facts, task_cards={"T-01": {"code": "T-01"}})
    assert "T-01" in context["known_targets"]["tasks"]
    assert context["task_cards"] == {"T-01": {"code": "T-01"}}
    assert "environment" not in context
    assert "secrets" not in context


@pytest.mark.asyncio
async def test_role_boundary_is_explicit(bench) -> None:
    assert role_for_kind("implementation_defect") == "coder"
    assert role_for_kind("design_gap") == "architect"
    assert role_for_kind("spec_ambiguity") == "product_owner"


@pytest.mark.asyncio
async def test_diagnosis_from_another_run_is_rejected(bench) -> None:
    run = await _run(bench)
    problem = ProblemRecord(problem_id="P-1", run_id="other-run", detail="x")
    facts = facts_from_run(run)
    with pytest.raises(DiagnosisInvalid, match="does not belong"):
        parse_diagnosis(
            {
                "candidate_kind": "implementation_defect",
                "target_candidates": [{"kind": "task", "id": "T-01"}],
                "facts": ["x"],
            },
            problem=problem,
            facts=facts,
        )
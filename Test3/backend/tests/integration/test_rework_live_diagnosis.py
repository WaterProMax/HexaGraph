"""Live model test for the rework diagnosis role.

Run explicitly with a real key:

```bash
cd Test3/backend
set -a; . ../.env; set +a
uv run pytest -q -m live tests/integration/test_rework_live_diagnosis.py
```

This test is excluded from the default regression (``-m 'not live'``).  It
proves the prompt/schema/validation path, not that the model is always right.
"""

from __future__ import annotations

import json

import pytest

from app.agents.runtime import RoleRegistry, call_agent
from app.llm.gateway import Gateway, build_provider
from app.schemas.rework import ArtifactRef, ProblemRecord
from app.settings import get_settings, load_models, load_roles
from app.workflow.rework.diagnosis import RunFacts, parse_diagnosis

pytestmark = pytest.mark.live


def _require_key() -> None:
    if not get_settings().dashscope_api_key:
        pytest.skip("DASHSCOPE_API_KEY is not configured")


@pytest.mark.asyncio
async def test_real_model_produces_validated_diagnosis() -> None:
    _require_key()
    models = load_models()
    registry = RoleRegistry(load_roles())
    gateway = Gateway(models, build_provider("dashscope", models), data_dir=None)
    problem = ProblemRecord(
        problem_id="P-live-1",
        run_id="R-live-1",
        kind="implementation_defect",
        workflow_state="diagnosing",
        detail="集成检查发现 /api/login 响应缺少 SPEC 要求的 id 字段，name 字段存在。",
        source_refs=[ArtifactRef(kind="task", id="T-01")],
        source_attempt="A-1",
        baseline_hashes={"SPEC": "s1", "PLAN": "p1"},
        evidence_refs=["file://logs/login-check.log"],
    )
    inputs = {
        "rework_problem": problem.model_dump(mode="json"),
        "rework_evidence": {
            "check": "tests/test_login.py::test_login_response",
            "expected": {"id": "integer", "name": "string"},
            "actual": {"name": "alice"},
            "stderr": "AssertionError: 'id' missing in response",
        },
        "task_card": {
            "code": "T-01",
            "title": "登录接口",
            "module": "M1",
            "write_set": ["app/api/login.py"],
            "outputs": ["app/api/login.py"],
            "acceptance": [
                {
                    "cmd": ["python", "-m", "pytest", "tests/test_login.py", "-q"],
                    "pass_criteria": "ok",
                    "from_criterion": "F1",
                }
            ],
        },
        "diff": (
            "diff --git a/app/api/login.py b/app/api/login.py\n"
            "-return {'id': user.id, 'name': user.name}\n"
            "+return {'name': user.name}"
        ),
        "command_output": "FAILED tests/test_login.py::test_login_response - AssertionError: 'id' missing",
        "baseline": {"SPEC": "s1", "PLAN": "p1", "DESIGN": "d1"},
    }
    result = await call_agent("rework_diagnosis", inputs, registry=registry, gateway=gateway)
    payload = result.model_dump(mode="json")
    assert payload["facts"] and all(isinstance(item, str) for item in payload["facts"])
    facts = RunFacts(
        run_id="R-live-1",
        task_codes={"T-01"},
        spec_items={"F1"},
        design_items={"iface:login"},
        plan_tasks={"T-01"},
        checks={"T-01:0", "T-01:acceptance"},
        files={"app/api/login.py"},
        baseline_hashes={"SPEC": "s1", "PLAN": "p1", "DESIGN": "d1"},
    )
    diagnosis = parse_diagnosis(payload, problem=problem, facts=facts)
    assert diagnosis.candidate_kind == "implementation_defect"
    assert {ref.kind for ref in diagnosis.target_candidates} == {"task"}
    assert diagnosis.target_candidates[0].id == "T-01"
    print("LIVE_DIAGNOSIS", json.dumps(payload, ensure_ascii=False))
    assert gateway.stats["calls"] >= 1
    assert gateway.stats["tokens_in"] > 0
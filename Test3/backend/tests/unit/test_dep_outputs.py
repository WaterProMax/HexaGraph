from __future__ import annotations

from pathlib import Path

from app.agents.runtime import RoleRegistry
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.schemas.docs import TaskCard
from app.services.runtime import RunState, Workbench
from app.settings import load_models, load_roles


def _card(depends_on: list[str]) -> TaskCard:
    return TaskCard.model_validate(
        {
            "code": "T-03",
            "title": "下游",
            "kind": "impl",
            "module": "M1",
            "sources": ["F1"],
            "description": "d",
            "write_set": ["a.py"],
            "outputs": ["a.py"],
            "acceptance": [{"cmd": ["pytest", "-q"], "pass_criteria": "ok", "from_criterion": "F1"}],
            "depends_on": depends_on,
            "points": 1,
            "priority": "P0",
            "role": "coder",
            "budget": {},
        }
    )


def test_dep_outputs_notes_only_skipped_upstream(tmp_path: Path) -> None:
    bench = Workbench(Gateway(load_models(), ScriptedProvider()), RoleRegistry(load_roles()), tmp_path)
    run = RunState(id="r", project_id="p", idea="i")
    run.skip_continue.add("T-01")
    run.tasks = {
        "T-01": {"state": "skipped", "evidence": []},
        "T-02": {"state": "done", "evidence": [{"kind": "file"}]},
    }
    outs = {item["code"]: item for item in bench._dep_outputs(run, _card(["T-01", "T-02", "T-missing"]))}
    assert "上游任务未完成" in outs["T-01"]["note"]
    assert outs["T-01"]["state"] == "skipped"
    assert "note" not in outs["T-02"]
    assert outs["T-02"]["evidence"] == [{"kind": "file"}]
    assert "T-missing" not in outs

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.execution.baseline import hash_artifact
from app.workflow.automation import AutomationError
from app.workflow.rework.acceptance_recovery import historical_check, legacy_checkpoint
from app.workspace.gitops import _git_sync
from tests.p1_support import make_card
from tests.unit.test_reconciliation_persistence import _seed_merged_accept


def test_only_exact_controller_diagnostic_matches_final_proof_failure(tmp_path):
    source = tmp_path / "diagnostics" / "automation-r.log"
    source.parent.mkdir()
    problem = SimpleNamespace(kind="unknown", baseline_hashes={"PLAN": "p"},
                              signature="automatic-session:accepting:ValueError:p",
                              source_refs=[SimpleNamespace(kind="check", id="automation:accepting")],
                              evidence_refs=[str(source)])
    run = SimpleNamespace(id="r", tasks={"T": {"state": "done"}}, approved_baseline_hashes={"PLAN": "p"},
                          artifacts={"automation": {"phase": "accepting", "error_type": "ValueError", "plan_hash": "p"}})
    bench = SimpleNamespace(data_dir=tmp_path)
    trace = "time=1 run=r phase=accepting task=\nin verify_recovered_run\nValueError: T 尚无当前基线下的真实验收及独立评审证明\n"
    source.write_text(trace, encoding="utf8")
    assert legacy_checkpoint(bench, run, problem) == "T"
    source.write_text(trace + "\ntime=2 run=r phase=accepting task=\nValueError: unrelated\n", encoding="utf8")
    assert legacy_checkpoint(bench, run, problem) is None
    source.write_text(trace, encoding="utf8")
    run.tasks["T"]["state"] = "failed"
    assert legacy_checkpoint(bench, run, problem) is None


async def test_final_proof_reuses_only_unchanged_and_retests_reviewed_changes(tmp_path, monkeypatch):
    bench, run, task = _seed_merged_accept(tmp_path)
    try:
        monkeypatch.setattr(bench.automation, "check", lambda _: None)
        task["state"] = "done"
        old = copy.deepcopy(run.artifacts["plan"])
        old["tasks"].append(make_card("OTHER").model_dump())
        run.artifacts["plan_1.0"] = old
        source = {**run.approved_baseline_hashes, "PLAN": hash_artifact(old)}
        task["attempt"]["baseline_hashes"] = dict(source)
        original = copy.deepcopy(task["attempt"])
        plan = copy.deepcopy(old)
        plan["tasks"][-1]["description"] += " revised"
        digest = hash_artifact(plan)
        run.approved_baseline_hashes = {**source, "PLAN": digest}
        run.artifacts.update(plan=plan, workflow_candidates={"c": {
            "status": "adopted", "mode": "task_revision", "affected": ["OTHER"],
            "parent_approved_baseline_hashes": source, "hashes": {"PLAN": digest}, "documents": {"plan": plan},
        }})
        calls = []

        async def check(repo, tasks, *, evidence_dir):
            calls.append(tasks[0]["code"])
            return len(calls) > 1, str(evidence_dir / "test.log"), "test failed"

        monkeypatch.setattr(bench, "_verify_spec_item", check)
        proof = await historical_check(bench, run, task, ["previous"])
        assert not calls and json.loads(proof.detail)["verification"] == "unchanged"
        repo = Path(original["repo"])
        (repo / "src/T-01.py").write_text("print(2)\n", encoding="utf8")
        assert _git_sync(repo, "commit", "-am", "later edit")[0] == 0
        with pytest.raises(AutomationError, match="评审与合并"):
            await historical_check(bench, run, task, ["previous"])
        sha = _git_sync(repo, "rev-parse", "HEAD")[1].strip()
        run.tasks["OTHER"] = {"state": "done", "attempt": {"write_set": ["src/T-01.py"], "commit": sha,
                              "status": "finished_ok"}, "evidence": [{"kind": "review", "summary": "pass"},
                              {"kind": "merge", "summary": sha}]}
        with pytest.raises(AutomationError, match="复验未通过"):
            await historical_check(bench, run, task, ["previous"])
        proof = await historical_check(bench, run, task, ["previous"])
        assert proof.integration_sha == sha and json.loads(proof.detail)["verification"] == "retested"
        assert task["attempt"] == original
        run.artifacts["workflow_candidates"]["c"]["status"] = "pending"
        with pytest.raises(AutomationError, match="无法核实"):
            await historical_check(bench, run, task, ["previous"])
    finally:
        await bench.close()

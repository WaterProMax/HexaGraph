import copy
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.execution.baseline import hash_artifact
from app.workflow.plan_lineage import (
    approved_plan_path,
    approved_task_baseline_transition,
    verify_preserved_completion,
)
from tests.p1_support import make_card
from tests.unit.test_reconciliation_persistence import _seed_merged_accept


def lineage():
    original = {"tasks": [make_card("TARGET").model_dump(), make_card("FIRST").model_dump(), make_card("SECOND").model_dump()]}
    plans, edges = [original], {}
    source = {"SPEC":"spec", "DESIGN":"design", "PLAN":hash_artifact(original)}
    previous = source
    for code in ("FIRST", "SECOND"):
        plan = copy.deepcopy(plans[-1])
        next(card for card in plan["tasks"] if card["code"] == code)["description"] += " approved revision"
        digest = hash_artifact(plan)
        edges[code] = {"status":"adopted", "mode":"task_revision", "changed_keys":["PLAN"], "affected":[code],
            "parent_approved_baseline_hashes":dict(previous), "hashes":{"PLAN":digest}, "documents":{"plan":plan}}
        previous = {**previous, "PLAN":digest}
        plans.append(plan)
    run = SimpleNamespace(approved_baseline_hashes=previous, artifacts={"plan_1.0":original,"plan":plans[-1],"workflow_candidates":edges},
        tasks={"TARGET":{"card":copy.deepcopy(original["tasks"][0])}})
    return run, source, plans


@pytest.mark.parametrize("code", ["TARGET", "FIRST", "SECOND"])
def test_adopted_chain_handles_changed_and_unchanged_tasks(code):
    run, source, _plans = lineage()
    path = approved_plan_path(run, source, code=code)
    assert [item["candidate_id"] for item in path] == ["FIRST", "SECOND"]
    if code == "TARGET":
        assert approved_plan_path(run, source, code=code, unchanged=True)
    else:
        assert approved_plan_path(run, source, code=code, unchanged=True) is None


@pytest.mark.parametrize("failure", ["pending","rejected","broken_parent","changed_spec","tampered_document","wrong_scope","task_changed","missing_source","runtime_card"])
def test_no_proof_for_unapproved_broken_or_unrelated_history(failure):
    run, source, plans = lineage()
    first = run.artifacts["workflow_candidates"]["FIRST"]
    if failure in {"pending","rejected"}:
        first["status"] = failure
    elif failure == "broken_parent":
        first["parent_approved_baseline_hashes"]["PLAN"] = "different source"
    elif failure == "changed_spec":
        run.approved_baseline_hashes["SPEC"] = "new spec"
    elif failure == "tampered_document":
        first["documents"]["plan"]["tasks"][0]["description"] = "tampered"
    elif failure == "wrong_scope":
        first["changed_keys"] = ["PLAN","DESIGN"]
    elif failure == "task_changed":
        first["affected"] = []
        assert approved_plan_path(run, source, code="FIRST") is None
        return
    elif failure == "missing_source":
        run.artifacts.pop("plan_1.0")
    else:
        run.tasks["TARGET"]["card"]["description"] = "unapproved task card"
    assert approved_plan_path(run, source, code="TARGET") is None


def test_baseline_transition_requires_adopted_plan_chain_and_matching_source_card():
    run, source, _plans = lineage()
    old_card = run.artifacts["plan_1.0"]["tasks"][0]
    transition = approved_task_baseline_transition(
        run, source, code="TARGET", write_set=list(old_card["write_set"]),
    )
    assert [item["candidate_id"] for item in transition["path"]] == ["FIRST", "SECOND"]
    assert transition["old_card"] == old_card
    assert transition["new_card"] == run.tasks["TARGET"]["card"]
    assert approved_task_baseline_transition(
        run, source, code="TARGET", write_set=["tests", "tests/extra.py"],
    ) is None
    assert approved_task_baseline_transition(
        run, dict(run.approved_baseline_hashes), code="TARGET",
        write_set=list(old_card["write_set"]),
    ) is None


@pytest.mark.parametrize("failure", ["pending", "broken_parent", "changed_design", "task_changed"])
def test_baseline_transition_rejects_unapproved_or_other_baseline_history(failure):
    run, source, _plans = lineage()
    old_card = run.artifacts["plan_1.0"]["tasks"][0]
    if failure == "pending":
        run.artifacts["workflow_candidates"]["FIRST"]["status"] = "pending"
    elif failure == "broken_parent":
        run.artifacts["workflow_candidates"]["FIRST"]["parent_approved_baseline_hashes"]["PLAN"] = "f" * 64
    elif failure == "changed_design":
        run.approved_baseline_hashes["DESIGN"] = "changed design"
    else:
        run.tasks["TARGET"]["card"]["description"] = "unapproved card"
    assert approved_task_baseline_transition(
        run, source, code="TARGET", write_set=list(old_card["write_set"]),
    ) is None


@pytest.mark.parametrize("phase", ["executing_tasks", "preparing_environment", "assigning_bots", "freezing_bot_pins"])
def test_prior_owner_timeout_confirmation_follows_multiple_adopted_revisions(phase):
    from app.workflow.rework.failures import _confirmed_timeout
    run, source, _plans = lineage()
    run.artifacts["recovery_session"] = {"problem_ids":["timeout"],"baseline_hashes":source}
    problem = SimpleNamespace(problem_id="timeout", latest_decision_id="owner-approved", workflow_state="fixing",
        signature=f"automatic-session:{phase}:TimeoutError:{source['PLAN']}", baseline_hashes=source)
    assert _confirmed_timeout(problem,run,False)
    run.artifacts["workflow_candidates"]["FIRST"]["status"] = "pending"
    assert not _confirmed_timeout(problem,run,False)


@pytest.mark.asyncio
async def test_unchanged_accepted_result_survives_reconciliation_across_two_plan_revisions(tmp_path, monkeypatch):
    bench, run, task = _seed_merged_accept(tmp_path)
    try:
        task["state"] = "done"
        source_plan = copy.deepcopy(run.artifacts["plan"])
        source_plan["tasks"] += [make_card("FIRST").model_dump(), make_card("SECOND").model_dump()]
        run.artifacts["plan_1.0"] = source_plan
        bench._record_approved_baseline(run,"PLAN",source_plan)
        good = task["attempt"]
        good["baseline_hashes"] = dict(run.approved_baseline_hashes)
        old = {**copy.deepcopy(good),"attempt_id":"old-interrupted","status":"started","commit":""}
        task["attempt_history"] = [old,copy.deepcopy(good)]
        task["tokens_used"] = 123
        previous = dict(run.approved_baseline_hashes)
        edges = {}
        plan = source_plan
        for code in ("FIRST","SECOND"):
            plan = copy.deepcopy(plan)
            next(card for card in plan["tasks"] if card["code"] == code)["description"] += " approved"
            digest = hash_artifact(plan)
            edges[code] = {"status":"adopted","mode":"task_revision","changed_keys":["PLAN"],"affected":[code],
                "parent_approved_baseline_hashes":dict(previous),"hashes":{"PLAN":digest},"documents":{"plan":plan}}
            previous = {**previous,"PLAN":digest}
        run.artifacts.update(plan=plan,workflow_candidates=edges)
        run.approved_baseline_hashes = previous
        assert verify_preserved_completion(run,task,expected_repo=Path(good["repo"])).ok
        async def forbidden(*args, **kwargs):
            pytest.fail("reconciliation cannot execute tasks")
        monkeypatch.setattr(bench,"execute_task",forbidden)
        await bench.resolve_reconciliation(run,task["code"],"mark_obsolete_safe_retry",task["revision"],actor="owner",
            attempt_id=old["attempt_id"],reason="owner confirmed interrupted record",verified_safe_scope="original task files",risk_accepted=True)
        assert task["state"] == "done" and task["attempt"]["attempt_id"] == good["attempt_id"]
        assert task["tokens_used"] == 123 and not task["needs_reconciliation"]
        assert task["attempt_history"][0]["status"] == "started"
        assert task["reconciliation_resolutions"][-1]["approved_plan_chain"] == ["FIRST","SECOND"]
        # Later changes to accepted files must invalidate preservation.
        from app.workspace.gitops import _git_sync
        repo = Path(good["repo"])
        (repo/"src/T-01.py").write_text("changed after acceptance\n",encoding="utf-8")
        _git_sync(repo,"add","src/T-01.py")
        _git_sync(repo,"commit","-m","later changed output")
        assert not verify_preserved_completion(run,task,expected_repo=repo).ok
    finally:
        await bench.close()

from hashlib import sha256
from types import SimpleNamespace

import pytest

from app.schemas.docs import TaskCard
from app.services.runtime import candidate_digest
from app.workflow.rework.retry import regression_request, repeated_failure, retry_context
from app.workflow.rework.task_revision import TaskRevisionPatch, _draft
from app.workflow.rework.test_drafts import PreparedTest, install_reviewed_test, prepare_drafts


def test_same_failure_breaks_loop_and_following_attempt_inherits_evidence():
    attempt = dict(attempt_id="1", status="finished_failed", integration_ref_sha="sha",
                   baseline_hashes={"PLAN": "v1"}, execution_steps=[
                       dict(name="run_command", input_summary="node --check x.js", output_summary="exit=0;"),
                       dict(name="run_command", input_summary="node --test tests/x.js", output_summary="exit=1; not ok - wrong type"),
                   ])
    task = {"attempt": attempt}
    assert not repeated_failure(task, "wrong type")
    task.update(attempt_history=[attempt], attempt={**attempt, "attempt_id": "2"})
    assert repeated_failure(task, "wrong type")
    assert "wrong type" in retry_context(task) and "node --check" in retry_context(task)
    task["attempt"].update(attempt_id="3", integration_ref_sha="new")
    assert not repeated_failure(task, "wrong type")


def card(code, path):
    return TaskCard(code=code, title=code, module="M", role="coder", kind="impl", sources=["C1"],
                    write_set=[path], outputs=[], description="verify behavior", points=1, priority="P1",
                    acceptance=[dict(cmd=["node", "--test", path], pass_criteria="ok", from_criterion="C1")])


def test_multiple_regressions_find_writers_from_acceptance_without_explicit_outputs(tmp_path):
    cards = [card(k, f"tests/{k}.js") for k in ("source", "page", "export")]
    tasks = {c.code: dict(state="done", card=c.model_dump()) for c in cards}
    tasks["source"]["state"] = "verifying"
    run = SimpleNamespace(tasks=tasks, artifacts={"plan": {"tasks": [c.model_dump() for c in cards]}}, limits={})
    bench = SimpleNamespace(_whitelist=lambda: ["node"], _forbidden=lambda: [], _check_plan_doc=lambda *_: [],
                            plan_preflight_root=lambda _: tmp_path)
    failures = [{"cmd": c.acceptance[0].cmd, "output": "wrong type"} for c in cards[1:]]
    request = regression_request(bench, run, tasks["source"], failures)
    assert request["regression_tests"] == ["tests/page.js", "tests/export.js"]
    assert not cards[0].depends_on
    tasks["source"]["state"] = "needs_human"
    _, changes = _draft(bench, run, [TaskRevisionPatch.model_validate(request["patch"])], {"source": "fix"})
    assert set(changes[0]["added"]) == {"page", "export"}
    tasks["page"]["state"] = "running"
    assert regression_request(bench, run, tasks["source"], failures) is None


def test_test_draft_requires_bound_approval_and_recovery_and_preserves_local_edits(tmp_path):
    target = card("T", "tests/test.js")
    path = tmp_path / "wt/T/tests/test.js"
    path.parent.mkdir(parents=True)
    path.write_text("old", encoding="utf8")
    draft = PreparedTest(path="tests/test.js", before_sha256=sha256(b"old").hexdigest(), content="new")
    changes = [{"task_code": "T", "field_changes": []}]
    drafts = prepare_drafts(tmp_path / "wt", {"T": target}, [SimpleNamespace(task_code="T", prepared_test=draft)], changes)
    assert "+new" in changes[0]["field_changes"][0]["after"]
    bench = SimpleNamespace(run_directory=lambda _: tmp_path, emit=lambda *_: None, _persist_snapshot=lambda _: None)
    candidate = dict(candidate_id="A", run_id="r", project_id="p", hashes={"PLAN": "v2"},
                     mode="task_revision", prepared_tests=drafts, status="pending")
    gate = dict(status="approved", payload=dict(candidate_id="A", candidate_hash=candidate_digest(candidate)))
    run = SimpleNamespace(id="r", project_id="p", artifacts={"workflow_candidates": {"A": candidate}},
                          approved_baseline_hashes=candidate["hashes"], gates=[gate])
    task = {}
    assert install_reviewed_test(bench, run, task, target) is None
    candidate["status"] = "adopted"
    assert install_reviewed_test(bench, run, task, target) is None
    run.artifacts["recovery_session"] = dict(status="executing", authorization_id="id", baseline_hashes=candidate["hashes"])
    drafts["T"]["content"] = "tampered"
    with pytest.raises(ValueError, match="不一致"):
        install_reviewed_test(bench, run, task, target)
    drafts["T"]["content"] = "new"
    path.write_text("local", encoding="utf8")
    with pytest.raises(ValueError, match="未覆盖"):
        install_reviewed_test(bench, run, task, target)
    assert path.read_text() == "local"
    path.write_text("old", encoding="utf8")
    assert install_reviewed_test(bench, run, task, target) == "tests/test.js"
    assert install_reviewed_test(bench, run, task, target) is None
    assert path.read_text() == "new"

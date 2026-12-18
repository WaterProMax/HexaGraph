"""Task soft-budget decisions stay deterministic and do not raise the run ceiling."""
from app.execution.baseline import hash_artifact
from app.workflow.budget.accounting import outstanding_tokens, release_open, settle, try_reserve
from app.workflow.budget.decisions import apply_auto_extension
from app.workflow.budget.policy import (
    AUTO_EXTEND,
    CONTINUE,
    REASSESS,
    STOP_ORIGINAL_STRATEGY,
    WAIT_FOR_BUDGET,
    WARN,
    BudgetContext,
    evaluate_task_budget,
)
from app.workflow.budget.progress import ProgressEvidence, classify_progress
from app.workflow.budget.recovery import carry_budget_records, merge_rebuilt_task, note_removed_spend


def ctx(**overrides) -> BudgetContext:
    values = dict(
        run_id="run", task_code="T1", task_revision=2, plan_hash="plan",
        task_base_limit=1_500_000, task_effective_limit=1_500_000, task_tokens_used=0,
        run_budget_limit=20_000_000, run_tokens_used=100, reserved_tokens=0,
        auto_extension_count=0, repair_rounds=1, failure_signatures=(),
        progress=ProgressEvidence(), current_task_state="running", other_open_tasks=1,
    )
    values.update(overrides)
    return BudgetContext(**values)


def test_deleting_a_failing_test_is_not_progress_and_prose_is_not_a_report():
    from app.workflow.budget.progress import record_attempt_evidence

    task: dict = {}
    record_attempt_evidence(task, "# tests 2\n# pass 1\n# fail 1\n")
    record_attempt_evidence(task, "# tests 1\n# pass 1\n# fail 0\n")
    assert task["budget_progress"]["deleted_failing_tests"] is True
    assert classify_progress(ProgressEvidence.from_mapping(task["budget_progress"])) == "stalled"
    claim: dict = {}
    record_attempt_evidence(claim, "the repair finished and 10 passed according to the model\n")
    assert claim["budget_progress"]["tests_passed_delta"] == 0
    assert classify_progress(ProgressEvidence.from_mapping(claim["budget_progress"])) == "uncertain"


def test_evaluation_ratio_and_inflated_cap_cannot_skip_the_ceiling():
    delayed = evaluate_task_budget(ctx(
        task_tokens_used=1_500_000,
        progress=ProgressEvidence(tests_passed_delta=1),
    ), {"mode": "adaptive", "evaluation_ratio": 1.2})
    assert delayed.decision == WARN
    assert delayed.additional_tokens == 0
    inflated = evaluate_task_budget(ctx(
        task_base_limit=3_000_000,
        task_effective_limit=9_000_000,
        task_tokens_used=6_000_000,
        progress=ProgressEvidence(tests_passed_delta=1),
    ))
    assert inflated.decision == STOP_ORIGINAL_STRATEGY


def test_skipping_a_failing_test_is_not_progress_and_restoring_it_clears_the_flag():
    from app.workflow.budget.progress import record_attempt_evidence

    task: dict = {}
    record_attempt_evidence(task, "# tests 2\n# pass 1\n# fail 1\n")
    record_attempt_evidence(task, "# tests 2\n# pass 1\n# fail 0\n# skipped 1\n")
    assert task["budget_progress"]["tests_skipped_delta"] == 1
    assert task["budget_progress"]["deleted_failing_tests"] is False
    assert classify_progress(ProgressEvidence.from_mapping(task["budget_progress"])) == "stalled"

    shrunk: dict = {}
    record_attempt_evidence(shrunk, "# tests 2\n# pass 1\n# fail 1\n")
    record_attempt_evidence(shrunk, "# tests 1\n# pass 1\n# fail 0\n")
    assert shrunk["budget_progress"]["deleted_failing_tests"] is True
    record_attempt_evidence(shrunk, "# tests 2\n# pass 1\n# fail 1\n")
    assert shrunk["budget_progress"]["deleted_failing_tests"] is False


def test_command_output_records_real_test_movement_and_ignores_a_claim():
    from app.workflow.budget.progress import record_attempt_evidence

    task: dict = {}
    record_attempt_evidence(task, "# tests 2\n# pass 1\n# fail 1\n")
    assert classify_progress(ProgressEvidence.from_mapping(task["budget_progress"])) == "progressing"
    record_attempt_evidence(task, "2 passed, 1 failed\n")
    assert task["budget_progress"]["tests_passed_delta"] == 1
    assert task["budget_progress"]["failing_tests_delta"] == 0
    record_attempt_evidence(task, "the agent says it is done\n")
    assert task["budget_progress"]["tests_passed_delta"] == 0
    assert classify_progress(ProgressEvidence.from_mapping(task["budget_progress"])) == "uncertain"


def test_repeated_pass_and_worsening_review_do_not_create_new_progress():
    from app.workflow.budget.progress import evidence_fingerprint, record_attempt_evidence

    output = "ℹ tests 1\nℹ pass 1\nℹ fail 0\n"
    task = {"attempt": {"attempt_id": "a"}}
    record_attempt_evidence(task, output, accepted=True)
    first = evidence_fingerprint(task)
    record_attempt_evidence(task, output.strip(), blocking_issues=2)
    assert evidence_fingerprint(task) == first
    assert task["budget_progress"]["tests_passed_delta"] == 1
    for attempt_id in ("b", "c", "d"):
        task["attempt"] = {"attempt_id": attempt_id}
        record_attempt_evidence(task, output, accepted=True)
        progress = ProgressEvidence.from_mapping(task["budget_progress"])
        assert classify_progress(progress) == "uncertain"
        assert progress.new_verified_outputs == progress.acceptance_met_delta == 0
    record_attempt_evidence(task, output, blocking_issues=1)
    assert task["budget_progress"]["review_blockers_delta"] == -1


def test_missing_progress_evidence_is_not_a_block():
    assert classify_progress(ProgressEvidence.from_mapping(None)) == "uncertain"
    assert classify_progress(ProgressEvidence.from_mapping({"environment_blocked": "yes"})) == "uncertain"


def test_under_checkpoint_continues_and_warning_does_not_extend():
    assert evaluate_task_budget(ctx(task_tokens_used=100_000)).decision == CONTINUE
    warned = evaluate_task_budget(ctx(task_tokens_used=1_200_000))
    assert warned.decision == WARN
    assert warned.additional_tokens == 0
    assert warned.blocks_execution is False


def test_finished_task_is_not_extended():
    decision = evaluate_task_budget(ctx(current_task_state="done", task_tokens_used=1_500_000))
    assert decision.decision == CONTINUE
    assert decision.reason_code == "task_finished"


def test_progress_extends_task_cap_without_touching_run_budget():
    decision = evaluate_task_budget(ctx(
        task_tokens_used=1_500_000,
        progress=ProgressEvidence(tests_passed_delta=1),
    ))
    assert decision.decision == AUTO_EXTEND
    assert decision.additional_tokens == 375_000
    assert decision.effective_limit == 1_875_000
    assert decision.requires_human is False
    artifacts = {"task_budget_extensions": [], "budget_decisions": []}
    first = apply_auto_extension(
        artifacts, task_code="T1", plan_hash="plan", revision=2, used=1_500_000, decision=decision, now=1,
    )
    second = apply_auto_extension(
        artifacts, task_code="T1", plan_hash="plan", revision=2, used=1_500_000, decision=decision, now=2,
    )
    assert first and second is None
    assert len(artifacts["task_budget_extensions"]) == 1
    assert artifacts["task_budget_extensions"][0]["actor"] == "orchestrator"


def test_no_progress_same_signature_or_cosmetic_edits_do_not_extend():
    stalled = evaluate_task_budget(ctx(task_tokens_used=1_500_000, progress=ProgressEvidence(repeated_signature=True)))
    assert stalled.decision == REASSESS
    lines = evaluate_task_budget(ctx(task_tokens_used=1_500_000, progress=ProgressEvidence(lines_changed_only=True)))
    assert lines.decision == REASSESS
    deleted = evaluate_task_budget(ctx(task_tokens_used=1_500_000, progress=ProgressEvidence(deleted_failing_tests=True)))
    assert deleted.decision == REASSESS
    claim = evaluate_task_budget(ctx(task_tokens_used=1_500_000, progress=ProgressEvidence(agent_claim_only=True)))
    assert claim.decision == REASSESS
    assert classify_progress(ProgressEvidence(tests_passed_delta=1, lines_changed_only=True)) == "stalled"


def test_environment_block_and_plan_gap_do_not_buy_more_tokens():
    blocked = evaluate_task_budget(ctx(progress=ProgressEvidence(environment_blocked=True)))
    assert blocked.decision == "REWORK_REQUIRED"
    assert blocked.additional_tokens == 0
    gap = evaluate_task_budget(ctx(task_tokens_used=1_600_000, progress=ProgressEvidence(plan_gap=True)))
    assert gap.reason_code == "task_definition"


def test_mandatory_review_and_strategy_cap():
    review = evaluate_task_budget(ctx(task_tokens_used=2_250_000, task_effective_limit=2_250_000))
    assert review.decision == REASSESS
    assert review.reason_code == "mandatory_review"
    continued = evaluate_task_budget(ctx(
        task_tokens_used=2_250_000, task_effective_limit=2_250_000,
        progress=ProgressEvidence(new_verified_outputs=1),
    ))
    assert continued.decision == AUTO_EXTEND
    assert continued.reason_code == "mandatory_review_progressing"
    weak = evaluate_task_budget(ctx(
        task_tokens_used=2_250_000, task_effective_limit=2_250_000,
        progress=ProgressEvidence(failing_tests_delta=-1),
    ))
    assert weak.decision == REASSESS
    assert weak.reason_code == "mandatory_review"
    closed = evaluate_task_budget(ctx(task_tokens_used=0, strategy_closed=True))
    assert closed.decision == STOP_ORIGINAL_STRATEGY
    assert closed.reason_code == "strategy_closed"
    stopped = evaluate_task_budget(ctx(
        task_tokens_used=3_000_000, task_effective_limit=3_000_000,
        progress=ProgressEvidence(acceptance_met_delta=1),
    ))
    assert stopped.decision == STOP_ORIGINAL_STRATEGY
    counted = evaluate_task_budget(ctx(
        task_tokens_used=1_500_000, auto_extension_count=4,
        progress=ProgressEvidence(failing_tests_delta=-1),
    ))
    assert counted.decision == STOP_ORIGINAL_STRATEGY


def test_run_budget_exhaustion_wins_over_task_room():
    decision = evaluate_task_budget(ctx(task_tokens_used=10, run_tokens_used=20_000_000))
    assert decision.decision == WAIT_FOR_BUDGET
    assert decision.reason_code == "run_budget_exhausted"
    protected = evaluate_task_budget(ctx(
        task_tokens_used=1_500_000,
        run_budget_limit=1_600_000,
        run_tokens_used=1_550_000,
        other_open_tasks=2,
        progress=ProgressEvidence(env_fixed=True),
    ))
    assert protected.decision == WAIT_FOR_BUDGET
    assert protected.reason_code == "protected_reserve"


def test_reservations_cannot_spend_the_same_balance_twice_and_settle_once():
    artifacts = {}
    first = try_reserve(artifacts, limit=100, used=40, amount=50, task_code="A", reservation_id="a")
    second = try_reserve(artifacts, limit=100, used=40, amount=50, task_code="B", reservation_id="b")
    assert first and second
    assert outstanding_tokens(artifacts) == 60
    assert try_reserve(artifacts, limit=100, used=40, amount=50, task_code="C", reservation_id="c") is None
    assert settle(artifacts, "a", 12, "completed") == 0
    assert outstanding_tokens(artifacts) == 10
    assert settle(artifacts, "a", 12, "completed") == 0
    assert settle(artifacts, "b", 0, "timeout") == 10
    assert settle(artifacts, "b", 0, "timeout") == 0
    released = release_open({"budget_reservations": [{"id": "z", "amount": 5, "status": "open"}]}, reason="restart")
    assert released[0]["status"] == "released"


def test_one_progress_observation_buys_one_extension_not_four():
    from app.workflow.budget.service import TaskBudgetService

    class Bench:
        def clock(self):
            return 1.0

        def task_token_limit(self, run, task):
            base = 1_500_000 * int((task.get("card") or {}).get("points") or 1)
            extra = sum(
                int(item.get("additional_tokens") or 0)
                for item in run.artifacts.get("task_budget_extensions") or []
                if item.get("task_code") == task.get("code")
            )
            return min(base + extra, base * 2)

        def emit(self, *_args, **_kwargs):
            return None

        def _set_state(self, _run, task, _event, **_kwargs):
            task["state"] = "needs_human"

    def task_at(used: int) -> dict:
        return {
            "code": "T1", "state": "running", "revision": 2, "tokens_used": used,
            "card": {"points": 1}, "signatures": [], "repair_rounds": 0,
            "budget_progress": {"tests_passed_delta": 1, "pass_seen": 2, "fail_seen": 1, "tests_seen": 3},
        }

    run = type("Run", (), {
        "id": "run", "tokens_used": 100, "tasks": {},
        "limits": {"orchestrator": {"run_token_budget": 20_000_000, "tokens_per_point": 1_500_000}},
        "artifacts": {"plan": {}, "task_budget_extensions": [], "budget_decisions": []},
    })()
    service = TaskBudgetService(Bench())
    task = task_at(1_500_000)
    run.tasks["T1"] = task
    service.prepare(run, task)
    task["tokens_used"] = 1_875_000
    service.prepare(run, task)
    rows = [item for item in run.artifacts["task_budget_extensions"] if item.get("actor") == "orchestrator"]
    assert len(rows) == 1
    assert service.bench.task_token_limit(run, task) == 1_875_000

    spent = task_at(2_650_000)
    run.tasks["T1"] = spent
    run.artifacts["task_budget_extensions"] = []
    decision = service.prepare(run, spent)
    assert decision.reason_code == "same_evidence"
    assert len(run.artifacts["task_budget_extensions"]) == 1


def test_renamed_task_keeps_the_parent_extension_count():
    from app.workflow.budget.service import TaskBudgetService

    run = type("Run", (), {
        "tasks": {"T03A": {"code": "T03A", "lineage_id": "T03"}},
        "artifacts": {
            "budget_lineage": [{"task_code": "T03A", "parents": ["T03"], "lineage_id": "T03"}],
            "task_budget_extensions": [
                {"task_code": "T03", "actor": "orchestrator", "decision_id": f"d{index}"}
                for index in range(4)
            ],
        },
    })()
    assert TaskBudgetService(object()).auto_extension_count(run, "T03A") == 4


def test_same_evidence_cannot_buy_a_second_extension_when_the_amount_changes():
    from app.workflow.budget.service import TaskBudgetService

    class Bench:
        def clock(self):
            return 1.0

        def task_token_limit(self, run, task):
            base = 3_000_000
            extra = sum(
                int(item.get("additional_tokens") or 0)
                for item in run.artifacts.get("task_budget_extensions") or []
                if item.get("task_code") == task.get("code")
            )
            return min(base + extra, base * 2)

        def emit(self, *_args, **_kwargs):
            return None

        def _set_state(self, _run, task, _event, **_kwargs):
            task["state"] = "needs_human"

    task = {
        "code": "T1", "state": "running", "revision": 1, "tokens_used": 3_000_000,
        "card": {"points": 2}, "signatures": [], "repair_rounds": 0,
        "attempt": {"attempt_id": "attempt-2"},
        "budget_progress": {
            "tests_passed_delta": 1, "pass_seen": 2, "fail_seen": 1, "tests_seen": 3,
            "evidence_id": "ev-fixed", "source_attempt_id": "attempt-1",
        },
    }
    run = type("Run", (), {
        "id": "run", "tokens_used": 3_000_000, "tasks": {"T1": task},
        "limits": {"orchestrator": {"run_token_budget": 4_500_000, "tokens_per_point": 1_500_000}},
        "artifacts": {"plan": {}, "task_budget_extensions": [], "budget_decisions": []},
    })()
    service = TaskBudgetService(Bench())
    service.prepare(run, task)
    assert [row["additional_tokens"] for row in run.artifacts["task_budget_extensions"]] == [750_000]
    task["tokens_used"] = 3_900_000
    decision = service.prepare(run, task)
    assert decision.reason_code == "same_evidence"
    assert len(run.artifacts["task_budget_extensions"]) == 1


def test_two_renames_keep_one_lineage_and_its_closed_strategy():
    from app.workflow.budget.recovery import inherit_lineage, remember_removed_task

    artifacts: dict = {}
    remember_removed_task(artifacts, {
        "code": "A", "tokens_used": 100, "card": {"write_set": ["one"]},
    }, strategy_closed=True)
    first = inherit_lineage(artifacts, "B", ["one"])
    assert first["lineage_id"] == "A" and first["strategy_closed"] is True
    remember_removed_task(artifacts, {
        "code": "B", "tokens_used": 50, "lineage_id": first["lineage_id"],
        "lineage_tokens_used": first["lineage_tokens_used"], "card": {"write_set": ["one"]},
    }, strategy_closed=True)
    second = inherit_lineage(artifacts, "C", ["one"])
    assert second["lineage_id"] == "A"
    assert second["strategy_closed"] is True
    assert second["lineage_tokens_used"] == 150
    assert set(second["parents"]) == {"A", "B"}


def test_write_set_order_and_repeated_removal_do_not_reset_lineage():
    from app.workflow.budget.recovery import inherit_lineage, remember_removed_task

    artifacts: dict = {}
    remember_removed_task(artifacts, {
        "code": "A", "tokens_used": 300, "card": {"write_set": ["1", "2"]},
    }, strategy_closed=True)
    # Removed, recreated and removed again with more spend.
    remember_removed_task(artifacts, {
        "code": "A", "tokens_used": 500, "card": {"write_set": ["1", "2"]},
    }, strategy_closed=True)
    inherited = inherit_lineage(artifacts, "B", ["2", "1"])
    assert inherited["lineage_id"] == "A"
    assert inherited["strategy_closed"] is True
    assert inherited["lineage_tokens_used"] == 500


def test_changed_card_keeps_history_but_not_active_budget_evidence():
    existing = {
        "card": {"code": "T1", "title": "old"},
        "tokens_used": 10, "budget_progress": {"tests_passed_delta": 3},
        "evidence": [{"path": "history"}],
    }
    changed = merge_rebuilt_task(existing, {"card": {"code": "T1", "title": "new"}, "tokens_used": 0})
    assert changed["evidence"] == [{"path": "history"}]
    assert "budget_progress" not in changed
    same = merge_rebuilt_task(existing, {"card": {"code": "T1", "title": "old"}, "tokens_used": 0})
    assert same["budget_progress"] == {"tests_passed_delta": 3}


def test_rebuilt_task_keeps_spend_and_unchanged_cards_carry_credit_once():
    rebuilt = merge_rebuilt_task(
        {"tokens_used": 42, "repair_rounds": 3, "signatures": ["same"], "evidence": [{"path": "a"}]},
        {"tokens_used": 0, "repair_rounds": 0, "signatures": [], "code": "T1"},
    )
    assert rebuilt["tokens_used"] == 42 and rebuilt["repair_rounds"] == 3
    old = {"tasks": [{"code": "T1", "title": "same"}, {"code": "T2", "title": "old"}]}
    new = {"tasks": [{"code": "T1", "title": "same"}, {"code": "T2", "title": "new"}, {"code": "T2A", "title": "child"}]}
    run = type("Run", (), {"artifacts": {"task_budget_extensions": [
        {"task_code": "T1", "additional_tokens": 10, "plan_hash": hash_artifact(old), "actor": "orchestrator", "decision_id": "d1"},
        {"task_code": "T2", "additional_tokens": 99, "plan_hash": hash_artifact(old), "actor": "owner"},
    ]}})()
    carry_budget_records(run, old, new)
    carry_budget_records(run, old, new)
    carried = [item for item in run.artifacts["task_budget_extensions"] if item.get("carried_from_plan")]
    assert [item["task_code"] for item in carried] == ["T1"]
    artifacts = {}
    note_removed_spend(artifacts, "T2", 99)
    note_removed_spend(artifacts, "T2", 99)
    assert artifacts["task_spend_history"] == [{"task_code": "T2", "tokens_used": 99, "reason": "plan_removed"}]

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

from app.workflow.rework.review_checkpoint import (
    advance_checkpoint,
    checkpoint_directory,
    cleanup_review_checkpoints,
    load_review_checkpoint,
    prepare_review_checkpoint,
    store_controlled_json,
    store_reviewer_attempt,
)
from app.workflow.rework.review_budget import (
    budget_policy_for_run,
    budget_reservation_summary,
    ensure_reviewer_hold,
    finalize_reviewer_hold,
    trusted_role_bucket,
)
from app.workspace.process_lock import cross_process_lock, run_lock_path


def _budget_run(tmp_path, *, total_requests=10, reserved_requests=2, reserved_tokens=5000, token_limit=100000):
    from types import SimpleNamespace
    run = SimpleNamespace(
        id="run-h", artifacts={"review_repair_policy": {
            "schema": 1, "enabled": True, "ever_enabled": True,
            "policy_version": "review-repair-v1", "bound_run_id": "run-h",
            "budget": {
                "schema": 1, "policy_version": "review-repair-v2", "bound_run_id": "run-h",
                "enabled": True, "total_requests": total_requests,
                "reviewer_reserved_requests": reserved_requests,
                "reviewer_reserved_tokens": reserved_tokens,
                "coder_max_requests": total_requests - reserved_requests,
                "reviewer_max_attempts": reserved_requests,
            },
        }},
        limits={"orchestrator": {"run_token_budget": token_limit}},
        tokens_used=0,
    )
    task = {"code": "T-04", "points": 8, "tokens_used": 0, "attempt": {"attempt_id": "attempt-1"}, "card": {"points": 8}}
    return run, task


def test_cross_process_lock_serializes_counter_and_is_reentrant(tmp_path):
    lock = tmp_path / "run.lock"
    counter = tmp_path / "counter.txt"
    counter.write_text("0")
    script = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "from app.workspace.process_lock import cross_process_lock\n"
        "p=Path(sys.argv[2]); c=Path(sys.argv[3])\n"
        "with cross_process_lock(p):\n"
        "    n=int(c.read_text()); time.sleep(0.05); c.write_text(str(n+1))\n"
    )
    procs = [subprocess.Popen([sys.executable, "-c", script, str(Path(__file__).resolve().parents[2]), str(lock), str(counter)]) for _ in range(4)]
    for proc in procs:
        assert proc.wait(timeout=20) == 0
    assert counter.read_text() == "4"
    # reentrant within one process
    with cross_process_lock(lock):
        with cross_process_lock(lock):
            pass
    assert run_lock_path(tmp_path) == tmp_path / ".run.lock"


def test_checkpoint_permissions_attempts_retention_and_phase(tmp_path):
    run_dir = tmp_path
    _p, cp = prepare_review_checkpoint(run_dir, {
        "run_id": "run-h", "task_code": "T-04", "attempt_id": "a1", "round_no": 1,
        "candidate_commit": "sha1", "integration_sha": "int", "review_base": "int",
        "last_reviewed_commit": "old", "contract_fingerprint": "cfp", "policy_fingerprint": "pfp",
        "idempotency_key": "idem-1", "coder_done": {"issue_results": []},
        "acceptance": {"cmd_results": [], "judged": {}}, "ledger_before_fingerprint": "lfp",
        "review_input_sha256": "rin",
    })
    cid = cp["checkpoint_id"]
    cdir = checkpoint_directory(run_dir, "T-04")
    if os.name != "nt":
        assert stat.S_IMODE(cdir.stat().st_mode) == 0o700
    cpath = cdir / f"{cid}.json"
    if os.name != "nt":
        assert stat.S_IMODE(cpath.stat().st_mode) == 0o600
    fpath, _ = store_controlled_json(run_dir, "T-04", cid, "coder-done", {"issue_results": []})
    if os.name != "nt":
        assert stat.S_IMODE(fpath.stat().st_mode) == 0o600
        assert stat.S_IMODE(fpath.parent.stat().st_mode) == 0o700
    cp2 = advance_checkpoint(run_dir, cp, expected_phase="prepared", next_phase="review_requested")
    assert cp2["phase"] == "review_requested"
    apath, attempt = store_reviewer_attempt(run_dir, "T-04", cid, attempt_no=1, kind="initial", request_id="req-1", status="requested")
    if os.name != "nt":
        assert stat.S_IMODE(apath.stat().st_mode) == 0o600
    assert attempt["request_id"] == "req-1"
    cp3 = advance_checkpoint(run_dir, cp2, expected_phase="review_requested", next_phase="reviewer_completed")
    cp4 = advance_checkpoint(run_dir, cp3, expected_phase="reviewer_completed", next_phase="gates_completed")
    assert cp4["phase"] == "gates_completed"
    assert load_review_checkpoint(run_dir, "T-04", cid)["phase"] == "gates_completed"
    # terminal retention: keep latest 8, never delete active
    for i in range(10):
        _p, item = prepare_review_checkpoint(run_dir, {
            "run_id": "run-h", "task_code": "T-04", "attempt_id": f"a{i+2}", "round_no": i+2,
            "candidate_commit": f"sha{i}", "integration_sha": "int", "review_base": "int",
            "last_reviewed_commit": "old", "contract_fingerprint": "cfp", "policy_fingerprint": "pfp",
            "idempotency_key": f"idem-{i}", "coder_done": {}, "acceptance": {},
            "ledger_before_fingerprint": "lfp", "review_input_sha256": "rin",
        })
        advance_checkpoint(run_dir, item, expected_phase="prepared", next_phase="needs_human")
    deleted = cleanup_review_checkpoints(run_dir, "T-04", keep_terminal=8)
    remaining = sorted(checkpoint_directory(run_dir, "T-04").glob("RC-*.json"))
    assert len(remaining) == 8  # only latest 8 terminal checkpoints retained
    assert len(deleted) == 3


def test_reviewer_budget_hold_isolated_from_coder_and_released_on_terminal(tmp_path):
    run, task = _budget_run(tmp_path)
    assert trusted_role_bucket("code_reviewer") == "reviewer"
    assert trusted_role_bucket("coder") == "coder"
    hold = ensure_reviewer_hold(run, task, run_dir=tmp_path, attempt_id="attempt-1")
    assert hold is not None and hold["status"] == "held"
    assert hold["original_requests"] == 2 and hold["original_tokens"] == 5000
    # idempotent per attempt
    assert ensure_reviewer_hold(run, task, run_dir=tmp_path, attempt_id="attempt-1")["request_id"] == hold["request_id"]
    summary = budget_reservation_summary(run, run_dir=tmp_path)
    assert summary["remaining_reviewer_requests"] == 2
    assert summary["remaining_reviewer_tokens"] == 5000
    # invalid budget policy fails closed (no hold)
    bad = dict(run.artifacts["review_repair_policy"])
    bad = {**bad, "budget": {**bad["budget"], "bound_run_id": "other"}}
    run.artifacts["review_repair_policy"] = bad
    assert budget_policy_for_run(run) is None
    run.artifacts["review_repair_policy"] = {**bad, "budget": {**bad["budget"], "bound_run_id": "run-h"}}
    released = finalize_reviewer_hold(run, run_dir=tmp_path, task_code="T-04", attempt_id="attempt-1", reason="short_circuit")
    assert len(released) == 1
    assert budget_reservation_summary(run, run_dir=tmp_path)["remaining_reviewer_requests"] == 0


def test_review_diff_inputs_dual_baseline_and_gate_labels(tmp_path):
    from app.workflow.rework.review_gate import review_diff_inputs, incremental_review_inputs
    repo = tmp_path / "repo"; repo.mkdir()
    def git(*args):
        out = subprocess.run(["git", "-C", str(repo), *args], text=True, capture_output=True)
        assert out.returncode == 0, out.stderr
        return out.stdout.strip()
    git("init", "-q"); git("config", "user.email", "t@local"); git("config", "user.name", "T")
    (repo / "app").mkdir(); (repo / "app/server.py").write_text("v1\n")
    git("add", "."); git("commit", "-qm", "base"); base = git("rev-parse", "HEAD")
    (repo / "app/server.py").write_text("v2\n"); git("add", "."); git("commit", "-qm", "first"); first = git("rev-parse", "HEAD")
    (repo / "app/server.py").write_text("v3\n"); git("add", "."); git("commit", "-qm", "second"); second = git("rev-parse", "HEAD")
    meta = review_diff_inputs(repo, candidate_sha=second, integration_sha=base, review_base=base,
                              last_reviewed_commit=first, cumulative_names=["app/server.py"], write_set=["app/server.py"])
    assert meta["review_diff_kind"] == "round_changes"
    assert "v1" in meta["cumulative_diff"] and "v3" in meta["cumulative_diff"]
    assert "v2" in meta["review_diff"] and "v3" in meta["review_diff"] and "v1" not in meta["review_diff"]
    assert meta["review_diff_base"] == first and meta["cumulative_diff_base"] == base
    inc = incremental_review_inputs({"findings": [], "last_review_round": 1}, round_no=2,
                                    review_diff=meta["review_diff"], diff_meta=meta)
    assert inc["review_diff"] == meta["review_diff"]
    assert inc["cumulative_diff"] == meta["cumulative_diff"]
    assert inc["review_diff_base"] == first and inc["cumulative_diff_base"] == base
    first_meta = review_diff_inputs(repo, candidate_sha=first, integration_sha=base, review_base=base,
                                    last_reviewed_commit="", cumulative_names=["app/server.py"], write_set=["app/server.py"])
    assert first_meta["review_diff_kind"] == "first_review" and first_meta["review_diff"] == ""
    same_meta = review_diff_inputs(repo, candidate_sha=second, integration_sha=base, review_base=base,
                                   last_reviewed_commit=second, cumulative_names=["app/server.py"], write_set=["app/server.py"])
    assert same_meta["review_diff_kind"] == "no_change" and same_meta["review_diff"] == ""
    bad = review_diff_inputs(repo, candidate_sha=second, integration_sha=base, review_base=base,
                             last_reviewed_commit="deadbeef", cumulative_names=["app/server.py"], write_set=["app/server.py"])
    assert bad["review_diff_kind"] == "invalid_baseline"


def test_coder_step_override_policy_bound_default_and_tamper_fail_closed(tmp_path):
    from types import SimpleNamespace
    from app.workflow.rework.review_budget import (
        effective_coder_step_limit, reviewer_hold_sufficient, reviewer_reserve_requirement,
    )
    run = SimpleNamespace(
        id="run-h",
        artifacts={"review_repair_policy": {
            "schema": 1, "enabled": True, "ever_enabled": True,
            "policy_version": "review-repair-v1", "bound_run_id": "run-h",
            "budget": {
                "schema": 1, "policy_version": "review-repair-v2", "bound_run_id": "run-h",
                "enabled": True, "total_requests": 100, "reviewer_reserved_requests": 2,
                "reviewer_reserved_tokens": 2_000_000, "coder_max_requests": 80,
                "reviewer_max_attempts": 2, "coder_max_steps": 80, "coder_task_code": "T-04",
                "reviewer_max_response_bytes": 1048576,
            },
        }},
        limits={"orchestrator": {"max_tool_steps": 20, "run_token_budget": 10_000_000}},
        tokens_used=0,
    )
    task = {"code": "T-04", "points": 8, "tokens_used": 0, "attempt": {"attempt_id": "a1"}, "card": {"points": 8}}
    card = SimpleNamespace(budget=SimpleNamespace(max_tool_steps=50), code="T-04")
    assert effective_coder_step_limit(run, "T-04", card) == (80, "")
    # old/default policy without override keeps card 50
    old = SimpleNamespace(id="run-old", artifacts={"review_repair_policy": {
        "schema": 1, "enabled": True, "policy_version": "review-repair-v1", "bound_run_id": "run-old",
    }}, limits={"orchestrator": {"max_tool_steps": 20}})
    assert effective_coder_step_limit(old, "T-04", card) == (50, "")
    # wrong task / tampered / lower than card fail closed
    run.artifacts["review_repair_policy"]["budget"]["coder_task_code"] = "T-01"
    assert effective_coder_step_limit(run, "T-04", card)[1]
    run.artifacts["review_repair_policy"]["budget"].update(coder_task_code="T-04", coder_max_steps="80")
    assert effective_coder_step_limit(run, "T-04", card)[1]
    run.artifacts["review_repair_policy"]["budget"].update(coder_max_steps=40)
    assert effective_coder_step_limit(run, "T-04", card)[1]
    run.artifacts["review_repair_policy"]["budget"].update(coder_max_steps=80)
    # reserve upper bound uses actual serialized bytes and enforced response byte cap
    messages = [{"role": "user", "content": "中文/\"escape\"\n" + "x" * 50000}]
    schema = {"type": "object", "properties": {"verdict": {"type": "string"}}}
    req = reviewer_reserve_requirement(messages, schema, 8192, 1048576)
    assert req > 1048576 + 8192
    hold = ensure_reviewer_hold(run, task, run_dir=tmp_path, attempt_id="a1")
    assert reviewer_hold_sufficient(run, task, run_dir=tmp_path, attempt_id="a1", required=2_000_000)[0] is True
    assert reviewer_hold_sufficient(run, task, run_dir=tmp_path, attempt_id="a1", required=2_000_001)[0] is False


def test_reviewer_reserve_requirement_bounds_escaped_response_and_real_serialization():
    import json
    from app.execution.call_budget import request_input_upper_bound
    from app.schemas.common import CodeReview
    from app.workflow.rework.review_budget import reviewer_reserve_requirement
    schema = CodeReview.model_json_schema()
    messages = [{"role": "system", "content": "评审"}, {"role": "user", "content": '资料 "quoted" \\ \x01'}]
    max_tokens = 8192
    response_cap = 4096
    # Worst-case JSON escaping: every byte is a control character (6 bytes escaped).
    response = "\x01" * response_cap
    retry_text = "输出不符合格式，错误：" + "issues.0.text (missing); " * 20 + "，请按格式重新输出"
    retry_messages = messages + [
        {"role": "assistant", "content": response},
        {"role": "user", "content": retry_text},
    ]
    actual_required = (
        request_input_upper_bound(messages, None, schema) + max_tokens
        + request_input_upper_bound(retry_messages, None, schema) + max_tokens
    )
    bound = reviewer_reserve_requirement(messages, schema, max_tokens, response_cap)
    assert bound >= actual_required, (bound, actual_required)


def test_reviewer_hold_sufficient_never_borrows_other_attempt_hold(tmp_path):
    from app.workflow.rework.review_budget import ensure_reviewer_hold, reviewer_hold_sufficient
    run, task = _budget_run(tmp_path)
    hold = ensure_reviewer_hold(run, task, run_dir=tmp_path, attempt_id="attempt-1")
    assert hold is not None
    ok, reason, found = reviewer_hold_sufficient(run, task, run_dir=tmp_path, attempt_id="attempt-1", required=4999)
    assert ok is True and found is not None
    ok2, reason2, found2 = reviewer_hold_sufficient(run, task, run_dir=tmp_path, attempt_id="attempt-other", required=1)
    assert ok2 is False and found2 is None
    assert "attempt" in reason2 or "预留" in reason2
    ok3, _, _ = reviewer_hold_sufficient(run, task, run_dir=tmp_path, attempt_id="", required=1)
    assert ok3 is False

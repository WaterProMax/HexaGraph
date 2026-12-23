from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

WORKER = Path(__file__).with_name("_h_os_recovery_worker.py")
BACKEND = Path(__file__).resolve().parents[2]


def _run_child(mode: str, data_dir: Path, log: Path, run_id: str = "", timeout: int = 90):
    proc = subprocess.Popen(
        [sys.executable, str(WORKER), mode, str(data_dir), str(log), run_id],
        cwd=str(BACKEND), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        stdout, stderr = proc.communicate(timeout=10)
        raise AssertionError(f"child {mode} timed out: {stdout[-500:]} {stderr[-1000:]}")
    return SimpleNamespace(returncode=proc.returncode, stdout=stdout, stderr=stderr, pid=proc.pid)


def _calls(log: Path) -> list[dict]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text().splitlines() if line.strip()]


def _snapshot(data_dir: Path) -> tuple[Path, dict]:
    snaps = list((data_dir / "runs").glob("*/snapshot.json"))
    assert len(snaps) == 1
    return snaps[0], json.loads(snaps[0].read_text())


@pytest.mark.parametrize("scenario", ["prepared", "inflight", "completed"])
async def test_real_os_process_exit_and_new_process_disk_recovery(tmp_path, scenario):
    data_dir = tmp_path / "data"
    log = tmp_path / "provider-calls.jsonl"
    mode = {"prepared": "prepared_exit", "inflight": "inflight_exit", "completed": "completed_exit"}[scenario]
    a = _run_child(mode, data_dir, log)
    expected_rc = {"prepared": 77, "inflight": 78, "completed": 79}[scenario]
    assert a.returncode == expected_rc, (a.returncode, a.stdout[-500:], a.stderr[-2000:])
    calls_a = _calls(log)
    assert calls_a and {c["pid"] for c in calls_a} == {a.pid}
    assert sum(1 for c in calls_a if c["role"] == "coder") == 2
    if scenario == "prepared":
        assert sum(1 for c in calls_a if c["role"] == "code_reviewer") == 0
    else:
        assert sum(1 for c in calls_a if c["role"] == "code_reviewer") == 1
    snap_path, snapshot = _snapshot(data_dir)
    run_id = snapshot["id"]
    task_a = snapshot["tasks"]["T-01"]
    assert task_a.get("review_checkpoint_id")
    data_path = snap_path.parent / "budget_ledger.json"
    ledger_a = json.loads(data_path.read_text())
    base_head = snapshot["tasks"]["T-01"]["attempt"]["integration_ref_sha"]
    repo_path = snap_path.parent / "repo"
    cp_id = str(task_a["review_checkpoint_id"])
    cp_root = snap_path.parent / "evidence/review_checkpoints/T-01"
    cp_dir = cp_root / cp_id
    cp_a = json.loads((cp_root / f"{cp_id}.json").read_text())
    attempts_a = [json.loads(f.read_text()) for f in sorted(cp_dir.glob("reviewer-attempt-*.json"))]
    reqs_a = {r["request_id"]: r for r in ledger_a["records"].values()
              if r.get("record_kind") == "request" and r.get("role") == "code_reviewer"}
    hold_a = next(r for r in ledger_a["records"].values() if r.get("record_kind") == "hold")
    if scenario == "prepared":
        assert cp_a["phase"] == "review_requested"
        assert attempts_a == [] and reqs_a == {}
        assert hold_a["remaining_requests"] == 2
    elif scenario == "inflight":
        assert cp_a["phase"] == "review_requested"
        assert len(attempts_a) == 1 and attempts_a[0]["status"] == "requested"
        rid = attempts_a[0]["request_id"]
        assert rid and rid in reqs_a and len(reqs_a) == 1
        assert reqs_a[rid]["status"] == "reserved"
        assert hold_a["remaining_requests"] == 1
    else:
        assert cp_a["phase"] == "reviewer_completed"
        assert len(attempts_a) == 1 and attempts_a[0]["status"] == "completed"
        rid = attempts_a[0]["request_id"]
        assert rid and rid in reqs_a and len(reqs_a) == 1
        assert reqs_a[rid]["status"] == "settled"
        assert hold_a["remaining_requests"] == 1

    resume_mode = {"prepared": "prepared_resume", "inflight": "inflight_resume", "completed": "completed_resume"}[scenario]
    b = _run_child(resume_mode, data_dir, log, run_id=run_id)
    assert b.returncode == 0, (b.returncode, b.stdout[-1000:], b.stderr[-3000:])
    payload = json.loads(b.stdout.strip().splitlines()[-1])
    assert payload["pid"] == b.pid and payload["pid"] != a.pid
    calls_after = _calls(log)
    new_calls = calls_after[len(calls_a):]
    assert all(c["pid"] == b.pid for c in new_calls)
    reqs_b = {r["request_id"]: r for r in payload["budget_records"]
              if r.get("record_kind") == "request" and r.get("role") == "code_reviewer"}
    hold_b = next(r for r in payload["budget_records"] if r.get("record_kind") == "hold")
    cp_b = json.loads((cp_root / f"{cp_id}.json").read_text())
    attempts_b = [json.loads(f.read_text()) for f in sorted(cp_dir.glob("reviewer-attempt-*.json"))]
    if scenario == "prepared":
        assert payload["result"]["state"] == "done", payload
        assert len(new_calls) == 1 and new_calls[0]["role"] == "code_reviewer"
        assert sum(1 for c in calls_after if c["role"] == "coder") == 2
        assert sum(1 for c in calls_after if c["role"] == "code_reviewer") == 1
        assert payload["checkpoint_phase"] == "gates_completed" and cp_b["phase"] == "gates_completed"
        assert payload["task_state"] == "done"
        assert payload["repo_head"] != base_head
        assert payload["reader_findings"] == ["resolved"]
        assert len(reqs_b) == 1 and not (set(reqs_b) & set(reqs_a))
        bid = next(iter(reqs_b))
        assert reqs_b[bid]["status"] == "settled"
        assert len(attempts_b) == 1 and attempts_b[0]["request_id"] == bid
        assert hold_b["status"] in {"released", "consumed"} and hold_b["remaining_requests"] in {0, 1}
        assert payload["task_needs_reconciliation"] is False and payload["task_paused"] is False
        assert payload["run_paused"] is False
        assert payload["workflow_needs_reconciliation"] is None
        assert not payload["workflow_needs_reconciliation_tasks"]
    elif scenario == "inflight":
        assert payload["result"]["state"] == "needs_human", payload
        assert new_calls == []
        assert payload["task_state"] == "needs_human"
        assert payload["checkpoint_phase"] == "review_requested"
        assert payload["repo_head"] == base_head
        assert payload["reader_findings"] == ["open"]
        reviewer_reqs = [r for r in payload["budget_records"]
                         if r.get("record_kind") == "request" and r.get("role") == "code_reviewer"]
        assert len(reviewer_reqs) == 1 and reviewer_reqs[0]["status"] == "reserved"
        assert set(reqs_b) == set(reqs_a)
        assert reviewer_reqs[0]["request_id"] == attempts_a[0]["request_id"]
        hold = next(r for r in payload["budget_records"] if r.get("record_kind") == "hold")
        assert hold["status"] in {"held", "consumed"} and hold["remaining_requests"] == 1
        assert hold_b["remaining_requests"] == hold_a["remaining_requests"] == 1
        assert attempts_b and len(attempts_b) == 1 and attempts_b[0]["request_id"] == attempts_a[0]["request_id"]
    else:
        assert payload["result"]["state"] == "done", payload
        assert new_calls == [] and payload["provider_calls"] == 0
        assert sum(1 for c in calls_after if c["role"] == "code_reviewer") == 1
        assert sum(1 for c in calls_after if c["role"] == "coder") == 2
        assert payload["checkpoint_phase"] == "gates_completed"
        assert payload["task_state"] == "done"
        assert payload["repo_head"] != base_head
        assert payload["reader_findings"] == ["resolved"]
        # Merge happened exactly once: seed -> candidate -> one merge commit.
        count = subprocess.run(
            ["git", "-C", str(repo_path), "rev-list", "--count", f"{base_head}..HEAD"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        assert count == "2", count
        reviewer_reqs = [r for r in payload["budget_records"]
                         if r.get("record_kind") == "request" and r.get("role") == "code_reviewer"]
        assert len(reviewer_reqs) == 1 and reviewer_reqs[0]["status"] == "settled"
        assert set(reqs_b) == set(reqs_a)
        rid = attempts_a[0]["request_id"]
        assert reviewer_reqs[0]["request_id"] == rid
        assert reqs_b[rid]["actual_tokens"] == reqs_a[rid]["actual_tokens"]
        assert reqs_b[rid]["reserved"] == reqs_a[rid]["reserved"]
        assert hold_b["remaining_requests"] == 0 and hold_b["status"] in {"released", "consumed"}
        assert payload["task_needs_reconciliation"] is False and payload["task_paused"] is False
        assert payload["run_paused"] is False
        assert payload["workflow_needs_reconciliation"] is None
        assert not payload["workflow_needs_reconciliation_tasks"]

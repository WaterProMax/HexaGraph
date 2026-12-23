from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

WORKER = Path(__file__).with_name("_h_os_recovery_worker.py")
BACKEND = Path(__file__).resolve().parents[2]


def _spawn(args: list[str]):
    return subprocess.Popen(
        [sys.executable, str(WORKER), *args], cwd=str(BACKEND),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )


def _wait(proc: subprocess.Popen, label: str, timeout: int = 60):
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate(timeout=10)
        raise AssertionError(f"{label} timed out: {out[-500:]} {err[-1000:]}")
    return SimpleNamespace(returncode=proc.returncode, stdout=out, stderr=err, pid=proc.pid)


def _events(log: Path) -> list[dict]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text().splitlines() if line.strip()]


def _snapshot(data_dir: Path) -> tuple[Path, dict]:
    snaps = list((data_dir / "runs").glob("*/snapshot.json"))
    assert len(snaps) == 1
    return snaps[0], json.loads(snaps[0].read_text())


def _run_race_once(base: Path, scenario: str):
    base.mkdir(parents=True)
    data_dir = base / "data"
    log = base / "audit.jsonl"
    prep_mode = "prepared_exit" if scenario == "prepared" else "inflight_exit"
    prep = _wait(_spawn([prep_mode, str(data_dir), str(log)]), "prepare")
    assert prep.returncode == (77 if scenario == "prepared" else 78), (prep.returncode, prep.stderr[-2000:])
    snap_path, snap = _snapshot(data_dir)
    run_id = snap["id"]
    run_dir = snap_path.parent
    baseline = snap["tasks"]["T-01"]["attempt"]["integration_ref_sha"]
    before_events = _events(log)
    assert sum(1 for e in before_events if e.get("event") == "provider_call" and e.get("role") == "coder") == 2
    reviewer_before = sum(1 for e in before_events if e.get("event") == "provider_call" and e.get("role") == "code_reviewer")
    assert reviewer_before == (0 if scenario == "prepared" else 1)
    # Snapshot bytes before the race for overwrite/regression comparison.
    before_snapshot = snap_path.read_bytes()
    before_ledger = json.loads((run_dir / "budget_ledger.json").read_text())
    before_tokens = int(snap.get("tokens_used") or 0)
    before_task_tokens = int((snap["tasks"]["T-01"].get("tokens_used") or 0))

    barrier = base / "barrier"
    racers = [
        _spawn(["race_resume", str(data_dir), str(log), run_id, scenario, str(barrier)])
        for _ in range(2)
    ]
    results = [_wait(proc, f"racer-{i}") for i, proc in enumerate(racers)]
    for r in results:
        assert r.returncode == 0, (r.returncode, r.stdout[-1000:], r.stderr[-3000:])
    payloads = [json.loads(r.stdout.strip().splitlines()[-1]) for r in results]
    pids = {r.pid for r in results}
    assert len(pids) == 2 and all(p["pid"] in pids for p in payloads)
    events = _events(log)
    rentries = [e for e in events if e.get("event") == "attempt_start"]
    assert {e["pid"] for e in rentries} == pids
    holder_events = [e for e in events if e.get("event") == "lock_holder"]
    probe_events = [e for e in events if e.get("event") == "lock_probe"]
    contention = [e for e in events if e.get("event") == "contention_observed"]
    after_block = [e for e in events if e.get("event") == "lock_acquired_after_block"]
    assert len(holder_events) == 1 and len(probe_events) == 1
    assert holder_events[0]["pid"] in pids and probe_events[0]["pid"] in pids
    assert holder_events[0]["pid"] != probe_events[0]["pid"]
    assert probe_events[0]["busy"] is True and probe_events[0]["holder_pid"] == holder_events[0]["pid"]
    assert probe_events[0]["lock_path"] == holder_events[0]["lock_path"]
    assert len(contention) == 1 and contention[0]["pid"] == holder_events[0]["pid"]
    assert contention[0]["other_pid"] == probe_events[0]["pid"]
    assert len(after_block) == 1 and after_block[0]["pid"] == probe_events[0]["pid"]
    assert after_block[0]["holder_pid"] == holder_events[0]["pid"]
    idx = {id(e): i for i, e in enumerate(events)}
    assert idx[id(holder_events[0])] < idx[id(probe_events[0])] < idx[id(contention[0])] < idx[id(after_block[0])]
    provider = [e for e in events if e.get("event") == "provider_call"]
    assert sum(1 for e in provider if e["role"] == "coder") == 2  # never rerun Coder
    final_snap = json.loads(snap_path.read_text())
    task = final_snap["tasks"]["T-01"]
    ledger = json.loads((run_dir / "budget_ledger.json").read_text())
    records = ledger["records"]
    request_ids = [r["request_id"] for r in records.values() if r.get("record_kind") == "request"]
    assert len(request_ids) == len(set(request_ids))
    cp_id = str(task.get("review_checkpoint_id") or "")
    cdir = run_dir / "evidence" / "review_checkpoints" / "T-01" / cp_id
    attempts = [json.loads(p.read_text()) for p in sorted(cdir.glob("reviewer-attempt-*.json"))]
    reviewer_reqs = [r for r in records.values() if r.get("record_kind") == "request" and r.get("role") == "code_reviewer"]
    holds = [r for r in records.values() if r.get("record_kind") == "hold"]
    assert len(holds) == 1

    def _req_summary(led: dict) -> dict:
        recs = [r for r in led["records"].values() if isinstance(r, dict) and r.get("record_kind") == "request"]
        return {
            "count": len(recs),
            "coder_count": sum(1 for r in recs if r.get("role") == "coder"),
            "reviewer_count": sum(1 for r in recs if r.get("role") == "code_reviewer"),
            "settled_actual": sum(int(r.get("actual_tokens") or 0) for r in recs if r.get("status") == "settled"),
            "reviewer_actual": sum(int(r.get("actual_tokens") or 0) for r in recs if r.get("role") == "code_reviewer" and r.get("status") == "settled"),
            "reserved": sum(int(r.get("reserved") or 0) for r in recs if r.get("status") == "reserved"),
            "uncertain_reserved": sum(int(r.get("reserved") or 0) for r in recs if r.get("status") == "uncertain"),
        }
    b = _req_summary(before_ledger)
    a = _req_summary(ledger)
    # Every request record must conserve its reservation/actual accounting.
    for rec in records.values():
        if rec.get("record_kind") != "request":
            continue
        assert int(rec.get("actual_tokens") or 0) <= int(rec.get("reserved") or 0)
        if rec.get("status") == "settled":
            assert int(rec.get("actual_tokens") or 0) == int(rec.get("tokens_in") or 0) + int(rec.get("tokens_out") or 0)
    if scenario == "prepared":
        assert a["reviewer_count"] == b["reviewer_count"] + 1
        assert a["coder_count"] == b["coder_count"] == 2
        assert a["count"] == b["count"] + 1
        assert a["reviewer_actual"] - b["reviewer_actual"] == 130
        assert a["settled_actual"] - b["settled_actual"] == 130
        assert int(final_snap.get("tokens_used") or 0) - before_tokens == 130
        assert int(task.get("tokens_used") or 0) - before_task_tokens == 130
        assert sum(1 for e in provider if e["role"] == "code_reviewer") == 1
        assert sum(1 for e in events if e.get("event") == "merge") == 1
        assert sum(1 for e in events if e.get("event") == "regression") == 1
        assert {p["result"]["state"] for p in payloads} == {"done"}
        assert {p["task_state"] for p in payloads} == {"done"}
        assert all(p["task_needs_reconciliation"] is False and p["task_paused"] is False for p in payloads)
        assert all(p["run_paused"] is False and p["workflow_needs_reconciliation"] is False for p in payloads)
        assert task["state"] == "done" and not task.get("needs_reconciliation") and not task.get("paused")
        assert (task.get("review_ledger") or {}).get("findings", [{}])[0].get("status") == "resolved"
        assert len(reviewer_reqs) == 1 and reviewer_reqs[0]["status"] == "settled"
        assert int(reviewer_reqs[0]["actual_tokens"]) == 130
        assert len(attempts) == 1 and attempts[0]["status"] == "completed"
        assert attempts[0]["request_id"] == reviewer_reqs[0]["request_id"] and attempts[0]["request_id"] not in {
            r["request_id"] for r in before_ledger["records"].values() if r.get("record_kind") == "request"
        }
        hold = holds[0]
        assert hold["status"] in {"released", "consumed"} and hold["remaining_requests"] in {0, 1}
        assert not any(r.get("record_kind") == "request" and r.get("status") in {"reserved", "uncertain"} for r in records.values())
        assert subprocess.run(
            ["git", "-C", str(run_dir / "repo"), "rev-parse", "HEAD"], capture_output=True, text=True
        ).stdout.strip() != baseline
    else:
        assert a["reviewer_count"] == b["reviewer_count"]
        assert a["count"] == b["count"]
        assert a["coder_count"] == b["coder_count"] == 2
        assert a["reviewer_actual"] == b["reviewer_actual"] == 0
        assert a["settled_actual"] == b["settled_actual"]
        assert a["reserved"] == b["reserved"] and a["uncertain_reserved"] == b["uncertain_reserved"] == 0
        assert int(final_snap.get("tokens_used") or 0) == before_tokens
        assert int(task.get("tokens_used") or 0) == before_task_tokens
        assert sum(1 for e in provider if e["role"] == "code_reviewer") == 1  # only child A's in-flight call
        assert sum(1 for e in events if e.get("event") == "merge") == 0
        assert sum(1 for e in events if e.get("event") == "regression") == 0
        assert {p["result"]["state"] for p in payloads} == {"needs_human"}
        assert {p["task_state"] for p in payloads} == {"needs_human"}
        assert task["state"] == "needs_human"
        assert (task.get("review_ledger") or {}).get("findings", [{}])[0].get("status") == "open"
        assert len(reviewer_reqs) == 1 and reviewer_reqs[0]["status"] == "reserved"
        assert len(attempts) == 1 and attempts[0]["status"] == "requested"
        assert attempts[0]["request_id"] == reviewer_reqs[0]["request_id"]
        assert reviewer_reqs[0]["request_id"] in {
            r["request_id"] for r in before_ledger["records"].values() if r.get("record_kind") == "request"
        }
        hold = holds[0]
        before_holds = [r for r in before_ledger["records"].values() if r.get("record_kind") == "hold"]
        assert len(before_holds) == 1
        assert hold["status"] in {"held", "consumed"} and hold["remaining_requests"] == 1
        assert hold["remaining_requests"] == before_holds[0]["remaining_requests"]
        assert hold["remaining_tokens"] == before_holds[0]["remaining_tokens"]
        assert subprocess.run(
            ["git", "-C", str(run_dir / "repo"), "rev-parse", "HEAD"], capture_output=True, text=True
        ).stdout.strip() == baseline
        assert snap_path.read_bytes() != before_snapshot  # first racer persisted the safe human stop


def test_two_os_processes_race_prepared_checkpoint_three_repeats(tmp_path):
    for i in range(3):
        _run_race_once(tmp_path / f"prepared-{i}", "prepared")


def test_two_os_processes_race_inflight_unknown_three_repeats(tmp_path):
    for i in range(3):
        _run_race_once(tmp_path / f"inflight-{i}", "inflight")

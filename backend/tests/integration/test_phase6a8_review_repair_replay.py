from __future__ import annotations

import json
from pathlib import Path

from app.workflow.rework.review_checks import classify_disposition
from app.workflow.rework.review_gate import pre_review_gate

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "review_repair_t04_cases.json"


def _load():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_t04_sanitized_history_counts_and_switch_comparison():
    data = _load()
    assert data["facts"]["issues_total"] == [5, 11, 9]
    assert data["facts"]["actual_blocking"] == [4, 8, 5]
    cases = data["cases"]
    for round_no, total, blocking in [(3, 5, 4), (4, 11, 8), (5, 9, 5)]:
        subset = [c for c in cases if c["round"] == round_no]
        assert len(subset) == total
        assert sum(1 for c in subset if c["historical_blocking"]) == blocking
    # Switch off: legacy reviewer self-reported blocking count is preserved.
    off_counts = {
        r: sum(1 for c in cases if c["round"] == r and c["historical_blocking"])
        for r in (3, 4, 5)
    }
    assert off_counts == {3: 4, 4: 8, 5: 5}
    # Switch on: contract scope + evidence rules filter false premises/out-of-scope.
    on_blockers = {}
    for r in (3, 4, 5):
        blockers = []
        false_blockers = []
        for c in cases:
            if c["round"] != r:
                continue
            resolution = {
                "status": "unknown" if c["contract_ref"].startswith("UNKNOWN_") else "valid",
                "normalized_ref": c["contract_ref"],
            }
            disposition = classify_disposition(
                {"blocking": c["historical_blocking"], "expected": "x", "actual": "y"},
                contract_resolution=resolution,
                evidence_valid=bool(c["scripted_evidence_valid"]),
                has_authorized_check=bool(c["scripted_has_authorized_check"]),
            )
            if disposition in {"reproducible_violation", "trusted_semantic_defect"}:
                blockers.append(c["seq"])
                if not c["expected_true_defect"]:
                    false_blockers.append(c["seq"])
            elif c["historical_blocking"] and c["expected_true_defect"]:
                raise AssertionError(f"true defect leaked in round {r}: {c['text']}")
        on_blockers[r] = blockers
        assert false_blockers == []
    # All true defects in each round remain blocked; false premises are not verified blockers.
    assert all(len(on_blockers[r]) >= 1 for r in (3, 4, 5))
    # Scripted simulation is not real-model evidence.
    assert "scripted" in data["source"] or "sanitized" in data["source"]


def test_t04_attempt3_zero_write_is_rejected_before_reviewer():
    ledger = {
        "findings": [{
            "finding_id": "fnd-t04-json", "status": "open",
            "disposition": "trusted_semantic_defect", "blocking": True,
            "text": "原 11 项全绿但未覆盖合法非对象 JSON", "contract_ref": "F9",
        }],
        "last_review_round": 4, "last_reviewed_commit": "d984d746",
    }
    gate = pre_review_gate(
        {}, object(), ledger, [], candidate_sha="d984d746", changed=False,
        last_reviewed_commit="d984d746",
    )
    assert gate["action"] == "short_circuit_fail"
    assert gate["reason"] in {"incomplete_repair", "no_progress"}
    assert gate["fields"]["review_status"] == "no_progress"
    assert "fnd-t04-json" in gate["output"]

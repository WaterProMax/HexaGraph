from __future__ import annotations

from types import SimpleNamespace

from app.execution.task_contract import resolve_task_contract
from app.schemas.docs import AcceptanceCheck, TaskCard
from app.workflow.rework.review_checks import (
    authorized_acceptance_checks,
    classify_check_result,
    classify_disposition,
    recheck_findings,
    validate_evidence_item,
)
from app.workflow.rework.review_findings import normalize_finding


def _card():
    return TaskCard.model_validate({
        "code": "T-04", "title": "api", "kind": "impl", "module": "M1",
        "sources": ["F9"], "description": "d", "write_set": ["app/server.py"],
        "outputs": ["app/server.py"],
        "acceptance": [AcceptanceCheck(cmd=["python", "-m", "pytest", "-q", "tests/test_api.py"],
                                       pass_criteria="pass", from_criterion="F9")],
        "points": 2, "priority": "P0", "role": "coder",
    })


def _contract():
    run = SimpleNamespace(artifacts={
        "spec": {"features": [{"code": "F9", "title": "api", "acceptance": ["non-object JSON 400"]}]},
        "design": {"modules": [{"code": "M1", "name": "api"}], "interfaces": [], "data": []},
        "plan": None,
    }, tasks={})
    return resolve_task_contract(run, _card())


def test_only_approved_acceptance_checks_execute():
    card = _card()
    approved = authorized_acceptance_checks(card)
    assert list(approved) == ["T-04:acceptance:0"]
    result = classify_check_result({"exit_code": 1, "output": "assert 500 == 400"})
    assert result == "assertion_failure"
    assert classify_check_result({"exit_code": 0, "output": "1 passed"}) == "pass"
    assert classify_check_result({"exit_code": 1, "timeout": True}) == "timeout"
    assert classify_check_result({"exit_code": None, "error_category": "environment_failure"}) == "environment_failure"
    assert classify_check_result({"exit_code": 2, "output": "SyntaxError"}) == "invalid_probe"
    assert classify_check_result({"exit_code": 0, "zero_tests": True}) == "parse_failure"
    assert not any("shell" in str(v) for v in approved.values())


def test_invalid_evidence_cannot_close_finding(tmp_path):
    repo = tmp_path / "repo"
    wt = tmp_path / "wt"
    (repo / "app").mkdir(parents=True)
    (wt / "app").mkdir(parents=True)
    (repo / "app/server.py").write_text("line1\nline2\n")
    (wt / "app/server.py").write_text("line1\nline2\n")
    contract = _contract()
    item = {"kind": "contract_clause", "ref": "F9#1"}
    ok, reason = validate_evidence_item(
        item, repo=repo, wt=wt, candidate_commit="sha", integration_sha="int",
        review_base="base", contract=contract, contract_fingerprint="fp", approved_results={},
    )
    assert ok is False and reason == "contract_clause_stale_contract"
    ok2, reason2 = validate_evidence_item(
        {"kind": "http_observation", "path": "app/server.py"}, repo=repo, wt=wt,
        candidate_commit="sha", integration_sha="int", review_base="base",
        contract=contract, contract_fingerprint="fp", approved_results={},
    )
    assert ok2 is False and reason2 == "unsupported_evidence_kind"
    ok3, reason3 = validate_evidence_item(
        {"kind": "candidate_span", "relative_path": "app/server.py", "start_line": 1,
         "end_line": 1, "excerpt_sha256": "bad", "candidate_commit": "sha"},
        repo=repo, wt=wt, candidate_commit="sha", integration_sha="int",
        review_base="base", contract=contract, contract_fingerprint="fp", approved_results={},
    )
    assert ok3 is False and reason3 == "candidate_span_hash_mismatch"


def test_recheck_zero_model_and_result_classes():
    card = _card()
    ledger = {"findings": [
        normalize_finding({"text": "x", "blocking": True, "contract_ref": "F9",
                           "approved_check_id": "T-04:acceptance:0",
                           "relative_path": "app/server.py", "expected": "400", "actual": "500"},
                          task_code="T-04", round_no=1,
                          contract_resolution={"status": "valid", "normalized_ref": "F9"}),
    ]}
    task = {"code": "T-04", "verified_review_results": []}
    calls = []
    def runner(cmd):
        calls.append(cmd)
        return {"exit_code": 1, "output": "assert 500 == 400"}
    out = recheck_findings(task, card, ledger, candidate_sha="sha", tree_hash="tree",
                           integration_sha="int", review_base="base",
                           contract_fingerprint="fp", runner=runner)
    assert len(calls) == 1 and out["short_circuit"] is True
    assert out["still_verified"] == [ledger["findings"][0]["finding_id"]]
    assert task["verified_review_results"][0]["result_class"] == "assertion_failure"
    # All-green acceptance tests alone do not prove this finding was covered.
    fresh = {"code": "T-04", "verified_review_results": []}
    uncovered = recheck_findings(fresh, card, ledger, candidate_sha="sha2", tree_hash="tree2",
                                 integration_sha="int", review_base="base",
                                 contract_fingerprint="fp",
                                 runner=lambda cmd: {"exit_code": 0, "output": "1 passed"})
    assert uncovered["resolved"] == [] and uncovered["not_covered"] == [ledger["findings"][0]["finding_id"]]
    # After the same approved check reproduced the defect, a targeted pass resolves it.
    out2 = recheck_findings(task, card, ledger, candidate_sha="sha2", tree_hash="tree2",
                            integration_sha="int", review_base="base",
                            contract_fingerprint="fp",
                            runner=lambda cmd: {"exit_code": 0, "output": "1 passed"})
    assert out2["resolved"] == [ledger["findings"][0]["finding_id"]]
    assert out2["results"][0]["result_class"] == "pass"


def test_t04_all_tests_green_does_not_close_non_object_json_defect():
    card = _card()
    finding = normalize_finding({
        "text": "合法 JSON 非对象返回 400 JSON；原 11 个测试全绿但未覆盖 []/null",
        "blocking": True, "contract_ref": "F9", "approved_check_id": "T-04:acceptance:0",
        "relative_path": "app/server.py", "expected": "400 JSON", "actual": "500 HTML",
    }, task_code="T-04", round_no=4,
        contract_resolution={"status": "valid", "normalized_ref": "F9"})
    ledger = {"findings": [finding]}
    task = {"code": "T-04", "verified_review_results": []}
    out = recheck_findings(task, card, ledger, candidate_sha="sha", tree_hash="tree",
                           integration_sha="int", review_base="base",
                           contract_fingerprint="fp",
                           runner=lambda cmd: {"exit_code": 0, "output": "11 passed in 0.14s"})
    assert out["resolved"] == []
    assert finding["finding_id"] in out["not_covered"]
    assert not any(item.get("result_class") == "pass" and item.get("targeted")
                   for item in task["verified_review_results"])


def test_disposition_rules():
    valid = {"status": "valid"}
    unrelated = {"status": "unrelated"}
    finding = {"blocking": True, "location": "app/server.py:1", "expected": "400", "actual": "500"}
    assert classify_disposition(finding, contract_resolution=valid, evidence_valid=False,
                                has_authorized_check=True) == "reproducible_violation"
    assert classify_disposition(finding, contract_resolution=valid, evidence_valid=True,
                                has_authorized_check=False) == "trusted_semantic_defect"
    assert classify_disposition(finding, contract_resolution=valid, evidence_valid=False,
                                has_authorized_check=False) == "needs_evidence"
    assert classify_disposition(finding, contract_resolution=unrelated, evidence_valid=True,
                                has_authorized_check=False) == "out_of_scope_or_pending"

from __future__ import annotations

from types import SimpleNamespace

from app.execution.task_contract import resolve_task_contract, validate_contract_ref
from app.schemas.common import CodeIssue, CoderDone, CodeReview
from app.workflow.rework.failure_context import normalize_review_verdict
from app.workflow.rework.review_findings import (
    merge_finding_updates,
    normalize_finding,
    normalize_ledger,
)


def _contract():
    spec = {
        "features": [
            {
                "code": "F9",
                "title": "books api",
                "acceptance": ["GET returns books", "legal non-object JSON returns 400"],
            },
            {
                "code": "F10",
                "title": "unrelated feature",
                "acceptance": ["unrelated behavior"],
            },
        ],
        "nonfunc": [{"code": "NF1", "title": "loopback", "acceptance": ["loopback only"]}],
    }
    design = {
        "decisions": [{"code": "D3", "title": "delete response", "decision": "200 JSON response"}],
        "modules": [{"code": "M1", "name": "API", "interfaces": ["C5"], "data": ["Book"]}],
        "interfaces": [
            {
                "code": "C5",
                "name": "HTTP API",
                "provider": "M1",
                "consumers": [],
                "inputs": ["request"],
                "outputs": ["response"],
                "errors": ["400", "404"],
            }
        ],
        "data": [
            {
                "name": "Book",
                "code": "Book",
                "fields": [{"name": "title", "type": "string"}],
                "constraints": ["invalid input must not change other data"],
            }
        ],
    }
    run = SimpleNamespace(artifacts={"spec": spec, "design": design, "plan": None}, tasks={})
    card = {
        "code": "T-04",
        "module": "M1",
        "sources": ["F9", "NF1", "C5", "D3", "Book"],
        "inputs": ["C1", "C5"],
        "title": "api",
        "kind": "impl",
        "description": "d",
        "write_set": ["app/server.py"],
    }
    return resolve_task_contract(run, card)


def test_contract_index_and_scope():
    contract = _contract()
    index = contract["contract_index"]
    assert "F9" in index and "C5" in index and "NF1" in index and "D3" in index
    assert index["NF1"]["applicability"] == "global"
    assert validate_contract_ref(contract, "F9#2")["status"] == "valid"
    assert validate_contract_ref(contract, "F9#2")["base_ref"] == "F9"
    assert validate_contract_ref(contract, "NF1")["status"] == "valid"
    assert validate_contract_ref(contract, "F99")["status"] == "unknown"
    assert validate_contract_ref(contract, "F10")["status"] == "unrelated"
    assert validate_contract_ref(contract, "F9#99")["status"] == "unknown"
    assert validate_contract_ref(contract, "data:Book")["status"] == "valid"
    # D1: HOST/PORT, /healthz and similar unstated requirements are not contract refs.
    assert validate_contract_ref(contract, "HOST_PORT")["status"] == "unknown"




def test_schema_roundtrip_and_legacy_defaults():
    legacy = CodeIssue.model_validate({
        "text": "错误响应必须是 JSON", "blocking": True, "contract_ref": "F9#5",
        "repro_command": "python -c 'print(1)'", "evidence_refs": ["file:log"],
    })
    assert legacy.contract_ref == "F9#5" and legacy.finding_id == ""
    alias = CodeIssue.model_validate({"text": "x", "requirement_ref": "F9#2"})
    assert alias.contract_ref == "F9#2" and alias.source_ref_alias == "F9#2"
    review = CodeReview.model_validate({
        "verdict": "fail", "issues": [{"text": "x", "blocking": True}],
        "finding_decisions": [{"finding_id": "RF-1", "action": "unresolved"}],
    })
    assert review.finding_decisions[0].finding_id == "RF-1"
    done = CoderDone.model_validate({"done": True, "issue_results": [
        {"finding_id": "RF-1", "resolution": "fixed", "summary": "done"}
    ]})
    assert done.issue_results[0].finding_id == "RF-1"


def test_identity_across_line_move_rename_and_ambiguity():
    first = normalize_finding(
        {"text": "500 html", "contract_ref": "F9#5", "relative_path": "app/server.py",
         "location": "app/server.py:10", "expected": "JSON", "actual": "HTML", "blocking": True},
        task_code="T-04", round_no=1,
    )
    moved = normalize_finding(
        {"text": "server returns html error", "contract_ref": "F9#5", "relative_path": "app/server.py",
         "location": "app/server.py:25", "expected": "JSON", "actual": "HTML", "blocking": True},
        task_code="T-04", round_no=2, existing=[first],
    )
    assert moved["finding_id"] == first["finding_id"]
    other = normalize_finding(
        {"text": "other", "contract_ref": "F9#5", "relative_path": "app/server.py",
         "location": "app/server.py:25", "expected": "400", "actual": "500", "blocking": True},
        task_code="T-04", round_no=2, existing=[first],
    )
    assert other["finding_id"] != first["finding_id"]
    assert other["possible_duplicate_of"] == first["finding_id"]


def test_ledger_dedup_reopen_and_legacy():
    empty = normalize_ledger({}, task_code="T-04")
    assert empty["findings"] == []
    corrupt = normalize_ledger({"findings": "bad"}, task_code="T-04")
    assert corrupt["corrupt"] is True
    legacy = normalize_ledger({}, task_code="T-04", legacy_issues=[{
        "text": "legacy issue", "contract_ref": "F9", "blocking": True,
    }], round_no=1)
    assert legacy["legacy"] is True and len(legacy["findings"]) == 1
    fid = legacy["findings"][0]["finding_id"]
    updated = merge_finding_updates(
        legacy, [{"finding_id": fid, "action": "reopen"}], round_no=2,
        candidate_commit="sha2", integration_sha="int", review_base="base",
        contract_fingerprint="cfp",
    )
    assert updated["findings"][0]["finding_id"] == fid
    assert updated["findings"][0]["status"] == "open"


def test_review_protocol_from_model_through_normalize_and_retry():
    contract = _contract()
    review = CodeReview.model_validate({
        "verdict": "fail",
        "issues": [{
            "text": "合法非对象 JSON 返回 500 HTML", "blocking": True,
            "contract_ref": "F9#2", "relative_path": "app/server.py",
            "location": "app/server.py:10", "expected": "400 JSON", "actual": "500 HTML",
            "evidence_items": [{"kind": "contract_clause", "ref": "F9#2"}],
        }],
    })
    normalized = normalize_review_verdict(review, review_context={
        "task_code": "T-04", "contract": contract, "round_no": 1,
        "candidate_commit": "sha", "integration_sha": "int", "review_base": "base",
        "task_context": {},
    })
    assert normalized["passed"] is False and normalized["verdict"] == "fail"
    assert normalized["issues"][0]["finding_id"].startswith("RF-")
    assert normalized["invalid_reason"]  # new issue must be answered by finding_decisions


def test_missing_or_duplicate_finding_decisions_fail_closed():
    contract = _contract()
    review = CodeReview.model_validate({
        "verdict": "pass", "issues": [],
        "finding_decisions": [{"finding_id": "RF-missing", "action": "resolved"}],
    })
    normalized = normalize_review_verdict(review, review_context={
        "task_code": "T-04", "contract": contract, "round_no": 1,
        "candidate_commit": "sha", "integration_sha": "int", "review_base": "base",
        "require_decisions": True,
    })
    assert normalized["passed"] is False

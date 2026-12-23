from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from types import SimpleNamespace

from app.execution.task_contract import model_visible_contract, resolve_task_contract
from app.schemas.docs import AcceptanceCheck, TaskCard
from app.workflow.rework.review_checks import recheck_findings, validate_evidence_item
from app.workflow.rework.review_findings import normalize_finding
from app.workflow.rework.review_gate import (
    legacy_bypass_forbidden,
    policy_enabled,
    policy_from_run,
)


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
        "spec": {"features": [
            {"code": "F9", "title": "api", "acceptance": ["non-object JSON 400"]},
            {"code": "F10", "title": "private unrelated", "acceptance": ["x"]},
        ], "nonfunc": []},
        "design": {"modules": [{"code": "M1", "name": "api"}], "interfaces": [], "data": []},
        "plan": None,
    }, tasks={})
    return resolve_task_contract(run, _card())


def test_model_visible_contract_keeps_full_facts_but_strips_internal_index():
    full = _contract()
    assert "contract_index" in full and len(full["contract_index"]) >= 2
    visible = model_visible_contract(full)
    assert "contract_index" not in visible
    assert visible["facts"] == full["facts"]
    assert visible["summary"] == full["summary"]
    assert visible["contract_refs"]
    assert "PRIVATE" not in str(visible.get("contract_refs"))
    # compact representation must be smaller than full contract with index
    import json
    assert len(json.dumps(visible, ensure_ascii=False, separators=(",", ":"))) < len(
        json.dumps(full, ensure_ascii=False, separators=(",", ":"))
    )


def test_recheck_consecutive_uncovered_green_never_becomes_resolved():
    card = _card()
    finding = normalize_finding({
        "text": "合法 JSON 非对象返回 400 JSON；原 11 个测试全绿但未覆盖 []/null",
        "blocking": True, "contract_ref": "F9", "approved_check_id": "T-04:acceptance:0",
        "relative_path": "app/server.py", "expected": "400 JSON", "actual": "500 HTML",
    }, task_code="T-04", round_no=4,
        contract_resolution={"status": "valid", "normalized_ref": "F9"})
    ledger = {"findings": [finding]}
    task = {"code": "T-04", "verified_review_results": []}
    def green(cmd):
        return {"exit_code": 0, "output": "11 passed in 0.14s"}
    for candidate in ("sha1", "sha2", "sha3"):
        out = recheck_findings(task, card, ledger, candidate_sha=candidate, tree_hash="tree",
                               integration_sha="int", review_base="base",
                               contract_fingerprint="fp", runner=green)
        assert out["resolved"] == []
        assert finding["finding_id"] in out["not_covered"]
    assert not any(r.get("result_class") == "pass" and r.get("targeted")
                   for r in task["verified_review_results"])


def test_recheck_parse_failure_env_probe_and_stale_prior_never_qualify():
    card = _card()
    finding = normalize_finding({
        "text": "non-object JSON 400", "blocking": True, "contract_ref": "F9",
        "approved_check_id": "T-04:acceptance:0", "relative_path": "app/server.py",
        "expected": "400", "actual": "500",
    }, task_code="T-04", round_no=1,
        contract_resolution={"status": "valid", "normalized_ref": "F9"})
    ledger = {"findings": [finding]}
    fid = finding["finding_id"]
    for prior in [
        {"finding_id": fid, "check_id": "T-04:acceptance:0", "result_class": "parse_failure", "targeted": False, "stale": False},
        {"finding_id": fid, "check_id": "T-04:acceptance:0", "result_class": "assertion_failure", "targeted": False, "stale": False},
        {"finding_id": fid, "check_id": "T-04:acceptance:0", "result_class": "assertion_failure", "targeted": True, "stale": True},
        {"finding_id": fid, "check_id": "T-04:acceptance:0", "result_class": "invalid_probe", "targeted": True, "stale": False},
    ]:
        task = {"code": "T-04", "verified_review_results": [prior]}
        out = recheck_findings(task, card, ledger, candidate_sha="sha2", tree_hash="tree",
                               integration_sha="int", review_base="base",
                               contract_fingerprint="fp",
                               runner=lambda cmd: {"exit_code": 0, "output": "11 passed"})
        assert out["resolved"] == []
    # Genuine targeted failure then green across candidates/restart is allowed.
    task = {"code": "T-04", "verified_review_results": []}
    red = recheck_findings(task, card, ledger, candidate_sha="sha1", tree_hash="t1",
                           integration_sha="int", review_base="base",
                           contract_fingerprint="fp",
                           runner=lambda cmd: {"exit_code": 1, "output": "assert 500 == 400"})
    assert red["still_verified"] == [fid]
    # simulate restart by round-tripping JSON-compatible task dict
    import json
    task = json.loads(json.dumps(task))
    green2 = recheck_findings(task, card, ledger, candidate_sha="sha2", tree_hash="t2",
                              integration_sha="int", review_base="base",
                              contract_fingerprint="fp",
                              runner=lambda cmd: {"exit_code": 0, "output": "11 passed"})
    assert green2["resolved"] == [fid]


def test_policy_missing_malformed_misbound_or_rollback_cannot_bypass_old_path():
    ledger_task = {"review_ledger": {"findings": [{"finding_id": "f1", "status": "open"}]}}
    old = SimpleNamespace(id="run-1", artifacts={}, tasks={})
    assert policy_from_run(old)["valid"] is True and policy_enabled(old) is False
    assert legacy_bypass_forbidden(old, {}) is False

    missing_open = SimpleNamespace(id="run-1", artifacts={}, tasks={"T-04": ledger_task})
    assert policy_from_run(missing_open)["valid"] is False
    assert policy_enabled(missing_open) is True
    assert legacy_bypass_forbidden(missing_open, ledger_task) is True

    for bad in ["bad", [], {}, {"schema": 1, "enabled": True, "policy_version": "wrong", "bound_run_id": "run-1"},
                {"schema": 1, "enabled": True, "policy_version": "review-repair-v1", "bound_run_id": "other"}]:
        run = SimpleNamespace(id="run-1", artifacts={"review_repair_policy": bad}, tasks={"T-04": ledger_task})
        assert policy_from_run(run)["valid"] is False
        assert policy_enabled(run) is True
        assert legacy_bypass_forbidden(run, ledger_task) is True

    rolled_back = SimpleNamespace(id="run-1", artifacts={"review_repair_policy": {
        "schema": 1, "enabled": False, "ever_enabled": True,
        "policy_version": "review-repair-v1", "bound_run_id": "run-1",
    }}, tasks={"T-04": ledger_task})
    assert policy_from_run(rolled_back)["valid"] is True
    assert legacy_bypass_forbidden(rolled_back, ledger_task) is True


def _git(repo: Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(repo), *args], text=True, capture_output=True)
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def _repo(tmp_path: Path):
    repo = tmp_path / "repo"
    wt = tmp_path / "wt"
    repo.mkdir()
    wt.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@local")
    _git(repo, "config", "user.name", "T")
    (wt / "app").mkdir()
    (wt / "app/server.py").write_text("line1\nline2\n")
    _git(wt, "init", "-q")
    _git(wt, "config", "user.email", "t@local")
    _git(wt, "config", "user.name", "T")
    _git(wt, "add", ".")
    _git(wt, "commit", "-qm", "one")
    base = _git(wt, "rev-parse", "HEAD")
    (wt / "app/server.py").write_text("line1\nchanged\n")
    _git(wt, "add", ".")
    _git(wt, "commit", "-qm", "two")
    cand = _git(wt, "rev-parse", "HEAD")
    # dummy repo path must contain git metadata? validator uses wt/repo; point same
    return wt, base, cand


def test_evidence_requires_real_candidate_binding_and_actual_platform_results(tmp_path):
    wt, base, cand = _repo(tmp_path)
    contract = _contract()
    fp = hashlib.sha256(b"cfp").hexdigest()
    span = {"kind": "candidate_span", "relative_path": "app/server.py", "start_line": 2,
            "end_line": 2, "excerpt_sha256": hashlib.sha256(b"changed").hexdigest(),
            "candidate_commit": cand}
    ok, reason = validate_evidence_item(span, repo=wt, wt=wt, candidate_commit=cand,
                                        integration_sha="int", review_base=base,
                                        contract=contract, contract_fingerprint=fp,
                                        approved_results={}, actual_results=[])
    assert ok is True
    bad_missing = {**span, "candidate_commit": ""}
    assert validate_evidence_item(bad_missing, repo=wt, wt=wt, candidate_commit=cand,
                                  integration_sha="int", review_base=base,
                                  contract=contract, contract_fingerprint=fp,
                                  approved_results={}, actual_results=[])[0] is False
    bad_other = {**span, "candidate_commit": "other"}
    assert validate_evidence_item(bad_other, repo=wt, wt=wt, candidate_commit=cand,
                                  integration_sha="int", review_base=base,
                                  contract=contract, contract_fingerprint=fp,
                                  approved_results={}, actual_results=[])[0] is False
    # command_result must match an actual platform execution, not just approved list.
    card = _card()
    from app.workflow.rework.review_checks import authorized_acceptance_checks
    approved = authorized_acceptance_checks(card)
    chk = approved["T-04:acceptance:0"]
    cmd_ev = {"kind": "command_result", "check_id": "T-04:acceptance:0",
              "check_digest": chk["check_digest"], "candidate_commit": cand,
              "contract_fingerprint": fp, "result_id": "r1", "result_class": "pass"}
    assert validate_evidence_item(cmd_ev, repo=wt, wt=wt, candidate_commit=cand,
                                  integration_sha="int", review_base=base,
                                  contract=contract, contract_fingerprint=fp,
                                  approved_results=approved, actual_results=[])[0] is False
    actual = [{"cmd": chk["cmd"], "exit_code": 0, "output": "11 passed",
               "result_id": "r1", "result_class": "pass"}]
    assert validate_evidence_item(cmd_ev, repo=wt, wt=wt, candidate_commit=cand,
                                  integration_sha="int", review_base=base,
                                  contract=contract, contract_fingerprint=fp,
                                  approved_results=approved, actual_results=actual)[0] is True

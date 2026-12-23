from __future__ import annotations

import asyncio
import json
from pathlib import Path

from app.agents.coder_progress import CoderProgress
from app.agents.runtime import (
    RoleRegistry,
    call_agent,
    is_completion_payload,
    run_tool_agent,
)
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.settings import load_models, load_roles
from app.tools.taskset import TaskToolset
from app.workflow.rework.review_findings import format_review_worklist, normalize_ledger
from app.workflow.rework.review_gate import pre_review_gate, validate_coder_issue_results


def _repair_ledger():
    return normalize_ledger({}, task_code="T-04", legacy_issues=[
        {"text": "non-object JSON do_POST 500", "blocking": True, "kind": "缺陷"},
        {"text": "non-object JSON do_PATCH 500", "blocking": True, "kind": "缺陷"},
        {"text": "non-blocking advice", "blocking": False, "kind": "缺陷"},
    ], round_no=4)


def test_worklist_preserves_legacy_fields_unknown_and_blocking_order():
    ledger = _repair_ledger()
    items = format_review_worklist(ledger)
    assert len(items) == 3
    assert [i["blocking"] for i in items] == [True, True, False]
    for item in items[:2]:
        assert item["blocking"] is True
        assert item["contract_ref"] == "未知"
        assert item["location"] == "未知"
        assert item["expected"] == "未知"
        assert item["actual"] == "未知"
        assert item["verification_status"] in {"unverified", "needs_evidence"}
    assert all(i["text"] for i in items)


def test_coder_progress_declaration_accepts_issue_results_and_repair_not_forced_closed(tmp_path):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "src/a.txt").write_text("abcdef\n")
    toolset = TaskToolset(root, ["src"], whitelist=["pytest"], timeout=5, env_allow=["PATH"], truncate=1200)
    card = {
        "acceptance": [{"cmd": ["pytest", "-q"]}],
        "outputs": ["src/a.txt"],
    }
    finding_ids = [item["finding_id"] for item in _repair_ledger()["findings"]]
    progress = CoderProgress(toolset, card, None, review_finding_ids=finding_ids)
    # Repeated observations of the same state must not force closing in repair mode
    # while unresolved findings exist; hint keeps tools available until hard end.
    for _ in range(3):
        progress.observe(1, "list_dir", {"path": "src"}, {"entries": ["a.txt"]}, None)
    hint, closing = progress.prompt(1, remaining=20)
    assert closing is False
    payload = {"done": True, "summary": "all items addressed", "files": ["src/a.txt"],
               "issue_results": [{"finding_id": fid, "resolution": "fixed", "summary": "x"} for fid in finding_ids]}
    assert progress.declaration(payload) == payload
    assert is_completion_payload({"CoderDone": payload}) or is_completion_payload(payload)
    # Missing issue_results in repair mode is blocked with explicit reason, not silently accepted.
    blocked = progress.declaration({"done": True, "summary": "done", "files": ["src/a.txt"]})
    assert blocked["done"] is False and blocked.get("closeout_blocked") is True


def test_coder_progress_distinguishes_offsets_content_and_alternating_repeats(tmp_path):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "src/a.txt").write_text("a" * 100)
    toolset = TaskToolset(root, ["src"], whitelist=["pytest"], timeout=5, env_allow=["PATH"], truncate=1200)
    card = {"acceptance": [{"cmd": ["pytest", "-q"]}], "outputs": ["src/a.txt"]}
    progress = CoderProgress(toolset, card, None)
    progress.refresh(0)
    r1 = {"content": "a" * 10}
    r2 = {"content": "a" * 20}
    progress.observe(1, "read_file", {"path": "src/a.txt", "offset": 0}, r1, None)
    progress.observe(2, "read_file", {"path": "src/a.txt", "offset": 10}, r2, None)
    assert progress.repeats == 0
    progress.observe(3, "read_file", {"path": "src/a.txt", "offset": 0}, r1, None)
    progress.observe(4, "read_file", {"path": "src/a.txt", "offset": 10}, r2, None)
    assert progress.repeats >= 1  # alternating duplicates are visible
    # content change must produce a new observation fingerprint
    old = progress.repeats
    (root / "src/a.txt").write_text("b" * 100)
    progress.refresh(5)
    progress.observe(6, "read_file", {"path": "src/a.txt", "offset": 0}, {"content": "b" * 10}, None)
    assert progress.repeats == 0


def test_coder_issue_results_validation_missing_duplicate_unknown_invalid_partial():
    ledger = _repair_ledger()
    ids = [item["finding_id"] for item in ledger["findings"]]
    good = [{"finding_id": fid, "resolution": "fixed", "summary": "ok"} for fid in ids]
    assert validate_coder_issue_results(good, ledger)["ok"] is True
    bad_cases = [
        good[:-1],
        good + [{"finding_id": ids[0], "resolution": "fixed", "summary": "dup"}],
        good + [{"finding_id": "UNKNOWN", "resolution": "fixed", "summary": "x"}],
        [{"finding_id": ids[0], "resolution": "bogus", "summary": "x"}] + good[1:],
        [{"finding_id": ids[0], "resolution": "fixed", "summary": ""}] + good[1:],
    ]
    for case in bad_cases:
        result = validate_coder_issue_results(case, ledger)
        assert result["ok"] is False and (result["missing"] or result["invalid"])


def test_pre_review_gate_no_progress_and_only_valid_new_evidence_reaches_reviewer():
    ledger = _repair_ledger()
    ids = [item["finding_id"] for item in ledger["findings"]]
    results = [{"finding_id": fid, "resolution": "fixed", "summary": "ok", "evidence_refs": ["old-log"]} for fid in ids]
    out = pre_review_gate({}, object(), ledger, results, candidate_sha="sha2", changed=False,
                          last_reviewed_commit="sha1", new_evidence=False)
    assert out["action"] == "short_circuit_fail"
    assert out["reason"] in {"no_progress", "incomplete_repair"}
    # Nonempty evidence_refs alone is not valid new evidence.
    out_refs = pre_review_gate({}, object(), ledger, results, candidate_sha="sha2", changed=False,
                               last_reviewed_commit="sha1", new_evidence=False)
    assert out_refs["action"] == "short_circuit_fail"
    # Missing results fail with explicit reason even if progress/new evidence exists.
    out_missing = pre_review_gate({}, object(), ledger, results[:-1], candidate_sha="sha2", changed=True,
                                  last_reviewed_commit="sha1", new_evidence=False)
    assert out_missing["action"] == "short_circuit_fail"
    assert out_missing["reason"] == "incomplete_repair"
    # Valid structured new evidence allows zero-code-change defense to reach independent reviewer.
    out_defense = pre_review_gate({}, object(), ledger, results, candidate_sha="sha2", changed=False,
                                  last_reviewed_commit="sha1", new_evidence=True)
    assert out_defense["action"] == "await_reviewer"


def test_reviewer_call_diagnostics_sanitized_retains_first_error():
    options = {"coder": {"model": "x"}, "code_reviewer": {"model": "x"}}
    # Build minimal role registry via settings and scripted provider.
    registry = RoleRegistry(load_roles())
    provider = ScriptedProvider([
        "not json at all",
        {"verdict": "missing required structure"},
        {"verdict": "pass", "issues": [], "summary": "ok"},
    ])
    gateway = Gateway(load_models(), provider)
    sink: list[dict] = []
    try:
        asyncio.run(call_agent(
            "code_reviewer", {"task_card": {}, "task_contract": {}, "interfaces": [], "diff": "", "command_output": "", "test_results": {}},
            registry=registry, gateway=gateway, diagnostics_sink=sink,
        ))
    except Exception as exc:
        assert exc.__class__.__name__ == "AgentOutputError"
    assert len(sink) == 2
    assert sink[0]["stage"] == "json_parse"
    assert sink[1]["stage"] == "structure_validation"
    assert "not json at all" not in json.dumps(sink, ensure_ascii=False).lower()
    # two invalid responses retain first exception diagnostics
    bad = ScriptedProvider([{"text": "{bad"}, {"text": "{still bad"}])
    gateway2 = Gateway(load_models(), bad)
    sink2: list[dict] = []
    try:
        asyncio.run(call_agent(
            "code_reviewer", {"task_card": {}, "task_contract": {}, "interfaces": [], "diff": "", "command_output": "", "test_results": {}},
            registry=registry, gateway=gateway2, diagnostics_sink=sink2,
        ))
    except Exception as exc:
        assert exc.__class__.__name__ == "AgentOutputError"
    assert len(sink2) == 2 and sink2[0].get("first_exception")
    assert "{bad" not in json.dumps(sink2, ensure_ascii=False).lower()
    assert sink2[0].get("stage") == "structure_validation"
    assert sink2[0]["first_exception"]["type"] == "ValidationError"
    # A valid first attempt is recorded as ok too.
    sink3: list[dict] = []
    ok_provider = ScriptedProvider([{"verdict": "pass", "issues": [], "summary": "ok"}])
    ok_result = asyncio.run(call_agent(
        "code_reviewer", {"task_card": {}, "task_contract": {}, "interfaces": [], "diff": "", "command_output": "", "test_results": {}},
        registry=registry, gateway=Gateway(load_models(), ok_provider), diagnostics_sink=sink3,
    ))
    assert ok_result.verdict == "pass" and sink3[0]["stage"] == "ok"


def test_review_progress_and_structured_new_evidence_rules(tmp_path):
    import hashlib, subprocess
    from app.workflow.rework.review_checks import has_new_evidence
    from app.workflow.rework.review_gate import review_progress
    from app.workflow.rework.review_findings import normalize_finding

    repo = tmp_path / "r"
    repo.mkdir()
    def git(*args):
        out = subprocess.run(["git", "-C", str(repo), *args], text=True, capture_output=True)
        assert out.returncode == 0, out.stderr
        return out.stdout.strip()
    git("init", "-q")
    git("config", "user.email", "t@local"); git("config", "user.name", "T")
    (repo / "a.txt").write_text("one\n")
    git("add", "."); git("commit", "-qm", "c1")
    c1 = git("rev-parse", "HEAD")
    (repo / "a.txt").write_text("two\n")
    git("add", "."); git("commit", "-qm", "c2")
    c2 = git("rev-parse", "HEAD")
    # first review preserves cumulative scope; incremental compares content/sha
    assert review_progress(repo, candidate_sha=c2, last_reviewed_commit="", cumulative_names=["a.txt"])["mode"] == "first_review"
    p_same = review_progress(repo, candidate_sha=c1, last_reviewed_commit=c1, cumulative_names=["a.txt"])
    assert p_same["changed"] is False and p_same["mode"] == "incremental"
    p_change = review_progress(repo, candidate_sha=c2, last_reviewed_commit=c1, cumulative_names=["a.txt"])
    assert p_change["changed"] is True and p_change["progress_names"] == ["a.txt"]
    p_bad = review_progress(repo, candidate_sha=c2, last_reviewed_commit="not-a-commit", cumulative_names=["a.txt"])
    assert p_bad["baseline_valid"] is False and p_bad["mode"] == "invalid_baseline"
    # new evidence: refs/old/forged/contract-only are not enough; real candidate_span is
    contract = {"contract_index": {"F1": {"applicability": "task", "fingerprint": "x"}}}
    fp = hashlib.sha256(b"cfp").hexdigest()
    ledger = {"findings": [normalize_finding({"text": "x", "blocking": True, "contract_ref": "F1"}, task_code="T-01", round_no=1)]}
    common = dict(repo=repo, wt=repo, candidate_commit=c2, integration_sha=c1, review_base=c1,
                  contract=contract, contract_fingerprint=fp, approved_results={}, actual_results=[])
    def res(extra):
        return [{"finding_id": "f", "resolution": "fixed", "summary": "x", **extra}]
    assert has_new_evidence(res({"evidence_refs": ["old-log"]}), ledger, **common) is False
    assert has_new_evidence(res({"evidence_items": [{"kind": "contract_clause", "ref": "F1", "contract_fingerprint": fp}]}), ledger, **common) is False
    bad_span = {"kind": "candidate_span", "relative_path": "a.txt", "start_line": 1, "end_line": 1,
                "excerpt_sha256": "bad", "candidate_commit": c2}
    assert has_new_evidence(res({"evidence_items": [bad_span]}), ledger, **common) is False
    good_span = {"kind": "candidate_span", "relative_path": "a.txt", "start_line": 1, "end_line": 1,
                 "excerpt_sha256": hashlib.sha256(b"two").hexdigest(), "candidate_commit": c2}
    assert has_new_evidence(res({"evidence_items": [good_span]}), ledger, **common) is True
    ledger["findings"][0]["evidence_items"] = [good_span]
    assert has_new_evidence(res({"evidence_items": [good_span]}), ledger, **common) is False


def test_has_new_evidence_requires_valid_structured_new_evidence(tmp_path):
    import hashlib
    from app.workflow.rework.review_checks import has_new_evidence
    from app.workflow.rework.review_findings import normalize_finding

    wt = tmp_path / "wt"
    (wt / "app").mkdir(parents=True)
    (wt / "app/server.py").write_text("line1\nfixed\n")
    contract = {"contract_index": {"F9": {"ref": "F9", "applicability": "task", "fingerprint": "x"}}}
    finding = normalize_finding({"text": "x", "blocking": True, "contract_ref": "F9",
                                 "relative_path": "app/server.py", "expected": "400", "actual": "500"},
                                task_code="T-04", round_no=1,
                                contract_resolution={"status": "valid", "normalized_ref": "F9"})
    ledger = {"findings": [finding]}
    fid = finding["finding_id"]
    assert has_new_evidence([{"finding_id": fid, "evidence_refs": ["old-log"]}], ledger,
                            repo=wt, wt=wt, candidate_commit="sha", integration_sha="int",
                            review_base="base", contract=contract, contract_fingerprint="fp",
                            approved_results={}, actual_results=[]) is False
    forged = [{"finding_id": fid, "evidence_items": [{"kind": "candidate_span", "relative_path": "app/server.py",
               "start_line": 2, "end_line": 2, "excerpt_sha256": "bad", "candidate_commit": "sha"}]}]
    assert has_new_evidence(forged, ledger, repo=wt, wt=wt, candidate_commit="sha",
                            integration_sha="int", review_base="base", contract=contract,
                            contract_fingerprint="fp", approved_results={}, actual_results=[]) is False
    valid = [{"finding_id": fid, "evidence_items": [{"kind": "candidate_span", "relative_path": "app/server.py",
              "start_line": 2, "end_line": 2,
              "excerpt_sha256": hashlib.sha256(b"fixed").hexdigest(), "candidate_commit": "sha"}]}]
    assert has_new_evidence(valid, ledger, repo=wt, wt=wt, candidate_commit="sha",
                            integration_sha="int", review_base="base", contract=contract,
                            contract_fingerprint="fp", approved_results={}, actual_results=[]) is True


def test_coder_prompt_contains_itemized_in_place_requirement_and_11_items():
    from app.settings import ROOT
    ledger = normalize_ledger({}, task_code="T-04", legacy_issues=[
        {"text": f"legacy finding {i}", "blocking": i < 8, "kind": "缺陷"} for i in range(11)
    ], round_no=4)
    worklist = format_review_worklist(ledger)
    assert len(worklist) == 11
    assert [i["blocking"] for i in worklist] == [True] * 8 + [False] * 3
    prompt = (ROOT / "prompts/execute/coder.md").read_text(encoding="utf-8")
    assert "原地逐项修复" in prompt and "issue_results" in prompt and "review_worklist" in prompt
    from app.agents.runtime import RoleRegistry, render_prompt
    role = RoleRegistry(load_roles()).get("coder")
    rendered = render_prompt(role, {"task_card": {}, "task_contract": {}, "review_worklist": worklist})
    user = rendered[1]["content"]
    assert user.count("finding_id") >= 11 and "原地逐项修复" in prompt

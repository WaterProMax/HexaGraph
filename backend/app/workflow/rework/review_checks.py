"""Platform-owned evidence validation and zero-model finding checks (Round 11A).

Model text is never executed.  Only approved task-card acceptance commands may
be rerun through the runtime's isolated command runner.  Portions adapted from
Olympus4SWE B3 review verification (MIT, Copyright (c) 2026 Yanxiang Zhang,
commit c955bf3943dec69715e7fedecdeadfb712c2252e).
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.execution.task_contract import validate_contract_ref
from app.workflow.rework.failure_context import approved_check_binding

CHECK_RESULT_CLASSES = {
    "assertion_failure",
    "pass",
    "environment_failure",
    "timeout",
    "invalid_probe",
    "parse_failure",
}


def _sha256(value: str) -> str:
    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def _inside(root: Path, rel: str) -> Path | None:
    try:
        target = (root / rel).resolve()
        root_resolved = root.resolve()
        target.relative_to(root_resolved)
        return target
    except Exception:
        return None


def classify_check_result(result: dict[str, Any], *, judged: dict[str, Any] | None = None) -> str:
    if not isinstance(result, dict) or not result:
        return "parse_failure"
    text = str(result.get("output") or "")
    if result.get("zero_tests") or result.get("all_skipped") or (judged or {}).get("zero_tests") or (judged or {}).get("all_skipped"):
        return "parse_failure"
    if result.get("timeout"):
        return "timeout"
    if result.get("error_category") in {"command_unavailable", "environment_failure"}:
        return "environment_failure"
    if result.get("denied"):
        return "invalid_probe"
    exit_code = result.get("exit_code")
    if exit_code is None:
        return "parse_failure"
    try:
        code = int(exit_code)
    except (TypeError, ValueError):
        return "parse_failure"
    if code == 0:
        return "pass"
    if code == 2 and ("syntax error" in text.lower() or "syntaxerror" in text.lower()):
        return "invalid_probe"
    if result.get("error_category") == "invalid_probe":
        return "invalid_probe"
    # Non-zero exit with concrete assertion/test failure is reproducible.
    return "assertion_failure"


def authorized_acceptance_checks(card: Any) -> dict[str, dict[str, Any]]:
    """Return only platform-approved acceptance checks bound to this card."""
    code = str(getattr(card, "code", "") or (card.get("code") if isinstance(card, dict) else "") or "")
    acceptance = list(getattr(card, "acceptance", None) or (card.get("acceptance") if isinstance(card, dict) else []) or [])
    result: dict[str, dict[str, Any]] = {}
    for index, check in enumerate(acceptance):
        cmd = list(getattr(check, "cmd", None) or (check.get("cmd") if isinstance(check, dict) else []) or [])
        check_id = f"{code}:acceptance:{index}"
        binding = {
            "check_id": check_id,
            "index": index,
            "cmd": cmd,
            "pass_criteria": str(getattr(check, "pass_criteria", "") or (check.get("pass_criteria") if isinstance(check, dict) else "") or ""),
            "from_criterion": str(getattr(check, "from_criterion", "") or (check.get("from_criterion") if isinstance(check, dict) else "") or ""),
        }
        result[check_id] = {**binding, "check_digest": _digest(binding)}
    return result



def has_new_evidence(
    coder_results: list[dict[str, Any]],
    ledger: dict[str, Any],
    *,
    repo: Path,
    wt: Path | None,
    candidate_commit: str,
    integration_sha: str,
    review_base: str,
    contract: dict[str, Any],
    contract_fingerprint: str,
    approved_results: dict[str, dict[str, Any]] | None = None,
    actual_results: list[dict[str, Any]] | None = None,
) -> bool:
    """Only platform-validated structured evidence not already in ledger counts."""
    existing = set()
    for finding in ledger.get("findings") or []:
        if not isinstance(finding, dict):
            continue
        for ev in finding.get("evidence_items") or []:
            existing.add(json.dumps(ev, ensure_ascii=False, sort_keys=True, default=str))
    for raw in coder_results or []:
        if not isinstance(raw, dict):
            continue
        for ev in raw.get("evidence_items") or []:
            data = ev.model_dump(mode="json") if hasattr(ev, "model_dump") else dict(ev or {})
            if str(data.get("kind") or "") == "contract_clause":
                continue
            if json.dumps(data, ensure_ascii=False, sort_keys=True, default=str) in existing:
                continue
            ok, _ = validate_evidence_item(
                data, repo=repo, wt=wt, candidate_commit=candidate_commit,
                integration_sha=integration_sha, review_base=review_base,
                contract=contract, contract_fingerprint=contract_fingerprint,
                approved_results=approved_results, actual_results=actual_results,
            )
            if ok:
                return True
    return False

def _actual_diff_hunks(repo: Path, base: str, candidate: str, rel: str) -> list[dict[str, Any]]:
    if not base or not candidate or not rel:
        return []
    proc = subprocess.run(
        ["git", "-C", str(repo), "diff", "--no-ext-diff", "--unified=0", base, candidate, "--", rel],
        text=True, capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        return []
    hunks: list[dict[str, Any]] = []
    current: list[str] = []
    header: tuple[int, int, int, int] | None = None
    for line in proc.stdout.splitlines():
        if line.startswith("@@ "):
            if current and header:
                hunks.append(_hunk_record(header, current))
            current = [line]
            import re
            match = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
            if match:
                old_start = int(match.group(1))
                old_count = int(match.group(2) or 1)
                new_start = int(match.group(3))
                new_count = int(match.group(4) or 1)
                header = (old_start, old_start + max(old_count, 1) - 1, new_start, new_start + max(new_count, 1) - 1)
            else:
                header = None
        elif current:
            current.append(line)
    if current and header:
        hunks.append(_hunk_record(header, current))
    return hunks


def _hunk_record(header: tuple[int, int, int, int], lines: list[str]) -> dict[str, Any]:
    return {
        "old_start": header[0], "old_end": header[1],
        "new_start": header[2], "new_end": header[3],
        "text": "\n".join(lines),
    }

def validate_evidence_item(
    item: Any,
    *,
    repo: Path,
    wt: Path | None = None,
    candidate_commit: str,
    integration_sha: str,
    review_base: str,
    contract: dict[str, Any],
    contract_fingerprint: str,
    approved_results: dict[str, dict[str, Any]] | None = None,
    actual_results: list[dict[str, Any]] | None = None,
) -> tuple[bool, str]:
    data = item.model_dump(mode="json") if hasattr(item, "model_dump") else dict(item or {})
    kind = str(data.get("kind") or "")
    if kind == "http_observation":
        return False, "unsupported_evidence_kind"
    if kind == "candidate_span":
        rel = str(data.get("relative_path") or data.get("path") or "")
        root = wt or repo
        target = _inside(root, rel)
        if target is None or not target.is_file():
            return False, "candidate_span_missing_file"
        if not str(data.get("candidate_commit") or ""):
            return False, "candidate_span_missing_candidate"
        if candidate_commit and str(data.get("candidate_commit") or "") != candidate_commit:
            return False, "candidate_span_stale_candidate"
        try:
            lines = target.read_text(encoding="utf-8").splitlines()
        except Exception:
            return False, "candidate_span_unreadable"
        start = int(data.get("start_line") or 0)
        end = int(data.get("end_line") or start)
        if start < 1 or end < start or end > len(lines):
            return False, "candidate_span_range_invalid"
        excerpt = "\n".join(lines[start - 1:end])
        expected_hash = str(data.get("excerpt_sha256") or "")
        if expected_hash and _sha256(excerpt) != expected_hash:
            return False, "candidate_span_hash_mismatch"
        if not expected_hash and str(data.get("excerpt") or "") and str(data["excerpt"]) not in excerpt:
            return False, "candidate_span_excerpt_mismatch"
        if not expected_hash and not str(data.get("excerpt") or ""):
            return False, "candidate_span_missing_excerpt_hash"
        return True, ""
    if kind == "diff_hunk":
        rel = str(data.get("relative_path") or data.get("path") or "")
        root = _inside(repo, rel)
        if root is None:
            return False, "diff_hunk_path_invalid"
        if candidate_commit and str(data.get("candidate_commit") or "") != candidate_commit:
            return False, "diff_hunk_stale_candidate"
        if review_base and str(data.get("base_commit") or "") != review_base:
            return False, "diff_hunk_stale_base"
        hunk_sha = str(data.get("hunk_sha256") or "")
        if not hunk_sha:
            return False, "diff_hunk_missing_hash"
        if str(data.get("integration_sha") or "") and integration_sha and str(data["integration_sha"]) != integration_sha:
            return False, "diff_hunk_stale_integration"
        actual = _actual_diff_hunks(repo, review_base, candidate_commit, rel)
        if not actual:
            return False, "diff_hunk_no_actual_diff"
        wanted_old_start = int(data.get("old_start") or 0)
        wanted_old_end = int(data.get("old_end") or wanted_old_start)
        wanted_new_start = int(data.get("new_start") or 0)
        wanted_new_end = int(data.get("new_end") or wanted_new_start)
        for hunk in actual:
            ranges_ok = (
                wanted_old_start == hunk["old_start"] and wanted_old_end == hunk["old_end"]
                and wanted_new_start == hunk["new_start"] and wanted_new_end == hunk["new_end"]
            )
            if ranges_ok and hashlib.sha256(hunk["text"].encode("utf-8")).hexdigest() == hunk_sha:
                return True, ""
        return False, "diff_hunk_mismatch_actual_diff"
    if kind == "command_result":
        check_id = str(data.get("check_id") or "")
        approved = (approved_results or {}).get(check_id)
        if approved is None:
            return False, "command_result_not_authorized"
        if str(data.get("result_class") or "") not in CHECK_RESULT_CLASSES:
            return False, "command_result_invalid_class"
        if not str(data.get("candidate_commit") or "") or str(data.get("candidate_commit") or "") != candidate_commit:
            return False, "command_result_stale_candidate"
        if str(data.get("contract_fingerprint") or "") and contract_fingerprint and str(data["contract_fingerprint"]) != contract_fingerprint:
            return False, "command_result_stale_contract"
        result_id = str(data.get("result_id") or "")
        if not result_id:
            return False, "command_result_missing_result_id"
        if not str(data.get("check_digest") or "") or str(data.get("check_digest") or "") != str(approved.get("check_digest") or ""):
            return False, "command_result_wrong_check_digest"
        matched = None
        for actual in actual_results or []:
            if not isinstance(actual, dict):
                continue
            if list(actual.get("cmd") or []) != list(approved.get("cmd") or []):
                continue
            actual_class = str(actual.get("result_class") or classify_check_result(actual))
            if actual_class != str(data.get("result_class") or ""):
                continue
            actual_id = str(actual.get("result_id") or "")
            derived = hashlib.sha256(json.dumps({
                "check_id": check_id, "candidate": candidate_commit,
                "exit_code": actual.get("exit_code"), "output": str(actual.get("output") or ""),
            }, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
            if result_id not in {actual_id, derived, check_id}:
                continue
            if str(data.get("output_sha256") or "") and str(data["output_sha256"]) != hashlib.sha256(str(actual.get("output") or "").encode()).hexdigest():
                continue
            matched = actual
            break
        if matched is None:
            return False, "command_result_not_actual_platform_execution"
        return True, ""
    if kind == "contract_clause":
        ref = str(data.get("ref") or "")
        resolution = validate_contract_ref(contract, ref)
        if resolution.get("status") != "valid":
            return False, f"contract_clause_{resolution.get('status') or 'unknown'}"
        if contract_fingerprint and str(data.get("contract_fingerprint") or "") != contract_fingerprint:
            return False, "contract_clause_stale_contract"
        entry = resolution.get("entry") or {}
        if str(data.get("contract_fingerprint") or "") and entry.get("fingerprint") and str(entry.get("fingerprint")) != contract_fingerprint:
            pass
        return True, ""
    return False, "unsupported_evidence_kind"


def classify_disposition(
    finding: dict[str, Any],
    *,
    contract_resolution: dict[str, Any],
    evidence_valid: bool,
    has_authorized_check: bool,
    has_candidate_change: bool = False,
) -> str:
    status = contract_resolution.get("status")
    if status == "unrelated":
        return "out_of_scope_or_pending"
    if status != "valid":
        return "needs_evidence"
    if not finding.get("blocking", False):
        return "non_blocking_advice"
    if has_authorized_check:
        return "reproducible_violation"
    if evidence_valid and (finding.get("location") or finding.get("relative_path")) and finding.get("expected") and finding.get("actual"):
        return "trusted_semantic_defect"
    return "needs_evidence"


def result_fingerprint(
    task_code: str,
    finding_id: str,
    check_id: str,
    check_digest: str,
    candidate_commit: str,
    tree_hash: str,
    integration_sha: str,
    review_base: str,
    contract_fingerprint: str,
    path: str,
) -> str:
    return _digest({
        "task": task_code, "finding": finding_id, "check": check_id,
        "check_digest": check_digest, "candidate": candidate_commit,
        "tree": tree_hash, "integration": integration_sha, "base": review_base,
        "contract": contract_fingerprint, "path": path,
    })


def _record_for(
    task: dict[str, Any], finding: dict[str, Any], binding: dict[str, Any], *,
    result_class: str, candidate_commit: str, tree_hash: str, integration_sha: str,
    review_base: str, contract_fingerprint: str, exit_code: int | None, output: str,
    result_id: str = "",
) -> dict[str, Any]:
    fp = result_fingerprint(
        str(task.get("code") or ""), str(finding.get("finding_id") or ""),
        str(binding.get("check_id") or ""), str(binding.get("check_digest") or ""),
        candidate_commit, tree_hash, integration_sha, review_base,
        contract_fingerprint, str(finding.get("relative_path") or ""),
    )
    return {
        "verification_id": "RV-" + fp[:16],
        "finding_id": str(finding.get("finding_id") or ""),
        "task_code": str(task.get("code") or ""),
        "check_id": str(binding.get("check_id") or ""),
        "check_digest": str(binding.get("check_digest") or ""),
        "candidate_commit": candidate_commit,
        "tree_hash": tree_hash,
        "integration_sha": integration_sha,
        "review_base": review_base,
        "contract_fingerprint": contract_fingerprint,
        "path": str(finding.get("relative_path") or ""),
        "result_class": result_class,
        "targeted": False,
        "stale": False,
        "fingerprint": fp,
        "exit_code": exit_code,
        "output_excerpt": str(output or "")[-1200:],
        "result_id": result_id,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }


def persist_review_verification(task: dict[str, Any], record: dict[str, Any]) -> None:
    active = [
        item for item in list(task.get("verified_review_results") or [])
        if isinstance(item, dict) and item.get("verification_id") != record.get("verification_id")
    ]
    active.append(record)
    task["verified_review_results"] = active[-30:]
    history = list(task.get("verified_review_history") or [])
    history.append({
        "verification_id": record.get("verification_id"),
        "finding_id": record.get("finding_id"),
        "check_id": record.get("check_id"),
        "check_digest": record.get("check_digest"),
        "result_class": record.get("result_class"),
        "targeted": bool(record.get("targeted")),
        "candidate_commit": record.get("candidate_commit"),
        "contract_fingerprint": record.get("contract_fingerprint"),
        "fingerprint": record.get("fingerprint"),
        "at": record.get("recorded_at"),
    })
    task["verified_review_history"] = history[-60:]


def prune_invalid_verification(task: dict[str, Any], *, candidate_commit: str, tree_hash: str,
                               integration_sha: str, review_base: str, contract_fingerprint: str) -> list[str]:
    stale: list[str] = []
    for item in list(task.get("verified_review_results") or []):
        if not isinstance(item, dict):
            continue
        fp = result_fingerprint(
            str(task.get("code") or ""), str(item.get("finding_id") or ""),
            str(item.get("check_id") or ""), str(item.get("check_digest") or ""),
            candidate_commit, tree_hash, integration_sha, review_base,
            contract_fingerprint, str(item.get("path") or ""),
        )
        if item.get("fingerprint") != fp:
            item["stale"] = True
            stale.append(str(item.get("verification_id") or ""))
    return stale


def recheck_findings(
    task: dict[str, Any],
    card: Any,
    ledger: dict[str, Any],
    *,
    candidate_sha: str,
    tree_hash: str,
    integration_sha: str,
    review_base: str,
    contract_fingerprint: str,
    cmd_results: list[dict[str, Any]] | None = None,
    runner: Callable[[list[str]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Zero-model recheck of findings bound to approved acceptance checks.

    A check only counts for a finding when the finding is explicitly bound to
    that approved check (same approved_check_id or exact approved cmd binding).
    Green unrelated tests never close a finding.
    """
    approved = authorized_acceptance_checks(card)
    cmd_results = list(cmd_results or [])
    results: list[dict[str, Any]] = []
    resolved: list[str] = []
    still_verified: list[str] = []
    needs_human: list[str] = []
    not_covered: list[str] = []
    for finding in list(ledger.get("findings") or []):
        if not isinstance(finding, dict):
            continue
        if finding.get("status") not in {"open", "reopened"}:
            continue
        binding = approved_check_binding(card, finding)
        if binding is None:
            continue
        check_id = str(binding.get("check_id") or "")
        approved_binding = approved.get(check_id)
        if approved_binding is None:
            continue
        # Match current attempt command result only when it is the same approved cmd.
        result = None
        for item in cmd_results:
            if list(item.get("cmd") or []) == list(approved_binding["cmd"]):
                result = item
                break
        if result is None and runner is not None:
            result = runner(list(approved_binding["cmd"]))
        if result is None:
            record = _record_for(
                task, finding, approved_binding, result_class="parse_failure",
                candidate_commit=candidate_sha, tree_hash=tree_hash,
                integration_sha=integration_sha, review_base=review_base,
                contract_fingerprint=contract_fingerprint, exit_code=None,
                output="no current result for approved check",
            )
            results.append(record)
            persist_review_verification(task, record)
            needs_human.append(str(finding.get("finding_id") or ""))
            continue
        result_class = classify_check_result(result)
        attempts = 1
        while result_class in {"environment_failure", "timeout"} and attempts < 2 and runner is not None:
            result = runner(list(approved_binding["cmd"]))
            result_class = classify_check_result(result)
            attempts += 1
        fid = str(finding.get("finding_id") or "")
        # A green approved acceptance command only closes a finding when the
        # same finding+check had a previously recorded reproducible failure.
        # Otherwise all-green acceptance tests (for example T-04 tests that
        # never cover non-object JSON) must not auto-close the defect.
        prior_failed = any(
            isinstance(prev, dict)
            and str(prev.get("finding_id") or "") == fid
            and str(prev.get("check_id") or "") == check_id
            and str(prev.get("check_digest") or "") == str(approved_binding.get("check_digest") or "")
            and str(prev.get("contract_fingerprint") or contract_fingerprint) == contract_fingerprint
            and prev.get("result_class") == "assertion_failure"
            and prev.get("targeted") is True
            and not prev.get("stale")
            for prev in list(task.get("verified_review_results") or [])
        )
        if result_class == "pass" and not prior_failed:
            # Record the observation as evidence, but do not emit a conclusive
            # pass verification and never add to resolved/verified_ids.
            record = _record_for(
                task, finding, approved_binding, result_class="parse_failure",
                candidate_commit=candidate_sha, tree_hash=tree_hash,
                integration_sha=integration_sha, review_base=review_base,
                contract_fingerprint=contract_fingerprint,
                exit_code=result.get("exit_code"), output="approved check passed but has not reproduced this finding; not conclusive",
                result_id=str(result.get("result_id") or ""),
            )
            record["targeted"] = False
            persist_review_verification(task, record)
            results.append(record)
            not_covered.append(fid)
            continue
        record = _record_for(
            task, finding, approved_binding, result_class=result_class,
            candidate_commit=candidate_sha, tree_hash=tree_hash,
            integration_sha=integration_sha, review_base=review_base,
            contract_fingerprint=contract_fingerprint,
            exit_code=result.get("exit_code"), output=str(result.get("output") or ""),
            result_id=str(result.get("result_id") or ""),
        )
        record["targeted"] = True
        persist_review_verification(task, record)
        results.append(record)
        if result_class == "pass":
            resolved.append(fid)
        elif result_class in {"assertion_failure", "invalid_probe", "parse_failure"}:
            still_verified.append(fid)
        else:
            needs_human.append(fid)
    return {
        "results": results,
        "resolved": resolved,
        "still_verified": still_verified,
        "needs_human": needs_human,
        "not_covered": not_covered,
        "short_circuit": bool(still_verified),
        "verified_ids": [item["finding_id"] for item in results if item.get("result_class") == "pass" and item.get("targeted")],
    }

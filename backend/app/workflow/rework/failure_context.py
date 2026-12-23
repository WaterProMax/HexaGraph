"""Structured, append-only execution failure facts and verified check helpers.

The model's review JSON is evidence for the platform, never an executable
program.  Only commands already present in an approved task card are ever
re-run by :func:`recheck_verified_checks`.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.orchestrator.classify import failure_signature
from app.workspace.atomic import write_text_atomic


def normalize_issue(issue: Any) -> dict[str, Any]:
    """Keep legacy fields and optional structured facts; never run free text."""

    data = issue.model_dump(mode="json") if hasattr(issue, "model_dump") else dict(issue or {})
    text = str(data.get("text") or "").strip()
    item: dict[str, Any] = {
        "text": text,
        "blocking": bool(data.get("blocking", False)),
        "kind": str(data.get("kind") or "缺陷"),
    }
    for key in (
        "rule_id",
        "contract_ref",
        "expected",
        "actual",
        "location",
        "relative_path",
        "approved_check_id",
    ):
        value = str(data.get(key) or "").strip()
        if value:
            item[key] = value[:500]
    refs = data.get("evidence_refs")
    if isinstance(refs, list):
        item["evidence_refs"] = [str(ref)[:500] for ref in refs[:12] if str(ref).strip()]
    repro = str(data.get("repro_command") or "").strip()
    if repro:
        # Retained as diagnostic context only.  It is never executed by the
        # platform; the reviewer does not gain shell access through JSON.
        item["repro_command"] = repro[:1000]
        item["repro_status"] = "unverified_model_text_not_executed"
    if data.get("repro_status"):
        item["repro_status"] = str(data["repro_status"])[:120]
    if data.get("evidence_insufficient"):
        item["evidence_insufficient"] = True
    for key in ("requirement_ref", "source_ref_alias", "evidence_suggestion", "finding_id",
                "disposition", "verification_status", "status", "resolution",
                "contract_fingerprint", "candidate_commit", "integration_sha", "review_base",
                "verification_id", "possible_duplicate_of"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            item[key] = value[:500]
    for key in ("first_seen_round", "last_seen_round", "resolved_round"):
        if data.get(key):
            item[key] = int(data[key] or 0)
    if data.get("legacy"):
        item["legacy"] = True
    evidence_items = data.get("evidence_items")
    if isinstance(evidence_items, list):
        item["evidence_items"] = [
            x.model_dump(mode="json") if hasattr(x, "model_dump") else dict(x)
            for x in evidence_items[:20] if isinstance(x, dict) or hasattr(x, "model_dump")
        ]
    return item


def approved_check_binding(card: Any, issue: dict[str, Any]) -> dict[str, Any] | None:
    """Bind review findings to an already approved acceptance check only."""

    acceptance = list(getattr(card, "acceptance", None) or [])
    raw_cmd = issue.get("repro_command")
    wanted_id = str(issue.get("approved_check_id") or "").strip()
    index: int | None = None
    if wanted_id:
        # Accept either the platform check id suffix or a direct criterion id.
        tail = wanted_id.rsplit(":", 1)[-1]
        if wanted_id.isdigit():
            index = int(wanted_id)
        elif tail.isdigit():
            index = int(tail)
        else:
            for idx, check in enumerate(acceptance):
                if wanted_id in {check.from_criterion, check.pass_criteria}:
                    index = idx
                    break
    if raw_cmd and index is None:
        if isinstance(raw_cmd, list):
            for idx, check in enumerate(acceptance):
                if list(check.cmd) == [str(part) for part in raw_cmd]:
                    index = idx
                    break
        if index is None:
            text = str(raw_cmd).strip()
            for idx, check in enumerate(acceptance):
                if " ".join(str(part) for part in check.cmd).strip() == text:
                    index = idx
                    break
    if index is None or index < 0 or index >= len(acceptance):
        return None
    check = acceptance[index]
    return {
        "check_id": f"{getattr(card, 'code', '')}:acceptance:{index}",
        "index": index,
        "cmd": list(check.cmd),
        "pass_criteria": check.pass_criteria,
        "from_criterion": check.from_criterion,
    }


def normalize_review_verdict(review: Any, card: Any = None, *, review_context: dict[str, Any] | None = None) -> dict[str, Any]:
    if review_context is not None:
        return _normalize_review_verdict_v2(review, card, review_context)
    issues = [normalize_issue(item) for item in (getattr(review, "issues", None) or [])]
    verdict = str(getattr(review, "verdict", "fail") or "fail")
    if verdict not in {"pass", "fail"}:
        verdict = "fail"
    summary = str(getattr(review, "summary", "") or "").strip()
    blocking = any(item["blocking"] for item in issues)
    concrete_blocking = [item for item in issues if item["blocking"] and item["text"]]
    invalid_reason = ""
    if verdict == "fail" and not issues:
        invalid_reason = "评审 verdict=fail 但未给出任何具体问题，不能按通过处理"
    elif verdict == "fail" and not any(item["text"] for item in issues):
        invalid_reason = "评审 verdict=fail 但没有可核对的问题文本，不能按通过处理"
    elif verdict == "pass" and blocking:
        verdict = "fail"
    if verdict == "fail" and not concrete_blocking and not invalid_reason:
        invalid_reason = "评审 verdict=fail 且没有 blocking=true 的具体问题，需重新评审或人工核实"
    passed = verdict == "pass" and not blocking and not invalid_reason
    for item in issues:
        if card is not None:
            binding = approved_check_binding(card, item)
            if binding:
                item["approved_check"] = binding
    return {
        "verdict": "pass" if passed else "fail",
        "model_verdict": str(getattr(review, "verdict", "fail") or "fail"),
        "passed": passed,
        "blocking": blocking,
        "issues": issues,
        "summary": summary,
        "invalid_reason": invalid_reason,
        "insufficient_evidence": bool(
            str(getattr(review, "verdict", "") or "") not in {"pass", "fail"}
            or (verdict == "fail" and not any(item["text"] for item in issues))
        ),
    }


def _normalize_review_verdict_v2(review: Any, card: Any, context: dict[str, Any]) -> dict[str, Any]:
    import hashlib
    import json

    from app.execution.task_contract import validate_contract_ref
    from app.schemas.review_repair import FindingDecision
    from app.workflow.rework.review_checks import (
        authorized_acceptance_checks,
        classify_disposition,
        validate_evidence_item,
    )
    from app.workflow.rework.review_findings import (
        merge_finding_updates,
        normalize_finding,
        normalize_ledger,
        open_blocking_findings,
    )

    contract = context.get("contract") or {}
    contract_fingerprint = str(
        context.get("contract_fingerprint")
        or hashlib.sha256(json.dumps(contract.get("summary") or {}, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    )
    task_code = str(context.get("task_code") or getattr(card, "code", "") or "")
    round_no = int(context.get("round_no") or 1)
    candidate_commit = str(context.get("candidate_commit") or "")
    integration_sha = str(context.get("integration_sha") or "")
    review_base = str(context.get("review_base") or "")
    repo = context.get("repo")
    wt = context.get("wt")
    raw_ledger = context.get("ledger")
    ledger = normalize_ledger(raw_ledger if isinstance(raw_ledger, dict) else {}, task_code=task_code,
                              legacy_issues=None, round_no=round_no)
    existing = list(ledger.get("findings") or [])
    approved = authorized_acceptance_checks(card)
    raw_issues = list(getattr(review, "issues", None) or [])
    issues: list[dict[str, Any]] = []
    for raw in raw_issues:
        data = raw.model_dump(mode="json") if hasattr(raw, "model_dump") else dict(raw or {})
        if not data.get("contract_ref") and data.get("requirement_ref"):
            data["contract_ref"] = data["requirement_ref"]
        ref = str(data.get("contract_ref") or data.get("requirement_ref") or "").strip()
        rel = str(data.get("relative_path") or "").strip()
        resolution = validate_contract_ref(contract, ref, relative_path=rel) if ref else {
            "status": "unknown", "normalized_ref": "", "reason": "missing contract_ref"
        }
        item = normalize_finding(
            data, task_code=task_code, round_no=round_no,
            contract_resolution=resolution, relative_path=rel,
            contract_fingerprint=contract_fingerprint,
            candidate_commit=candidate_commit, integration_sha=integration_sha,
            review_base=review_base, existing=existing,
        )
        binding = approved_check_binding(card, item) if card is not None else None
        if binding:
            item["approved_check"] = binding
        evidence_results = []
        for ev in item.get("evidence_items") or []:
            if repo is not None:
                ok, reason = validate_evidence_item(
                    ev, repo=repo, wt=wt, candidate_commit=candidate_commit,
                    integration_sha=integration_sha, review_base=review_base,
                    contract=contract, contract_fingerprint=contract_fingerprint,
                    approved_results=approved, actual_results=actual_results,
                )
            else:
                ok, reason = False, "missing_validation_context"
            evidence_results.append({"ok": ok, "reason": reason, "kind": ev.get("kind")})
        evidence_valid = any(r["ok"] for r in evidence_results) if evidence_results else False
        has_authorized = bool(binding and binding.get("check_id") in approved)
        item["disposition"] = classify_disposition(
            item, contract_resolution=resolution, evidence_valid=evidence_valid,
            has_authorized_check=has_authorized,
        )
        if resolution.get("status") == "unknown" and not item.get("contract_ref"):
            item["disposition"] = "needs_evidence"
        item["verification_status"] = "verified" if item["disposition"] in {"reproducible_violation", "trusted_semantic_defect"} else item["disposition"]
        item["status"] = "open" if item["disposition"] not in {"non_blocking_advice", "out_of_scope_or_pending"} else "open"
        # Preserve prior closed state only when no new round reopened it; new
        # issues are always open.
        prior = next((p for p in existing if p.get("finding_id") == item["finding_id"]), None)
        if prior is not None:
            item["status"] = "reopened" if prior.get("status") == "resolved" else prior.get("status", "open")
            item["history"] = list(prior.get("history") or [])
        issues.append(item)
        existing = [p for p in existing if p.get("finding_id") != item["finding_id"]] + [item]
    ledger["findings"] = existing

    actual_results = list(context.get("command_results") or context.get("actual_results") or [])
    raw_decisions = list(getattr(review, "finding_decisions", None) or [])
    if not raw_decisions:
        raw_decisions = [dict(item) for item in (context.get("finding_decisions") or [])]
    decisions: list[dict[str, Any]] = []
    open_ids = [str(item.get("finding_id")) for item in open_blocking_findings(ledger)]
    seen_decisions: set[str] = set()
    invalid_decisions: list[str] = []
    verification_results = list(context.get("verification_results") or [])
    verified_pass_ids = {str(item.get("finding_id")) for item in verification_results if item.get("finding_id") and item.get("result_class") == "pass" and not item.get("stale")}
    for raw in raw_decisions:
        dec = raw.model_dump(mode="json") if hasattr(raw, "model_dump") else dict(raw or {})
        fid = str(dec.get("finding_id") or "")
        action = str(dec.get("action") or "")
        if action not in {"resolved", "unresolved", "reopened", "duplicate"}:
            invalid_decisions.append(fid or "<missing-id>")
            continue
        if fid in seen_decisions:
            invalid_decisions.append(fid)
            continue
        seen_decisions.add(fid)
        if not any(item.get("finding_id") == fid for item in ledger["findings"]):
            invalid_decisions.append(fid or "<missing-id>")
            continue
        dec["verified"] = bool(fid in verified_pass_ids)
        if action == "resolved":
            ev_items = dec.get("evidence_items") or []
            substantive = [
                ev for ev in ev_items
                if str((ev.model_dump(mode="json") if hasattr(ev, "model_dump") else dict(ev or {})).get("kind") or "") != "contract_clause"
            ]
            if substantive and repo is not None and all(
                validate_evidence_item(
                    ev, repo=repo, wt=wt, candidate_commit=candidate_commit,
                    integration_sha=integration_sha, review_base=review_base,
                    contract=contract, contract_fingerprint=contract_fingerprint,
                    approved_results=approved, actual_results=actual_results,
                )[0] for ev in substantive
            ):
                dec["verified"] = True
        decisions.append(dec)
    missing_decisions = [fid for fid in open_ids if fid not in seen_decisions]
    if context.get("require_decisions", True) and (missing_decisions or invalid_decisions):
        invalid_decisions.extend(missing_decisions)
    # Merge decisions (including invalid entries) so invalid resolved stays open.
    ledger = merge_finding_updates(
        ledger, decisions, round_no=round_no, candidate_commit=candidate_commit,
        integration_sha=integration_sha, review_base=review_base,
        contract_fingerprint=contract_fingerprint, verification_results=verification_results,
    )
    if missing_decisions or invalid_decisions:
        ledger["findings"] = [
            {**item, "status": "open", "resolution": "", "verification_status": "needs_evidence"}
            if item.get("finding_id") in set(missing_decisions + invalid_decisions) else item
            for item in ledger["findings"]
        ]
    issues = [item for item in ledger["findings"] if item.get("finding_id") in {i.get("finding_id") for i in issues}]
    model_verdict = str(getattr(review, "verdict", "fail") or "fail")
    verdict = model_verdict if model_verdict in {"pass", "fail"} else "fail"
    open_blocking = open_blocking_findings(ledger)
    invalid_reason = ""
    if invalid_decisions:
        invalid_reason = "评审未逐项回答全部 open finding 或 finding_decisions 非法：" + ", ".join(sorted(set(invalid_decisions))[:8])
    elif verdict == "pass" and open_blocking:
        invalid_reason = "评审 verdict=pass 但仍有未关闭阻塞项"
    elif verdict == "fail" and not issues and not getattr(review, "issues", None):
        invalid_reason = "评审 verdict=fail 但未给出任何具体问题，不能按通过处理"
    passed = (
        verdict == "pass" and not open_blocking and not invalid_reason
        and not ledger.get("corrupt")
    )
    if verdict == "fail":
        passed = False
    blocking = bool(open_blocking) or any(item.get("blocking") and item.get("disposition") not in {"non_blocking_advice", "out_of_scope_or_pending"} for item in issues)
    for item in issues:
        if item.get("disposition") in {"reproducible_violation", "trusted_semantic_defect"} and item.get("status") in {"open", "reopened"}:
            item["blocking"] = True
    return {
        "verdict": "pass" if passed else "fail",
        "model_verdict": model_verdict if model_verdict in {"pass", "fail"} else "fail",
        "passed": passed,
        "blocking": blocking,
        "issues": issues,
        "summary": str(getattr(review, "summary", "") or "").strip(),
        "invalid_reason": invalid_reason,
        "insufficient_evidence": bool(invalid_reason or any(item.get("disposition") == "needs_evidence" for item in issues)),
        "ledger": ledger,
        "disposition_summary": {key: sum(1 for item in ledger["findings"] if item.get("disposition") == key)
                                for key in sorted({str(item.get("disposition") or "") for item in ledger["findings"]})},
        "verified_blocking_count": len(open_blocking),
        "finding_decisions": decisions,
        "missing_decisions": missing_decisions,
        "invalid_decisions": sorted(set(invalid_decisions)),
    }

def format_issue_failure_text(verdict: dict[str, Any], issues: list[dict[str, Any]] | None = None) -> str:
    items = list(issues if issues is not None else verdict.get("issues") or [])
    lines: list[str] = []
    if verdict.get("invalid_reason"):
        lines.append(str(verdict["invalid_reason"]))
    for index, item in enumerate(items):
        if not item.get("blocking") and verdict.get("passed"):
            continue
        head = f"阻塞问题 {index + 1}：{item.get('text') or '未提供问题文本'}"
        details = []
        for key, label in (
            ("contract_ref", "契约"),
            ("rule_id", "规则"),
            ("relative_path", "文件"),
            ("location", "位置"),
            ("expected", "预期"),
            ("actual", "实际"),
        ):
            if item.get(key):
                details.append(f"{label}={item[key]}")
        if item.get("repro_command"):
            details.append("模型提供复现文本（平台未执行）=" + str(item["repro_command"])[:300])
        if item.get("approved_check"):
            details.append("已批准检查=" + str(item["approved_check"]["check_id"]))
        elif item.get("repro_command"):
            details.append("复现状态=未验证（模型文本不执行，缺少已批准检查绑定）")
        if details:
            head += " [" + "；".join(details) + "]"
        lines.append(head)
    if not lines:
        lines.append("评审未通过且没有具体阻塞问题，缺少可核对证据")
    return "\n".join(lines)[:8000]


def judged_failure_text(judged: dict[str, Any], output: str) -> str:
    reasons = []
    if judged.get("zero_tests"):
        reasons.append("评审证据不足：验收命令未运行任何测试（zero_tests）")
    if judged.get("all_skipped"):
        reasons.append("评审证据不足：验收测试全部被跳过（all_skipped）")
    if judged.get("insufficient_evidence") or any(
        item.get("insufficient_evidence") for item in (judged.get("commands") or []) if isinstance(item, dict)
    ):
        reasons.append("评审证据不足：命令输出无法可靠证明测试通过")
    if not judged.get("passed") and not reasons:
        reasons.append("验收命令未通过")
    if reasons:
        return "\n".join(reasons) + "\n" + str(output or "")[:7500]
    return str(output or "")


def probe_is_broken(result: dict[str, Any]) -> bool:
    """Pure classifier for unusable checks; never executes model input."""

    code = result.get("exit_code")
    text = str(result.get("output") or "").lower()
    if code is None or result.get("timeout") or result.get("error_category") in {
        "command_unavailable", "environment_failure",
    }:
        return True
    if result.get("denied"):
        return True
    if int(code) == 2 and ("syntax error" in text or "syntaxerror" in text):
        return True
    return False


def check_signature(task: dict[str, Any], binding: dict[str, Any], output: str) -> str:
    payload = {
        "task": str(task.get("code") or ""),
        "check_id": binding["check_id"],
        "cmd": binding["cmd"],
        "failure": failure_signature(str(output or "")),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def record_passing_check(
    task: dict[str, Any],
    binding: dict[str, Any],
    *,
    attempt_id: str,
    integration_sha: str,
    candidate_sha: str,
    exit_code: int | None,
    output: str,
) -> dict[str, Any]:
    entry = {
        **binding,
        "status": "still_verified",
        "attempt_id": attempt_id,
        "integration_sha": integration_sha,
        "candidate_sha": candidate_sha,
        "exit_code": exit_code,
        "output_excerpt": str(output or "")[-1600:],
        "signature": check_signature(task, binding, output),
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    active = [
        item for item in list(task.get("verified_repro_checks") or [])
        if isinstance(item, dict) and item.get("check_id") != binding["check_id"]
    ]
    active.append(entry)
    task["verified_repro_checks"] = active[-8:]
    return entry


def mark_check_resolved(task: dict[str, Any], check_id: str, *, candidate_sha: str) -> None:
    active = []
    for item in list(task.get("verified_repro_checks") or []):
        if not isinstance(item, dict):
            continue
        if item.get("check_id") == check_id:
            continue
        active.append(item)
    task["verified_repro_checks"] = active
    history = list(task.get("verified_repro_history") or [])
    history.append({
        "check_id": check_id,
        "status": "resolved",
        "candidate_sha": candidate_sha,
        "at": datetime.now(timezone.utc).isoformat(),
    })
    task["verified_repro_history"] = history[-20:]


def failure_record_path(run_dir: Path, code: str, round_no: int, signature: str) -> Path:
    safe_code = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in code)
    return run_dir / "evidence" / "failure_records" / safe_code / f"{round_no:04d}-{signature[:12]}.json"


def append_failure_record(
    run_dir: Path,
    run_id: str,
    task: dict[str, Any],
    kind: str,
    output: str,
    fields: dict[str, Any],
    *,
    stage: str,
    issues: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Append one immutable failure round; latest drives action, history stays queryable."""

    code = str(task.get("code") or "")
    attempt = task.get("attempt") or {}
    history = list(task.get("failure_history") or [])
    round_no = len(history) + 1
    normalized = failure_signature(str(output or kind))
    substantive = {
        "task": code,
        "stage": stage,
        "failure": normalized,
        "rule": str((fields or {}).get("rule_id") or ""),
        "check": str((fields or {}).get("approved_check_id") or ""),
    }
    diagnostic_signature = hashlib.sha256(
        json.dumps(substantive, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    evidence_dir = run_dir / "evidence" / "failure_records" / (
        "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in code)
    )
    path = failure_record_path(run_dir, code, round_no, diagnostic_signature)
    while path.exists():
        round_no += 1
        path = failure_record_path(run_dir, code, round_no, diagnostic_signature)
    record: dict[str, Any] = {
        "schema": 1,
        "round": round_no,
        "failure_id": diagnostic_signature[:24],
        "run_id": run_id,
        "task_code": code,
        "kind": kind,
        "stage": stage,
        "attempt_id": str(attempt.get("attempt_id") or ""),
        "execution_path": str(attempt.get("execution_path") or ""),
        "integration_sha": str(
            attempt.get("integration_ref_sha") or attempt.get("base_commit") or ""
        ),
        "candidate_commit": str(attempt.get("commit") or ""),
        "approved_baseline_hashes": dict(attempt.get("baseline_hashes") or {}),
        "exit_code": (fields or {}).get("exit_code") if "exit_code" in (fields or {}) else None,
        "exit_code_ran": "exit_code" in (fields or {}),
        "review_status": str((fields or {}).get("review_status") or ""),
        "zero_tests": bool((fields or {}).get("zero_tests")),
        "all_skipped": bool((fields or {}).get("all_skipped")),
        "insufficient_evidence": bool((fields or {}).get("insufficient_evidence")),
        "summary": str(output or kind)[:8000],
        "issues": list(issues if issues is not None else task.get("review_issues") or []),
        "diagnostic_signature": diagnostic_signature,
        "rule_id": str((fields or {}).get("rule_id") or ""),
        "approved_check_id": str((fields or {}).get("approved_check_id") or ""),
        "evidence_refs": list((fields or {}).get("evidence_refs") or [])[:12],
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    write_text_atomic(path, json.dumps(record, ensure_ascii=False, indent=2))
    record["evidence_path"] = str(path)
    task["failure_context"] = record
    record_summary = {
        "round": round_no,
        "failure_id": record["failure_id"],
        "kind": kind,
        "stage": stage,
        "diagnostic_signature": diagnostic_signature,
        "attempt_id": record["attempt_id"],
        "summary": record["summary"][:600],
        "evidence_path": str(path),
    }
    history.append(record_summary)
    task["failure_history"] = history[-40:]
    return record


def latest_issue_texts(task: dict[str, Any]) -> list[dict[str, Any]]:
    context = task.get("failure_context")
    if isinstance(context, dict) and isinstance(context.get("issues"), list):
        return [dict(item) for item in context["issues"] if isinstance(item, dict)]
    return [dict(item) for item in (task.get("review_issues") or []) if isinstance(item, dict)]


def latest_failure_excerpt(task: dict[str, Any], limit: int = 2400) -> str:
    context = task.get("failure_context")
    if not isinstance(context, dict):
        return ""
    issues = context.get("issues") or []
    if issues:
        return format_issue_failure_text({"issues": issues}, issues)[:limit]
    return str(context.get("summary") or "")[:limit]


def classify_record(record: dict[str, Any]) -> str:
    """Triage an execution failure using platform-bound facts, not stale prose."""

    from app.workflow.rework.retry import classify_execution_outcome

    kind = str(record.get("kind") or "")
    stage = str(record.get("stage") or "")
    if record.get("insufficient_evidence") or record.get("zero_tests") or record.get("all_skipped"):
        return "insufficient_evidence"
    if kind == "预算耗尽":
        return "budget_exhausted"
    if kind == "环境故障":
        return "environment_failure"
    if kind == "任务描述问题":
        return "plan_gap"
    if kind == "合并冲突":
        return "merge_conflict"
    if stage == "review" and record.get("review_status") == "fail" and kind == "代码缺陷":
        # Semantic review blockers are ordinary code defects only when the
        # finding is concrete and in scope.  Callers still check authorization,
        # baseline and repair caps before selecting automatic repair.
        return "code_defect"
    exit_code = record.get("exit_code") if record.get("exit_code_ran") else None
    return classify_execution_outcome(
        output=str(record.get("summary") or ""),
        kind=kind,
        exit_code=exit_code,
        budget_exceeded=kind == "预算耗尽",
    )


def persist_verified_check_result(
    task: dict[str, Any],
    check_id: str,
    *,
    status: str,
    exit_code: int | None,
    output: str,
    extra: dict[str, Any] | None = None,
) -> None:
    for item in list(task.get("verified_repro_checks") or []):
        if isinstance(item, dict) and item.get("check_id") == check_id:
            item["status"] = status
            item["last_exit_code"] = exit_code
            item["last_output_excerpt"] = str(output or "")[-1200:]
            item["last_rechecked_at"] = datetime.now(timezone.utc).isoformat()
            if extra:
                item.update(extra)
    history = list(task.get("verified_check_history") or [])
    history.append({
        "check_id": check_id,
        "status": status,
        "exit_code": exit_code,
        "at": datetime.now(timezone.utc).isoformat(),
        **(extra or {}),
    })
    task["verified_check_history"] = history[-30:]

"""Run-level policy and pre/post review gates (Round 11A).

The gates remain pure decision helpers; runtime owns scheduling, authorization,
budget and existing failure transitions.  No new scheduler or approval path is
introduced.  Policy defaults to disabled for every old run.
"""
from __future__ import annotations

from typing import Any
import hashlib
import subprocess

from pydantic import ValidationError

from app.schemas.review_repair import IssueResult
from app.workflow.rework.review_findings import (
    format_review_worklist,
    normalize_ledger,
    open_blocking_findings,
)

POLICY_VERSION = "review-repair-v1"
POLICY_KEY = "review_repair_policy"


def bind_review_policy(run: Any, enabled: bool) -> dict[str, Any]:
    artifacts = getattr(run, "artifacts", None)
    previous = artifacts.get(POLICY_KEY) if isinstance(artifacts, dict) else None
    ever_enabled = bool(enabled)
    if isinstance(previous, dict):
        ever_enabled = ever_enabled or bool(previous.get("ever_enabled")) or previous.get("enabled") is True
    policy = {
        "schema": 1,
        "enabled": bool(enabled),
        "ever_enabled": ever_enabled,
        "policy_version": POLICY_VERSION,
        "bound_run_id": str(getattr(run, "id", "") or ""),
    }
    if isinstance(artifacts, dict):
        artifacts[POLICY_KEY] = policy
    return policy


def policy_from_run(run: Any) -> dict[str, Any]:
    artifacts = getattr(run, "artifacts", None) if not isinstance(run, dict) else run.get("artifacts")
    raw_artifacts = artifacts if isinstance(artifacts, dict) else {}
    has_key = POLICY_KEY in raw_artifacts
    policy = raw_artifacts.get(POLICY_KEY)
    run_id = str(getattr(run, "id", "") or (run.get("id") if isinstance(run, dict) else "") or "")
    tasks = getattr(run, "tasks", None) if not isinstance(run, dict) else run.get("tasks")
    has_ledger_evidence = False
    if isinstance(tasks, dict):
        for task in tasks.values():
            if not isinstance(task, dict):
                continue
            ledger = task.get("review_ledger")
            if isinstance(ledger, dict) and (ledger.get("findings") or []):
                has_ledger_evidence = True
                break
    if not has_key:
        if has_ledger_evidence:
            return {"enabled": False, "valid": False, "reason": "missing_policy_with_review_ledger", "raw": None}
        return {"enabled": False, "valid": True, "reason": "absent_default_off"}
    if not isinstance(policy, dict):
        return {"enabled": False, "valid": False, "reason": "invalid_non_dict_policy", "raw": policy}
    valid = (
        policy.get("schema") == 1
        and str(policy.get("policy_version") or "") == POLICY_VERSION
        and str(policy.get("bound_run_id") or "") == run_id
        and isinstance(policy.get("enabled"), bool)
        and ("no_business_merge" not in policy or isinstance(policy.get("no_business_merge"), bool))
    )
    if not valid:
        return {"enabled": False, "valid": False, "reason": "invalid_or_misbound_policy", "raw": policy}
    return {**policy, "valid": True, "reason": ""}


def no_business_merge_enabled(run: Any) -> bool:
    policy = policy_from_run(run)
    return bool(policy.get("valid") and policy.get("enabled") and policy.get("no_business_merge") is True)

def policy_enabled(run: Any) -> bool:
    policy = policy_from_run(run)
    if not policy.get("valid"):
        # Fail closed: an invalid policy must not take the old silent path.
        return True
    return bool(policy.get("enabled"))


def policy_invalid(run: Any) -> bool:
    return not bool(policy_from_run(run).get("valid"))


def legacy_bypass_forbidden(run: Any, task: dict[str, Any]) -> bool:
    """An enabled run rolled back with unresolved findings cannot silently merge."""
    policy = policy_from_run(run)
    ledger = task.get("review_ledger") if isinstance(task.get("review_ledger"), dict) else {}
    findings = [item for item in (ledger.get("findings") or []) if isinstance(item, dict)]
    has_open = any(item.get("status") in {"open", "reopened"} for item in findings)
    if not policy.get("valid"):
        # Missing/corrupted policy is never a license to take the old merge
        # path; any review evidence or any open finding must stay gated.
        return bool(has_open or findings or policy.get("reason") == "invalid_non_dict_policy"
                    or policy.get("reason") == "invalid_or_misbound_policy")
    if policy.get("enabled"):
        return False
    if not policy.get("ever_enabled"):
        return bool(has_open)
    return has_open


def load_review_ledger(task: dict[str, Any], *, task_code: str) -> dict[str, Any]:
    raw = task.get("review_ledger")
    if raw is None:
        raw = {}
    ledger = normalize_ledger(
        raw,
        task_code=task_code,
        legacy_issues=task.get("review_issues") if isinstance(task.get("review_issues"), list) else None,
        round_no=int(task.get("repair_rounds") or 0) + 1,
    )
    return ledger


def validate_coder_issue_results(results: list[dict[str, Any]], ledger: dict[str, Any],
                                 *, required_ids: list[str] | None = None) -> dict[str, Any]:
    if required_ids is not None:
        open_ids = [str(x) for x in required_ids if str(x)]
    else:
        open_ids = [str(item.get("finding_id")) for item in ledger.get("findings") or []
                    if isinstance(item, dict) and item.get("status") in {"open", "reopened"}]
    seen: dict[str, dict[str, Any]] = {}
    invalid: list[str] = []
    errors: list[str] = []
    for raw in results or []:
        if not isinstance(raw, dict):
            invalid.append("<invalid-item>")
            errors.append("issue_results 条目必须是对象")
            continue
        fid = str(raw.get("finding_id") or "")
        try:
            parsed = IssueResult.model_validate(raw)
        except ValidationError as exc:
            invalid.append(fid or "<missing-id>")
            errors.append(f"finding_id={fid or '<missing>'} 结构非法")
            continue
        item = parsed.model_dump(mode="json")
        if not item.get("summary", "").strip():
            invalid.append(fid or "<missing-id>")
            errors.append(f"finding_id={fid or '<missing>'} 缺少 summary")
            continue
        if fid not in open_ids:
            invalid.append(fid or "<missing-id>")
            errors.append(f"未知 finding_id={fid or '<missing>'}")
            continue
        if fid in seen:
            invalid.append(fid)
            errors.append(f"重复 finding_id={fid}")
            continue
        seen[fid] = item
    missing = [fid for fid in open_ids if fid not in seen]
    return {
        "ok": not missing and not invalid,
        "missing": missing,
        "invalid": invalid,
        "errors": errors,
        "declared": seen,
        # Coder declarations never close findings; platform review does.
        "closed": [],
    }



def review_progress(
    repo: Any,
    *,
    candidate_sha: str,
    last_reviewed_commit: str,
    cumulative_names: list[str],
) -> dict[str, Any]:
    """Separate cumulative review scope from actual progress since last review."""
    import subprocess
    from pathlib import Path

    if not last_reviewed_commit:
        return {"mode": "first_review", "changed": bool(cumulative_names),
                "baseline_valid": True, "reason": ""}
    root = Path(str(repo))
    def _git(*args: str) -> tuple[int, str]:
        proc = subprocess.run(["git", "-C", str(root), *args], text=True, capture_output=True)
        return proc.returncode, proc.stdout.strip()
    code, _ = _git("cat-file", "-e", f"{last_reviewed_commit}^{{commit}}")
    if code != 0:
        return {"mode": "invalid_baseline", "changed": False,
                "baseline_valid": False, "reason": "last_reviewed_commit_missing_or_invalid"}
    if not candidate_sha:
        return {"mode": "invalid_baseline", "changed": False,
                "baseline_valid": False, "reason": "candidate_sha_missing"}
    code, out = _git("diff", "--no-renames", "--name-only", "-z", last_reviewed_commit, candidate_sha, "--")
    if code != 0:
        return {"mode": "invalid_baseline", "changed": False,
                "baseline_valid": False, "reason": "progress_diff_failed"}
    changed_names = [name for name in out.split("\0") if name]
    return {"mode": "incremental", "changed": bool(changed_names),
            "baseline_valid": True, "reason": "", "progress_names": changed_names}

def pre_review_gate(
    task: dict[str, Any],
    card: Any,
    ledger: dict[str, Any],
    coder_results: list[dict[str, Any]],
    *,
    candidate_sha: str,
    changed: bool,
    last_reviewed_commit: str,
    recheck: dict[str, Any] | None = None,
    round_no: int = 1,
    new_evidence: bool = False,
) -> dict[str, Any]:
    recheck = recheck or {}
    open_items = open_blocking_findings(ledger)
    fields: dict[str, Any] = {"exit_code": 1, "review_repair_stop": ""}
    if recheck.get("still_verified"):
        return {
            "action": "short_circuit_fail",
            "reason": "verified_failure",
            "kind": "代码缺陷",
            "output": "已批准检查对当前候选仍复现缺陷，本轮不再调用独立评审：" + ", ".join(recheck["still_verified"]),
            "fields": {**fields, "review_status": "verified_failure",
                       "approved_finding_ids": list(recheck["still_verified"])},
        }
    if recheck.get("needs_human"):
        return {
            "action": "needs_human",
            "reason": "needs_evidence",
            "kind": "任务描述问题",
            "output": "复验证据不足或环境异常，保留未解决项并等待人工：" + ", ".join(recheck["needs_human"]),
            "fields": {**fields, "insufficient_evidence": True,
                       "review_repair_stop": "needs_evidence",
                       "pending_finding_ids": list(recheck["needs_human"])},
        }
    if ledger.get("corrupt"):
        return {
            "action": "needs_human",
            "reason": "corrupt_ledger",
            "kind": "任务描述问题",
            "output": "评审 ledger 损坏，无法证明状态安全，保留证据并等待人工裁决",
            "fields": {**fields, "insufficient_evidence": True,
                       "review_repair_stop": "corrupt_ledger"},
        }
    validation = validate_coder_issue_results(coder_results, ledger) if open_items else {
        "ok": True, "missing": [], "invalid": [], "errors": [], "declared": {},
    }
    if open_items and not validation.get("ok"):
        return {
            "action": "short_circuit_fail",
            "reason": "incomplete_repair",
            "kind": "代码缺陷",
            "output": "CoderDone.issue_results 未完整合法回应全部 open finding，禁止送审："
                      f"missing={validation.get('missing')} invalid={validation.get('invalid')}",
            "fields": {**fields, "review_status": "no_progress",
                       "stop_reason": "incomplete_repair",
                       "pending_finding_ids": [str(item.get("finding_id")) for item in open_items],
                       "missing_issue_results": validation.get("missing") or [],
                       "invalid_issue_results": validation.get("invalid") or [],
                       "issue_result_errors": validation.get("errors") or []},
        }
    if open_items and not changed and not new_evidence:
        return {
            "action": "short_circuit_fail",
            "reason": "no_progress",
            "kind": "代码缺陷",
            "output": "仍有未解决评审项且当前候选无改动/无有效新证据，禁止零改动完成："
                      + ", ".join(str(item.get("finding_id")) for item in open_items),
            "fields": {**fields, "review_status": "no_progress",
                       "pending_finding_ids": [str(item.get("finding_id")) for item in open_items]},
        }
    return {"action": "await_reviewer", "reason": "", "kind": "", "output": "", "fields": {}}

def post_review_gate(
    ledger: dict[str, Any],
    normalized_review: dict[str, Any],
    *,
    judged: dict[str, Any],
    regression_ok: bool,
    changed: bool,
    coder_results: list[dict[str, Any]],
    required_ids: list[str] | None = None,
) -> dict[str, Any]:
    reasons: list[str] = []
    if ledger.get("corrupt"):
        reasons.append("corrupt_ledger")
    if not normalized_review.get("passed"):
        reasons.append("reviewer_not_passed")
    if not judged.get("passed"):
        reasons.append("acceptance_not_passed")
    if not regression_ok:
        reasons.append("regression_failed")
    coder_validation = validate_coder_issue_results(coder_results, ledger, required_ids=required_ids)
    if coder_validation.get("missing"):
        reasons.append("missing_coder_issue_results")
    if coder_validation.get("invalid"):
        reasons.append("invalid_coder_issue_results")
    for finding in ledger.get("findings") or []:
        if not isinstance(finding, dict):
            continue
        status = str(finding.get("status") or "open")
        if status in {"open", "reopened"}:
            disposition = str(finding.get("disposition") or "")
            if disposition not in {"non_blocking_advice", "out_of_scope_or_pending"}:
                reasons.append("open_finding:" + str(finding.get("finding_id")))
        elif status == "resolved" and finding.get("resolution") not in {"verified", "duplicate"}:
            reasons.append("invalid_resolution:" + str(finding.get("finding_id")))
    if normalized_review.get("invalid_reason"):
        reasons.append("invalid_review")
    return {
        "action": "merge" if not reasons else "block_merge",
        "reasons": reasons,
        "ok": not reasons,
    }


def review_diff_inputs(
    repo: Any,
    *,
    candidate_sha: str,
    integration_sha: str,
    review_base: str,
    last_reviewed_commit: str,
    cumulative_names: list[str] | None = None,
    write_set: list[str] | None = None,
) -> dict[str, Any]:
    """Build explicit cumulative and round diffs for the Reviewer.

    ``diff``/``cumulative_diff`` always covers integration base -> candidate.
    ``review_diff`` covers last reviewed candidate -> current candidate.  The
    baseline is validated; an invalid baseline fails closed rather than
    silently looking like an empty diff.
    """
    import subprocess
    from pathlib import Path

    repo_path = Path(repo)
    names = [str(x) for x in (cumulative_names or [])]

    def _git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", "-C", str(repo_path), *args], text=True, capture_output=True)

    def _diff(base: str, head: str, paths: list[str]) -> tuple[str, str]:
        cmd = ["diff", "--no-ext-diff", "--no-textconv", "--no-color", "--unified=3", base, head]
        if paths:
            cmd.extend(["--", *paths])
        proc = _git(*cmd)
        if proc.returncode != 0:
            return "", proc.stderr[:500]
        return proc.stdout, ""

    cumulative, err = _diff(review_base, candidate_sha, names)
    if err:
        return {
            "cumulative_diff": "", "diff": "", "cumulative_diff_base": review_base,
            "cumulative_diff_head": candidate_sha, "cumulative_names": names,
            "review_diff": "", "review_diff_base": last_reviewed_commit,
            "review_diff_head": candidate_sha, "round_names": [],
            "review_diff_kind": "invalid_baseline", "review_diff_note": "累计 diff 基线无效：" + err,
            "cumulative_diff_sha256": "", "review_diff_sha256": "",
        }
    result: dict[str, Any] = {
        "diff": cumulative,
        "cumulative_diff": cumulative,
        "cumulative_diff_base": review_base,
        "cumulative_diff_head": candidate_sha,
        "cumulative_names": names,
        "cumulative_diff_sha256": hashlib.sha256(cumulative.encode("utf-8")).hexdigest(),
        "cumulative_diff_length": len(cumulative),
        "review_diff": "",
        "review_diff_base": last_reviewed_commit or "",
        "review_diff_head": candidate_sha,
        "round_names": [],
        "review_diff_sha256": "",
        "review_diff_length": 0,
    }
    if not last_reviewed_commit:
        result.update(
            review_diff_kind="first_review",
            review_diff_note="首次评审：无上次评审候选基准；累计 diff 为集成基线到当前候选。",
        )
        return result
    # Baseline must resolve as a commit and be an ancestor of the candidate.
    check = _git("cat-file", "-e", f"{last_reviewed_commit}^{{commit}}")
    anc = _git("merge-base", "--is-ancestor", last_reviewed_commit, candidate_sha)
    if check.returncode != 0 or anc.returncode != 0:
        result.update(
            review_diff_kind="invalid_baseline",
            review_diff_note="上次评审候选基准缺失、不是提交或不是当前候选祖先；拒绝静默按空增量评审。",
        )
        return result
    if last_reviewed_commit == candidate_sha:
        result.update(
            review_diff_kind="no_change",
            review_diff_note="本轮候选与上次评审候选相同：无代码增量；累计 diff 仍保留用于完整核对。",
        )
        return result
    names_proc = _git("diff", "--no-renames", "--name-only", "-z", last_reviewed_commit, candidate_sha, "--")
    round_names = [n for n in names_proc.stdout.split("\0") if n] if names_proc.returncode == 0 else []
    round_diff, round_err = _diff(last_reviewed_commit, candidate_sha, round_names)
    if round_err:
        result.update(
            review_diff_kind="invalid_baseline",
            review_diff_note="本轮增量 diff 计算失败：" + round_err,
        )
        return result
    result.update(
        review_diff=round_diff,
        round_names=round_names,
        review_diff_sha256=hashlib.sha256(round_diff.encode("utf-8")).hexdigest(),
        review_diff_length=len(round_diff),
        review_diff_kind="round_changes" if round_diff else "no_change",
        review_diff_note=(
            "本轮增量：上次评审候选到当前候选；累计 diff 仍为集成基线到当前候选。"
            if round_diff else "本轮无代码增量；累计 diff 仍保留。"
        ),
    )
    return result


def incremental_review_inputs(
    ledger: dict[str, Any],
    *,
    round_no: int,
    review_diff: str = "",
    diff_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    findings = ledger.get("findings") or []
    history = [
        {
            "finding_id": item.get("finding_id"),
            "status": item.get("status"),
            "disposition": item.get("disposition"),
            "contract_ref": item.get("contract_ref"),
            "relative_path": item.get("relative_path"),
            "text": item.get("text"),
            "resolved_round": item.get("resolved_round", 0),
            "resolution": item.get("resolution", ""),
        }
        for item in findings if isinstance(item, dict)
    ]
    meta = dict(diff_meta or {})
    if review_diff and not meta.get("review_diff"):
        meta["review_diff"] = review_diff
    return {
        "review_round": int(round_no),
        "incremental_review": bool(int(ledger.get("last_review_round") or 0) > 0),
        "review_history": history,
        "resolved_findings": [item for item in history if item.get("status") == "resolved"],
        "recheck_results": list((ledger.get("recheck_results") or [])),
        "review_diff": str(meta.get("review_diff") or review_diff or ""),
        "review_diff_base": str(meta.get("review_diff_base") or ""),
        "review_diff_head": str(meta.get("review_diff_head") or ""),
        "review_diff_kind": str(meta.get("review_diff_kind") or ""),
        "review_diff_note": str(meta.get("review_diff_note") or ""),
        "cumulative_diff": str(meta.get("cumulative_diff") or ""),
        "cumulative_diff_base": str(meta.get("cumulative_diff_base") or ""),
        "cumulative_diff_head": str(meta.get("cumulative_diff_head") or ""),
        "cumulative_diff_sha256": str(meta.get("cumulative_diff_sha256") or ""),
        "review_diff_sha256": str(meta.get("review_diff_sha256") or ""),
        "review_worklist": format_review_worklist(ledger),
    }
"""Stable finding identity, ledger merge and incremental review worklists.

Ported in spirit from Olympus4SWE B3 review hardening (MIT, Copyright (c)
2026 Yanxiang Zhang, fixed commit c955bf3943dec69715e7fedecdeadfb712c2252e),
rewritten for HexaGraph's task/contract/evidence model.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

from app.schemas.review_repair import normalize_legacy_requirement_ref

LEDGER_SCHEMA_VERSION = 1
_LINE_SUFFIX = re.compile(r":\d+(?:-\d+)?$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _digest(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _clean(value: Any, limit: int = 2000) -> str:
    return str(value or "").strip()[:limit]


def _anchor_key(relative_path: str, location: str) -> str:
    loc = _clean(location, 300)
    loc = _LINE_SUFFIX.sub("", loc)
    loc = re.sub(r"\s+", " ", loc).strip()
    return f"{_clean(relative_path, 300)}|{loc}"


def _occurrence_key(text: str, expected: str, actual: str) -> str:
    # Expected/actual are the stable observable behavior; text is only a
    # fallback for legacy findings that have no structured details.
    basis = [expected.strip(), actual.strip()]
    if not any(basis):
        basis = [re.sub(r"\s+", " ", text).strip()]
    return _digest(basis)[:16]


def finding_identity_key(
    task_code: str,
    finding: dict[str, Any],
    *,
    contract_ref: str,
    relative_path: str,
    anchor_key: str,
    occurrence_key: str,
    check_id: str = "",
) -> str:
    payload = {
        "task": task_code,
        "contract": contract_ref,
        "path": relative_path,
        "anchor": anchor_key,
        "occurrence": occurrence_key,
        "check_id": check_id,
    }
    return _digest(payload)


def empty_ledger(task_code: str) -> dict[str, Any]:
    return {
        "schema_version": LEDGER_SCHEMA_VERSION,
        "task_code": task_code,
        "candidate_commit": "",
        "integration_sha": "",
        "review_base": "",
        "contract_fingerprint": "",
        "findings": [],
        "finding_aliases": {},
        "last_review_round": 0,
        "last_reviewed_commit": "",
        "legacy": False,
        "corrupt": False,
    }


def normalize_ledger(
    raw: Any,
    *,
    task_code: str,
    legacy_issues: list[dict[str, Any]] | None = None,
    round_no: int = 0,
) -> dict[str, Any]:
    """Load a persisted ledger without inventing closure or dropping evidence.

    Missing or empty ledgers are valid old snapshots.  Structurally corrupt
    payloads are retained and marked ``corrupt`` so callers fail closed and
    require human attention instead of pretending nothing is open.
    """
    if not isinstance(raw, dict):
        if raw is not None:
            ledger = empty_ledger(task_code)
            ledger["corrupt"] = True
            ledger["raw"] = str(raw)[:2000]
            return ledger
        ledger = empty_ledger(task_code)
    else:
        ledger = empty_ledger(task_code)
        ledger.update({k: v for k, v in raw.items() if k in ledger})
        findings = raw.get("findings")
        if findings is not None and not isinstance(findings, list):
            ledger["corrupt"] = True
            ledger["findings"] = []
        elif isinstance(findings, list):
            ledger["findings"] = [dict(item) for item in findings if isinstance(item, dict)]
        aliases = raw.get("finding_aliases")
        ledger["finding_aliases"] = dict(aliases) if isinstance(aliases, dict) else {}
    if not ledger["findings"] and legacy_issues:
        ledger["legacy"] = True
        for issue in legacy_issues:
            if not isinstance(issue, dict):
                continue
            item = normalize_finding(issue, task_code=task_code, round_no=round_no or 1, legacy=True)
            if item.get("text") or item.get("contract_ref"):
                ledger["findings"].append(item)
    return ledger


def normalize_finding(
    raw: Any,
    *,
    task_code: str,
    round_no: int,
    contract_resolution: dict[str, Any] | None = None,
    relative_path: str = "",
    contract_fingerprint: str = "",
    candidate_commit: str = "",
    integration_sha: str = "",
    review_base: str = "",
    legacy: bool = False,
    existing: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    data = raw.model_dump(mode="json") if hasattr(raw, "model_dump") else dict(raw or {})
    data = normalize_legacy_requirement_ref(data)
    text = _clean(data.get("text"))
    contract_ref = _clean(data.get("contract_ref"), 300)
    resolution = contract_resolution or {}
    if resolution.get("normalized_ref"):
        contract_ref = str(resolution["normalized_ref"])
    rel = _clean(relative_path or data.get("relative_path"), 500)
    location = _clean(data.get("location"), 500)
    expected = _clean(data.get("expected"))
    actual = _clean(data.get("actual"))
    anchor = _anchor_key(rel, location)
    occurrence = _occurrence_key(text, expected, actual)
    check_id = _clean(data.get("approved_check_id"), 200)
    identity_key = finding_identity_key(
        task_code, data, contract_ref=contract_ref, relative_path=rel,
        anchor_key=anchor, occurrence_key=occurrence, check_id=check_id,
    )
    finding_id = ""
    possible_duplicate_of = ""
    for prior in existing or []:
        if not isinstance(prior, dict) or not prior.get("finding_id"):
            continue
        if prior.get("identity_key") == identity_key:
            finding_id = str(prior["finding_id"])
            break
    if not finding_id and existing:
        # Legacy findings without identity_key: merge only exact text+path+ref.
        for prior in existing:
            if (
                str(prior.get("text") or "") == text
                and str(prior.get("relative_path") or "") == rel
                and str(prior.get("contract_ref") or "") == contract_ref
            ):
                finding_id = str(prior.get("finding_id") or "")
                break
    if not finding_id:
        finding_id = "RF-" + _digest(
            {"task": task_code, "identity": identity_key, "round": round_no if legacy else 0}
        )[:16]
        # Ambiguous matches with same identity key but distinct occurrence are
        # not automatically merged by callers; record possible duplicate when
        # an existing open finding shares the same anchor but different text.
        for prior in existing or []:
            if (
                prior.get("status", "open") in {"open", "reopened"}
                and prior.get("identity_key") != identity_key
                and prior.get("relative_path") == rel
                and prior.get("contract_ref") == contract_ref
                and prior.get("anchor_key") == anchor
            ):
                possible_duplicate_of = str(prior.get("finding_id") or "")
                break
    dispositions = data.get("disposition")
    status = str(data.get("status") or "open")
    if status not in {"open", "resolved", "dismissed", "accepted_risk", "reopened"}:
        status = "open"
    disposition = str(dispositions or "needs_evidence")
    if disposition not in {
        "reproducible_violation", "trusted_semantic_defect", "needs_evidence",
        "tool_failure", "non_blocking_advice", "out_of_scope_or_pending",
    }:
        disposition = "needs_evidence"
    evidence_items = []
    for item in data.get("evidence_items") or []:
        if hasattr(item, "model_dump"):
            evidence_items.append(item.model_dump(mode="json"))
        elif isinstance(item, dict):
            evidence_items.append(dict(item))
    return {
        "finding_id": finding_id,
        "text": text,
        "blocking": bool(data.get("blocking", False)),
        "kind": _clean(data.get("kind"), 40) or "缺陷",
        "rule_id": _clean(data.get("rule_id"), 100),
        "contract_ref": contract_ref,
        "requirement_ref": contract_ref,
        "source_ref_alias": _clean(data.get("source_ref_alias"), 300),
        "expected": expected,
        "actual": actual,
        "location": location,
        "relative_path": rel,
        "approved_check_id": check_id,
        "repro_command": data.get("repro_command"),
        "repro_status": "unverified_model_text_not_executed" if data.get("repro_command") else "",
        "evidence_refs": [str(x)[:500] for x in (data.get("evidence_refs") or [])[:12]],
        "evidence_items": evidence_items,
        "evidence_insufficient": bool(data.get("evidence_insufficient")),
        "disposition": disposition,
        "verification_status": str(data.get("verification_status") or "unverified"),
        "status": status,
        "resolution": str(data.get("resolution") or ""),
        "first_seen_round": int(data.get("first_seen_round") or round_no or 0),
        "last_seen_round": int(round_no or data.get("last_seen_round") or 0),
        "resolved_round": int(data.get("resolved_round") or 0),
        "contract_fingerprint": contract_fingerprint or str(data.get("contract_fingerprint") or ""),
        "candidate_commit": candidate_commit or str(data.get("candidate_commit") or ""),
        "integration_sha": integration_sha or str(data.get("integration_sha") or ""),
        "review_base": review_base or str(data.get("review_base") or ""),
        "verification_id": str(data.get("verification_id") or ""),
        "legacy": bool(legacy or data.get("legacy")),
        "possible_duplicate_of": possible_duplicate_of or str(data.get("possible_duplicate_of") or ""),
        "identity_key": identity_key,
        "anchor_key": anchor,
        "occurrence_key": occurrence,
        "history": list(data.get("history") or []),
    }


def merge_finding_updates(
    ledger: dict[str, Any],
    decisions: list[dict[str, Any]],
    *,
    round_no: int,
    candidate_commit: str,
    integration_sha: str,
    review_base: str,
    contract_fingerprint: str,
    verification_results: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    result = normalize_ledger(ledger, task_code=str(ledger.get("task_code") or ""))
    result["candidate_commit"] = candidate_commit
    result["integration_sha"] = integration_sha
    result["review_base"] = review_base
    result["contract_fingerprint"] = contract_fingerprint
    result["last_review_round"] = max(int(result.get("last_review_round") or 0), int(round_no))
    result["last_reviewed_commit"] = candidate_commit
    findings = {str(item.get("finding_id")): item for item in result["findings"] if item.get("finding_id")}
    verified_pass = {
        str(item.get("finding_id"))
        for item in (verification_results or [])
        if item.get("finding_id") and item.get("result_class") == "pass" and not item.get("stale")
    }
    for decision in decisions or []:
        fid = str(decision.get("finding_id") or "")
        finding = findings.get(fid)
        if finding is None:
            continue
        action = str(decision.get("action") or "unresolved")
        evidence = decision.get("evidence_items") or []
        valid = bool(decision.get("verified"))
        if action == "duplicate":
            target = findings.get(str(decision.get("duplicate_of") or ""))
            if target is not None and str(target.get("finding_id")) != fid:
                finding["duplicate_of"] = target["finding_id"]
                finding["status"] = "resolved"
                finding["resolution"] = "duplicate"
                finding["resolved_round"] = round_no
                finding["verification_status"] = "verified_duplicate"
                finding["history"].append({"round": round_no, "action": "duplicate", "duplicate_of": target["finding_id"], "at": _now()})
            else:
                finding["verification_status"] = "invalid_duplicate"
                finding["history"].append({"round": round_no, "action": "invalid_duplicate", "at": _now()})
        elif action == "resolved":
            if valid or fid in verified_pass:
                finding["status"] = "resolved"
                finding["resolution"] = "verified"
                finding["resolved_round"] = round_no
                finding["verification_status"] = "verified"
                finding["disposition"] = finding.get("disposition") or "trusted_semantic_defect"
                finding["history"].append({"round": round_no, "action": "resolved", "evidence_count": len(evidence), "at": _now()})
            else:
                finding["status"] = "open"
                finding["verification_status"] = "needs_evidence"
                finding["history"].append({"round": round_no, "action": "invalid_resolved", "at": _now()})
        elif action == "reopened":
            finding["status"] = "reopened"
            finding["resolution"] = ""
            finding["resolved_round"] = 0
            finding["verification_status"] = "reopened"
            finding["history"].append({"round": round_no, "action": "reopened", "at": _now()})
        else:
            if finding.get("status") not in {"resolved", "dismissed", "accepted_risk"}:
                finding["status"] = "open"
            finding["history"].append({"round": round_no, "action": "unresolved", "at": _now()})
    result["findings"] = list(findings.values())
    return result


def format_review_worklist(ledger: dict[str, Any], *, include_closed: bool = False) -> list[dict[str, Any]]:
    items = []
    for finding in ledger.get("findings") or []:
        if not isinstance(finding, dict):
            continue
        status = str(finding.get("status") or "open")
        if not include_closed and status in {"resolved", "dismissed", "accepted_risk"}:
            continue
        def known_or_unknown(value: Any) -> str:
            text = str(value or "").strip()
            return text if text else "未知"
        items.append({
            "finding_id": finding.get("finding_id"),
            "text": finding.get("text"),
            "blocking": bool(finding.get("blocking", False)),
            "status": status,
            "disposition": finding.get("disposition"),
            "verification_status": finding.get("verification_status") or "unverified",
            "contract_ref": known_or_unknown(finding.get("contract_ref")),
            "relative_path": known_or_unknown(finding.get("relative_path")),
            "location": known_or_unknown(finding.get("location")),
            "expected": known_or_unknown(finding.get("expected")),
            "actual": known_or_unknown(finding.get("actual")),
            "evidence_items": finding.get("evidence_items") or [],
            "evidence_refs": finding.get("evidence_refs") or [],
            "evidence_unknown": not bool(finding.get("evidence_items") or finding.get("evidence_refs")),
            "approved_check_id": finding.get("approved_check_id"),
            "first_seen_round": finding.get("first_seen_round", 0),
            "legacy": bool(finding.get("legacy")),
            "possible_duplicate_of": finding.get("possible_duplicate_of") or "",
        })
    priority = {"reproducible_violation": 0, "trusted_semantic_defect": 1, "needs_evidence": 2,
                "tool_failure": 3, "out_of_scope_or_pending": 4, "non_blocking_advice": 5}
    items.sort(key=lambda item: (
        0 if item.get("blocking") else 1,
        priority.get(str(item.get("disposition")), 9),
        str(item.get("finding_id") or ""),
    ))
    return items


def open_blocking_findings(ledger: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        item for item in (ledger.get("findings") or [])
        if isinstance(item, dict)
        and item.get("status") in {"open", "reopened"}
        and item.get("disposition") not in {"non_blocking_advice", "out_of_scope_or_pending"}
    ]

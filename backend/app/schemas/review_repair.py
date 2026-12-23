"""Structured review/repair protocol models (Round 11A).

These models are additive and backwards compatible with the legacy CodeIssue
and CodeReview payloads.  Model-authored fields are evidence suggestions only;
the platform ledger owns dispositions, verification and closure.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

EvidenceKind = Literal[
    "candidate_span",
    "diff_hunk",
    "command_result",
    "contract_clause",
    "http_observation",
]
Disposition = Literal[
    "reproducible_violation",
    "trusted_semantic_defect",
    "needs_evidence",
    "tool_failure",
    "non_blocking_advice",
    "out_of_scope_or_pending",
]
FindingStatus = Literal["open", "resolved", "dismissed", "accepted_risk", "reopened"]


class EvidenceItem(BaseModel):
    kind: EvidenceKind
    candidate_commit: str = ""
    integration_sha: str = ""
    review_base: str = ""
    contract_fingerprint: str = ""
    path: str = ""
    relative_path: str = ""
    start_line: int = 0
    end_line: int = 0
    excerpt: str = ""
    excerpt_sha256: str = ""
    base_commit: str = ""
    old_start: int = 0
    old_end: int = 0
    new_start: int = 0
    new_end: int = 0
    hunk_sha256: str = ""
    check_id: str = ""
    check_digest: str = ""
    result_id: str = ""
    result_class: str = ""
    output_sha256: str = ""
    ref: str = ""
    summary: str = ""


class FindingDecision(BaseModel):
    finding_id: str
    action: Literal["resolved", "unresolved", "reopened", "duplicate"]
    summary: str = ""
    evidence_items: list[EvidenceItem] = Field(default_factory=list)
    duplicate_of: str = ""


class IssueResult(BaseModel):
    finding_id: str
    resolution: Literal["fixed", "disputed", "not_applicable", "unresolved"] = "unresolved"
    summary: str = ""
    evidence_refs: list[str] = Field(default_factory=list)
    evidence_items: list[EvidenceItem] = Field(default_factory=list)
    files: list[str] = Field(default_factory=list)


class FindingAdjudication(BaseModel):
    finding_id: str = ""
    action: Literal[
        "accept_risk",
        "dismiss",
        "supply_evidence",
        "request_contract_change",
        "retry",
    ] = "retry"
    reason: str = ""
    evidence_items: list[EvidenceItem] = Field(default_factory=list)
    reason_summary: str = ""


class ContractRefResolution(BaseModel):
    status: Literal["valid", "unrelated", "unknown"] = "unknown"
    normalized_ref: str = ""
    base_ref: str = ""
    clause: str = ""
    reason: str = ""
    entry: dict[str, Any] | None = None


class VerificationRecordV2(BaseModel):
    verification_id: str = ""
    finding_id: str = ""
    task_code: str = ""
    check_id: str = ""
    check_digest: str = ""
    candidate_commit: str = ""
    tree_hash: str = ""
    integration_sha: str = ""
    review_base: str = ""
    contract_fingerprint: str = ""
    path: str = ""
    result_class: Literal[
        "assertion_failure",
        "pass",
        "environment_failure",
        "timeout",
        "invalid_probe",
        "parse_failure",
    ] = "parse_failure"
    stale: bool = False
    conjecture: bool = False
    fingerprint: str = ""
    exit_code: int | None = None
    output_excerpt: str = ""
    result_id: str = ""
    recorded_at: str = ""


def normalize_legacy_requirement_ref(data: dict[str, Any]) -> dict[str, Any]:
    """Map B3-style requirement_ref to local contract_ref without dropping it."""
    result = dict(data)
    if not str(result.get("contract_ref") or "").strip():
        alias = str(result.get("requirement_ref") or result.get("source_ref_alias") or "").strip()
        if alias:
            result["contract_ref"] = alias
            result["source_ref_alias"] = str(result.get("source_ref_alias") or alias)
    return result

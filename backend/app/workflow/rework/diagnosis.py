"""Diagnosis assembly, taxonomy and validation (RW-04).

The model only proposes a structured diagnosis.  This module:

* freezes the failure context (baseline, attempt, check, evidence);
* distinguishes dependency wait, real Git conflict, provider rate limit,
  application HTTP 500 and local environment failure;
* validates every entry/target against facts of the *current* run, so a model
  cannot invent a SPEC item, task or artefact and have it auto-executed.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from pydantic import ValidationError

from app.schemas.rework import ArtifactRef, DiagnosisRecord, DiagnosisSubmit, ProblemRecord

DIAGNOSIS_PROFILE = {
    "profile_id": "rework_diagnosis_v1",
    "output_schema": "DiagnosisSubmit",
    "prompt_key": "rework/diagnosis",
    "max_output_repairs": 1,
}

FAILURE_CATEGORIES = (
    "implementation_mismatch",
    "design_gap",
    "spec_ambiguity",
    "plan_gap",
    "test_assertion_wrong",
    "model_rate_limit",
    "model_connection",
    "application_http_500",
    "git_conflict",
    "dependency_wait",
    "local_environment",
    "unknown",
)

_CATEGORY_ROUTE_HINT = {
    "implementation_mismatch": "task_repair",
    "design_gap": "design_change",
    "spec_ambiguity": "spec_change",
    "plan_gap": "plan_rework",
    "test_assertion_wrong": "test_repair",
    "model_rate_limit": "environment_retry",
    "model_connection": "environment_retry",
    "local_environment": "environment_retry",
    "git_conflict": "merge_resolution",
    "dependency_wait": "wait_dependency",
    "application_http_500": "manual_triage",
    "unknown": "manual_triage",
}

_RETRYABLE = {"model_rate_limit", "model_connection", "local_environment"}


class DiagnosisInvalid(ValueError):
    """The structured diagnosis does not match the run; HTTP 422."""


@dataclass(frozen=True)
class RunFacts:
    """Facts copied from the current run; validation only reads this object."""

    run_id: str
    task_codes: set[str] = field(default_factory=set)
    spec_items: set[str] = field(default_factory=set)
    design_items: set[str] = field(default_factory=set)
    plan_tasks: set[str] = field(default_factory=set)
    checks: set[str] = field(default_factory=set)
    modules: set[str] = field(default_factory=set)
    files: set[str] = field(default_factory=set)
    discussion_items: set[str] = field(default_factory=set)
    active_attempt: str = ""
    baseline_hashes: dict[str, str] = field(default_factory=dict)
    observed_commit: str = ""
    policy_version: str = "1"


def facts_from_run(run: Any) -> RunFacts:
    """Build an allowlisted fact view; unknown attributes stay empty."""
    tasks = getattr(run, "tasks", None) or {}
    artifacts = getattr(run, "artifacts", None) or {}
    spec = artifacts.get("spec") or {}
    design = artifacts.get("design") or {}
    plan = artifacts.get("plan") or {}
    spec_items = {
        str(item.get("code"))
        for item in (spec.get("features") or []) + (spec.get("nonfunc") or [])
        if isinstance(item, dict) and item.get("code")
    }
    design_items = {
        str(item.get("code") or item.get("id"))
        for key in ("interfaces", "modules", "data", "states")
        for item in (design.get(key) or [])
        if isinstance(item, dict) and (item.get("code") or item.get("id"))
    }
    plan_tasks = {
        str(item.get("code"))
        for item in (plan.get("tasks") or [])
        if isinstance(item, dict) and item.get("code")
    }
    files: set[str] = set()
    checks: set[str] = set()
    modules: set[str] = set()
    active_attempt = ""
    for code, task in tasks.items():
        card = (task or {}).get("card") or {}
        files.update(str(item) for item in (card.get("write_set") or []))
        files.update(str(item) for item in (card.get("outputs") or []))
        if card.get("module"):
            modules.add(str(card["module"]))
        for index, check in enumerate(card.get("acceptance") or []):
            checks.add(f"{code}:{index}")
            checks.add(str((check or {}).get("from_criterion") or ""))
        attempt = (task or {}).get("attempt") or {}
        if attempt.get("attempt_id"):
            active_attempt = str(attempt["attempt_id"])
    from app.execution.run_profile import run_approved_baseline_hashes

    try:
        baselines = dict(run_approved_baseline_hashes(run))
    except Exception:  # noqa: BLE001 - facts must stay total
        baselines = {}
    return RunFacts(
        run_id=str(getattr(run, "id", "")),
        task_codes={str(code) for code in tasks},
        spec_items=spec_items,
        design_items=design_items,
        plan_tasks=plan_tasks,
        checks={item for item in checks if item},
        modules=modules or {str(code) for code in tasks},
        files=files,
        discussion_items={
            str(item)
            for item in (artifacts.get("discussion_items") or [])
            if item
        }
        | ({str(artifacts["discussion_session_id"])} if artifacts.get("discussion_session_id") else set()),
        active_attempt=active_attempt,
        baseline_hashes=baselines,
        observed_commit=str(artifacts.get("observed_commit") or ""),
    )


def classify_failure_signal(
    *,
    text: str = "",
    status_code: int | None = None,
    exception_name: str = "",
    source: str = "app",
) -> dict[str, Any]:
    """Deterministic taxonomy; no confidence score is involved."""
    blob = f"{text} {exception_name}".lower()
    category = "unknown"
    if status_code == 429 or "rate limit" in blob or "ratelimit" in blob or "too many requests" in blob:
        category = "model_rate_limit"
    elif "conflict" in blob and ("git" in blob or "merge" in blob or "rebase" in blob):
        category = "git_conflict"
    elif "dependency" in blob or "waiting on" in blob or "upstream" in blob:
        category = "dependency_wait"
    elif status_code is not None and status_code >= 500 and source == "app":
        category = "application_http_500"
    elif status_code in {401, 403}:
        category = "model_connection"
    elif status_code in {502, 503} or "connection" in blob or "network" in blob:
        category = "model_connection"
    elif status_code in {408, 504} or "timeout" in blob or "timed out" in blob:
        category = "local_environment"
    elif "assert" in blob or "expected" in blob and "actual" in blob:
        category = "test_assertion_wrong"
    elif "missing interface" in blob or "design" in blob and "missing" in blob:
        category = "design_gap"
    elif "ambiguous" in blob or "unclear" in blob:
        category = "spec_ambiguity"
    elif "plan" in blob and ("missing dependency" in blob or "write_set" in blob):
        category = "plan_gap"
    elif status_code is None and ("implementation" in blob or "violat" in blob):
        category = "implementation_mismatch"
    hint = _CATEGORY_ROUTE_HINT[category]
    return {
        "category": category,
        "route_hint": hint,
        "retryable": category in _RETRYABLE,
        # Application HTTP 500 is a business/implementation signal, never an
        # environment retry, even though both look like "500" in logs.
        "is_environment": category in {"model_rate_limit", "model_connection", "local_environment"},
        "evidence": text[:2000],
    }


def signature_for(*, category: str, check_id: str = "", detail: str = "") -> str:
    canonical = re.sub(r"\s+", " ", f"{category}|{check_id}|{detail}".strip().lower())
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def repeated_signature(signatures: Iterable[str], limit: int = 3) -> tuple[bool, int]:
    counts: dict[str, int] = {}
    maximum = 0
    for signature in signatures:
        counts[signature] = counts.get(signature, 0) + 1
        maximum = max(maximum, counts[signature])
    return maximum >= limit, maximum


def validate_diagnosis(diagnosis: DiagnosisRecord, facts: RunFacts) -> list[str]:
    errors: list[str] = []
    if not diagnosis.facts:
        errors.append("diagnosis.facts must not be empty")
    for ref in diagnosis.target_candidates:
        errors.extend(_validate_ref(ref, facts))
    if diagnosis.candidate_kind == "implementation_defect" and not any(
        ref.kind == "task" for ref in diagnosis.target_candidates
    ):
        errors.append("implementation_defect requires at least one task target")
    return errors


def _validate_ref(ref: ArtifactRef, facts: RunFacts) -> list[str]:
    allowed: dict[str, set[str]] = {
        "task": facts.task_codes,
        "SPEC": facts.spec_items,
        "DESIGN": facts.design_items,
        "PLAN": facts.plan_tasks,
        "check": facts.checks,
        "file": facts.files,
        "module": facts.modules,
        "discussion": facts.discussion_items,
    }
    known = allowed.get(ref.kind, set())
    if ref.id not in known:
        # A PLAN ref may name the plan itself; a check ref may be task:index.
        if ref.kind == "PLAN" and ref.id in {"PLAN", facts.run_id}:
            return []
        if ref.kind == "check" and any(ref.id.startswith(f"{code}:") for code in facts.task_codes):
            return []
        return [f"target {ref.kind}:{ref.id} does not belong to run {facts.run_id}"]
    return []


def parse_diagnosis(
    raw: dict[str, Any], *, problem: ProblemRecord, facts: RunFacts
) -> DiagnosisRecord:
    try:
        submitted = DiagnosisSubmit.model_validate(raw)
    except ValidationError as exc:
        raise DiagnosisInvalid(str(exc)) from exc
    if problem.run_id and facts.run_id and problem.run_id != facts.run_id:
        raise DiagnosisInvalid(
            f"problem run {problem.run_id} does not belong to current run {facts.run_id}"
        )
    diagnosis = DiagnosisRecord(
        problem_id=problem.problem_id,
        candidate_kind=submitted.candidate_kind,
        violations=list(submitted.violations),
        target_candidates=list(submitted.target_candidates),
        facts=list(submitted.facts),
        unknowns=list(submitted.unknowns),
        suggested_route=submitted.suggested_route,
        model_ref=submitted.model_ref,
        bot_id=submitted.bot_id,
        policy_version=submitted.policy_version,
    )
    errors = validate_diagnosis(diagnosis, facts)
    if errors:
        raise DiagnosisInvalid("; ".join(errors))
    return diagnosis


def build_diagnosis_context(
    problem: ProblemRecord,
    facts: RunFacts,
    *,
    task_cards: dict[str, Any] | None = None,
    allowed_files: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Allowlisted context for the domain role; never whole project snapshots."""
    files = set(allowed_files or ())
    cards = task_cards or {}
    targets = [ref.model_dump(mode="json") for ref in problem.source_refs]
    related = {
        code: cards[code]
        for code in {ref.id for ref in problem.source_refs if ref.kind == "task"}
        if code in cards
    }
    return {
        "profile": DIAGNOSIS_PROFILE,
        "problem": {
            "problem_id": problem.problem_id,
            "run_id": problem.run_id,
            "kind": problem.kind,
            "workflow_state": problem.workflow_state,
            "detail": problem.detail,
            "signature": problem.signature,
        },
        "source_refs": targets,
        "source_attempt": problem.source_attempt or facts.active_attempt,
        "baseline_hashes": dict(problem.baseline_hashes or facts.baseline_hashes),
        "observed_commit": problem.observed_commit or facts.observed_commit,
        "evidence_refs": list(problem.evidence_refs),
        "task_cards": related,
        "known_targets": {
            "tasks": sorted(facts.task_codes),
            "spec_items": sorted(facts.spec_items),
            "design_items": sorted(facts.design_items),
            "checks": sorted(facts.checks),
        },
        "allowed_files": sorted(files),
    }


def role_for_kind(kind: str) -> str:
    return {
        "implementation_defect": "coder",
        "design_gap": "architect",
        "design_ambiguity": "architect",
        "spec_ambiguity": "product_owner",
        "plan_gap": "planner",
        "test_defect": "tester",
        "environment_failure": "operator",
        "merge_conflict": "integrator",
        "dependency_wait": "planner",
        "discussion_dispute": "moderator",
    }.get(kind, "owner")


__all__ = [
    "DIAGNOSIS_PROFILE",
    "DiagnosisInvalid",
    "FAILURE_CATEGORIES",
    "RunFacts",
    "build_diagnosis_context",
    "classify_failure_signal",
    "facts_from_run",
    "parse_diagnosis",
    "repeated_signature",
    "role_for_kind",
    "signature_for",
    "validate_diagnosis",
]
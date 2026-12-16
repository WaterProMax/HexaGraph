"""Classify task progress from recorded evidence. Model claims are not progress."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ProgressEvidence:
    tests_passed_delta: int = 0
    failing_tests_delta: int = 0
    new_verified_outputs: int = 0
    review_blockers_delta: int = 0
    acceptance_met_delta: int = 0
    env_fixed: bool = False
    agent_claim_only: bool = False
    lines_changed_only: bool = False
    deleted_failing_tests: bool = False
    lowered_acceptance: bool = False
    skipped_checks: bool = False
    same_span_rewrites: int = 0
    environment_blocked: bool = False
    plan_gap: bool = False
    write_set_blocked: bool = False
    repeated_signature: bool = False
    tests_skipped_delta: int = 0
    tests_todo_delta: int = 0

    @classmethod
    def from_mapping(cls, raw: dict | None) -> "ProgressEvidence":
        data = raw if isinstance(raw, dict) else {}
        values = {}
        for name, field in cls.__dataclass_fields__.items():
            default = field.default
            incoming = data.get(name, default)
            if isinstance(default, bool):
                values[name] = incoming if isinstance(incoming, bool) else default
            elif isinstance(default, int):
                values[name] = incoming if isinstance(incoming, int) and not isinstance(incoming, bool) else default
            else:
                values[name] = incoming
        return cls(**values)


def classify_progress(evidence: ProgressEvidence) -> str:
    """Return progressing, uncertain, stalled, or blocked."""
    if evidence.environment_blocked:
        return "blocked"
    if (
        evidence.deleted_failing_tests
        or evidence.lowered_acceptance
        or evidence.skipped_checks
        or evidence.agent_claim_only
        or evidence.lines_changed_only
        or evidence.same_span_rewrites >= 2
        or evidence.repeated_signature
        or evidence.plan_gap
        or evidence.write_set_blocked
    ):
        return "stalled"
    # A failure that merely became skipped or todo is not a pass.
    if (
        (evidence.tests_skipped_delta > 0 or evidence.tests_todo_delta > 0)
        and evidence.tests_passed_delta <= 0
        and evidence.new_verified_outputs <= 0
        and evidence.acceptance_met_delta <= 0
        and evidence.review_blockers_delta >= 0
    ):
        return "stalled"
    improved = (
        evidence.tests_passed_delta > 0
        or evidence.failing_tests_delta < 0
        or evidence.new_verified_outputs > 0
        or evidence.review_blockers_delta < 0
        or evidence.acceptance_met_delta > 0
        or evidence.env_fixed
    )
    if improved:
        return "progressing"
    return "uncertain"


def _fingerprint_raw(progress: dict[str, Any], source_attempt: str) -> str:
    return "|".join([
        str(progress.get("pass_seen") or 0),
        str(progress.get("fail_seen") or 0),
        str(progress.get("tests_seen") or 0),
        str(progress.get("skipped_seen") or 0),
        str(progress.get("todo_seen") or 0),
        str(progress.get("blockers_seen") or 0),
        str(progress.get("acceptance_met_delta") or 0),
        "1" if progress.get("deleted_failing_tests") else "0",
        "1" if progress.get("skipped_checks") else "0",
        source_attempt,
    ])


def evidence_fingerprint(task: dict[str, Any]) -> str:
    """Identity of the observation that produced the evidence. Later attempts do not rename it."""
    progress = task.get("budget_progress") if isinstance(task.get("budget_progress"), dict) else {}
    stored = str(progress.get("evidence_id") or "")
    if stored:
        return stored
    attempt = task.get("attempt") if isinstance(task.get("attempt"), dict) else {}
    source = str(progress.get("source_attempt_id") or attempt.get("attempt_id") or "")
    return hashlib.sha256(_fingerprint_raw(progress, source).encode()).hexdigest()[:16]


def _summary_counts(output: str) -> dict[str, int]:
    """Counts from a test-report line. Prose that merely contains '10 passed' is ignored."""
    counts: dict[str, int] = {}
    lowered = output.lower()
    for key, value in re.findall(r"^(?:#|ℹ)\s+(tests|pass|fail|skipped|todo)\s+(\d+)\s*$", lowered, re.MULTILINE):
        counts[key] = counts.get(key, 0) + int(value)
    for line in lowered.splitlines():
        if not re.match(r"\s*\d+\s+(passed|failed|error|skipped|warning)\b", line):
            continue
        for key, pattern in (("pass", r"(\d+)\s+passed\b"), ("fail", r"(\d+)\s+failed\b"), ("skipped", r"(\d+)\s+skipped\b"), ("errors", r"(\d+)\s+errors?\b")):
            if key in counts:
                continue
            found = re.search(pattern, line)
            if found:
                counts[key] = int(found.group(1))
    return counts


def record_attempt_evidence(
    task: dict[str, Any],
    output: str,
    *,
    blocking_issues: int | None = None,
    accepted: bool = False,
    skipped_checks: bool = False,
) -> None:
    """Store only counts parsed from command output. Agent claims are ignored."""
    previous = task.get("budget_progress") if isinstance(task.get("budget_progress"), dict) else {}
    counts = _summary_counts(output)
    prev_pass = int(previous.get("pass_seen") or 0)
    prev_fail = int(previous.get("fail_seen") or 0)
    prev_blockers = previous.get("best_blockers", previous.get("blockers_seen"))
    best_pass = int(previous.get("best_pass", prev_pass))
    best_fail = int(previous.get("best_fail", prev_fail))
    accepted_before = bool(previous.get("accepted_seen") or previous.get("acceptance_met_delta"))
    prev_skipped = int(previous.get("skipped_seen") or 0)
    prev_todo = int(previous.get("todo_seen") or 0)
    passed_now = counts.get("pass", prev_pass)
    failed_now = counts.get("fail", prev_fail)
    skipped_now = counts.get("skipped", prev_skipped)
    todo_now = counts.get("todo", prev_todo)
    errors_now = counts.get("errors", int(previous.get("errors_seen") or 0))
    tests_now: int | None = None
    if "tests" in counts:
        tests_now = counts["tests"]
    elif any(key in counts for key in ("pass", "fail", "skipped", "errors")):
        tests_now = passed_now + failed_now + skipped_now + errors_now
    prev_baseline = previous.get("tests_max_seen")
    if not isinstance(prev_baseline, int):
        prev_baseline = previous.get("tests_seen") if isinstance(previous.get("tests_seen"), int) else 0
    baseline = max(int(prev_baseline or 0), tests_now or 0)
    deleted = tests_now is not None and baseline > 0 and tests_now < baseline
    blockers_now = blocking_issues if blocking_issues is not None else previous.get("blockers_seen")
    better_review = blocking_issues is not None and prev_blockers is not None and blocking_issues < prev_blockers
    best_blockers = blockers_now if prev_blockers is None or better_review else prev_blockers
    attempt = task.get("attempt") if isinstance(task.get("attempt"), dict) else {}
    source_attempt = str(attempt.get("attempt_id") or previous.get("source_attempt_id") or "")
    output_sha = hashlib.sha256(output.strip().encode()).hexdigest()[:16]
    if previous.get("output_sha") == output_sha and str(previous.get("source_attempt_id") or "") == source_attempt:
        # The same command output was already recorded for this attempt (for
        # example before review and again at merge). Keep its deltas; only
        # refresh blockers and acceptance from the later observation.
        merged = dict(previous)
        if blocking_issues is not None:
            merged["blockers_seen"] = blocking_issues
            merged["best_blockers"] = best_blockers
        if better_review:
            merged["review_blockers_delta"] = blocking_issues - prev_blockers
        if accepted and not accepted_before:
            merged["acceptance_met_delta"] = 1
            merged["accepted_seen"] = True
        # A new or worse review must not re-key a previously consumed pass.
        if better_review or (accepted and not accepted_before):
            merged["evidence_id"] = hashlib.sha256(_fingerprint_raw(merged, source_attempt).encode()).hexdigest()[:16]
        task["budget_progress"] = merged
        return
    progress = {
        "tests_passed_delta": passed_now - best_pass if "pass" in counts else 0,
        "failing_tests_delta": failed_now - best_fail if "fail" in counts else 0,
        "best_pass": max(best_pass, passed_now),
        "best_fail": min(best_fail, failed_now) if previous else failed_now,
        "tests_skipped_delta": skipped_now - prev_skipped,
        "tests_todo_delta": todo_now - prev_todo,
        "review_blockers_delta": blocking_issues - prev_blockers if better_review else 0,
        "acceptance_met_delta": int(accepted and not accepted_before),
        "accepted_seen": accepted_before or accepted,
        "new_verified_outputs": 0,
        "env_fixed": bool(previous.get("environment_blocked")) and not skipped_checks and accepted,
        "skipped_checks": skipped_checks,
        "deleted_failing_tests": deleted,
        "pass_seen": passed_now,
        "fail_seen": failed_now,
        "skipped_seen": skipped_now,
        "todo_seen": todo_now,
        "errors_seen": errors_now,
        "tests_seen": tests_now if tests_now is not None else int(previous.get("tests_seen") or 0),
        "tests_max_seen": baseline,
        "blockers_seen": blockers_now,
        "best_blockers": best_blockers,
        "source_attempt_id": source_attempt,
        "output_sha": output_sha,
    }
    progress["evidence_id"] = hashlib.sha256(_fingerprint_raw(progress, source_attempt).encode()).hexdigest()[:16]
    task["budget_progress"] = progress

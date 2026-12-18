#!/usr/bin/env python3
"""Offline discussion-quality evaluation (3 dev + 2 holdout, N repeats).

The fixtures are frozen snapshots of proposal/spec text plus independent
post-review verdicts.  The gates are deterministic, so repeating the same
fixture produces identical values by design; ``--repeat`` is kept as the
aggregation frame for future model-backed fixtures (and for validating that
the gates are stable).  No model is called, so the script is safe for CI and
reproducible offline.

Usage:
    cd backend && uv run python ../scripts/eval_discussion.py
    cd backend && uv run python ../scripts/eval_discussion.py --repeat 3 --json
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.discussion.post_review import arbitrate, normalize_verdict  # noqa: E402
from app.discussion.spec_linter import (  # noqa: E402
    duplicate_feature_groups,
    extract_proposal_features,
    lint_synthesized_spec,
)

DEFAULT_FIXTURES = ROOT / "backend" / "tests" / "fixtures" / "discussion_eval"


def _jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def role_boundary_difference(proposals: list[dict]) -> float:
    """1 - average pairwise title-set Jaccard; higher means more distinct roles."""
    title_sets = []
    for proposal in proposals:
        body = str(proposal.get("body_md") or "")
        from app.discussion.spec_linter import feature_entries

        title_sets.append({entry["title"] for entry in feature_entries(body)})
    if len(title_sets) < 2:
        return 0.0
    distances = []
    for left in range(len(title_sets)):
        for right in range(left + 1, len(title_sets)):
            distances.append(1.0 - _jaccard(title_sets[left], title_sets[right]))
    return sum(distances) / len(distances) if distances else 0.0


def dimension_variance(ballots: list[dict]) -> float:
    """Mean population variance of each review dimension across ballots."""
    dimensions = ("value", "feasibility", "testability", "clarity")
    if not ballots:
        return 0.0
    variances = []
    for dimension in dimensions:
        scores = [
            float(ballot["scores"][dimension])
            for ballot in ballots
            if isinstance(ballot.get("scores"), dict)
            and dimension in ballot["scores"]
        ]
        if len(scores) < 2:
            variances.append(0.0)
            continue
        mean = sum(scores) / len(scores)
        variances.append(
            sum((score - mean) ** 2 for score in scores) / len(scores)
        )
    return sum(variances) / len(variances)


def evaluate_one(fixture: dict) -> dict:
    features = []
    for index, proposal in enumerate(fixture.get("proposals") or []):
        features.extend(
            extract_proposal_features(
                str(index),
                str(index),
                str(proposal.get("author_name") or f"bot-{index}"),
                str(proposal.get("body_md") or ""),
            )
        )
    lint = lint_synthesized_spec(
        str(fixture.get("spec") or ""),
        proposal_features=features,
        unresolved_dissent=list(fixture.get("unresolved_dissent") or []),
        resolved_dissent=list(fixture.get("resolved_dissent") or []),
        declared_dissent=list(fixture.get("declared_dissent") or []),
    )
    verdicts = [
        normalize_verdict(item, str(item.get("reviewer_bot_id") or ""))
        for item in fixture.get("post_review") or []
    ]
    arbitration = arbitrate(verdicts)
    duplicate_groups = duplicate_feature_groups(str(fixture.get("spec") or ""))
    review_metrics = fixture.get("review_metrics") or {}
    hollow = int(review_metrics.get("hollow_ballots") or 0)
    repaired = int(review_metrics.get("hollow_repaired") or 0)
    phase_tokens = {
        str(key): int(value)
        for key, value in (fixture.get("tokens_by_phase") or {}).items()
    }
    return {
        "linter_first_pass": 1 if lint.ok else 0,
        "lint_error_count": sum(1 for issue in lint.issues if issue.severity == "error"),
        "feature_coverage_blocked": sum(
            1 for issue in lint.issues if issue.code == "feature_coverage"
        ),
        "dedup_false_positive_groups": len(duplicate_groups),
        "post_review_blocked": 1 if arbitration.blocked else 0,
        "post_review_issue_count": len(arbitration.issues),
        "post_review_high_priority_notes": len(arbitration.high_priority_notes),
        "role_boundary_difference": role_boundary_difference(
            list(fixture.get("proposals") or [])
        ),
        "dimension_variance": dimension_variance(
            list(fixture.get("review_ballots") or [])
        ),
        "hollow_ballot_repair_rate": (
            repaired / hollow if hollow else 1.0
        ),
        "tokens_total": sum(phase_tokens.values()),
        "tokens_by_phase": phase_tokens,
        "elapsed_seconds": int(fixture.get("elapsed_seconds") or 0),
    }


def _distribution(values: list[float | int]) -> dict:
    values = [float(value) for value in values]
    return {
        "min": min(values),
        "median": statistics.median(values),
        "max": max(values),
    }


def evaluate(fixtures_dir: Path = DEFAULT_FIXTURES, repeat: int = 3) -> dict:
    fixtures = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(fixtures_dir.glob("*.json"))
    ]
    items = []
    for fixture in fixtures:
        runs = [evaluate_one(fixture) for _ in range(max(1, repeat))]
        metrics = {
            key: _distribution([run[key] for run in runs])
            for key in runs[0]
            if key not in {"tokens_by_phase"}
        }
        items.append(
            {
                "id": fixture.get("id"),
                "split": fixture.get("split"),
                "title": fixture.get("title"),
                "repeat": max(1, repeat),
                "metrics": metrics,
                "tokens_by_phase": runs[0]["tokens_by_phase"],
                "runs": runs,
            }
        )
    split_summary = {}
    for split in ("dev", "holdout"):
        subset = [item for item in items if item["split"] == split]
        if not subset:
            continue
        split_summary[split] = {
            key: statistics.median(
                [item["metrics"][key]["median"] for item in subset]
            )
            for key in (
                "linter_first_pass",
                "feature_coverage_blocked",
                "dedup_false_positive_groups",
                "post_review_blocked",
                "role_boundary_difference",
                "dimension_variance",
                "hollow_ballot_repair_rate",
            )
        }
    return {
        "fixtures_dir": str(fixtures_dir),
        "repeat": max(1, repeat),
        "items": items,
        "split_summary": split_summary,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, default=DEFAULT_FIXTURES)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--json", action="store_true", help="print raw JSON")
    parser.add_argument(
        "--assert-no-dedup-false-positives",
        action="store_true",
        help="fail when any fixture reports a duplicate-feature group",
    )
    args = parser.parse_args(argv)
    report = evaluate(args.fixtures, args.repeat)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for item in report["items"]:
            metrics = item["metrics"]
            print(
                f"[{item['split']}] {item['id']}: "
                f"linter={metrics['linter_first_pass']['median']:.2f} "
                f"coverage_blocked={metrics['feature_coverage_blocked']['median']:.2f} "
                f"dedup_fp={metrics['dedup_false_positive_groups']['median']:.2f} "
                f"post_review_blocked={metrics['post_review_blocked']['median']:.2f} "
                f"role_boundary={metrics['role_boundary_difference']['median']:.2f} "
                f"hollow_repair={metrics['hollow_ballot_repair_rate']['median']:.2f} "
                f"tokens={item['tokens_by_phase']}"
            )
        print("split medians:", json.dumps(report["split_summary"], ensure_ascii=False))
    if args.assert_no_dedup_false_positives and any(
        item["metrics"]["dedup_false_positive_groups"]["max"] > 0
        for item in report["items"]
    ):
        print("dedup false positives detected", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
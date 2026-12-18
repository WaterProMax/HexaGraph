from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "eval_discussion.py"


def _module():
    spec = importlib.util.spec_from_file_location("eval_discussion", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_eval_has_three_dev_and_two_holdout_fixtures() -> None:
    report = _module().evaluate(repeat=3)
    assert [item["split"] for item in report["items"]].count("dev") == 3
    assert [item["split"] for item in report["items"]].count("holdout") == 2
    assert report["repeat"] == 3
    assert all(len(item["runs"]) == 3 for item in report["items"])


def test_eval_reports_distributions_and_zero_dedup_false_positives() -> None:
    report = _module().evaluate(repeat=3)
    for item in report["items"]:
        metrics = item["metrics"]
        assert set(metrics["linter_first_pass"]) == {"min", "median", "max"}
        assert metrics["dedup_false_positive_groups"]["max"] == 0
        assert metrics["role_boundary_difference"]["min"] >= 0.0
        assert metrics["dimension_variance"]["median"] >= 0.0
    baseline = next(item for item in report["items"] if item["id"] == "dev-01-club-signup")
    assert baseline["metrics"]["linter_first_pass"]["median"] == 0.0
    assert baseline["metrics"]["dedup_false_positive_groups"]["median"] == 0.0


def test_eval_cli_passes_without_dedup_false_positives(capsys) -> None:
    module = _module()
    code = module.main(["--repeat", "3", "--json", "--assert-no-dedup-false-positives"])
    assert code == 0
    captured = capsys.readouterr()
    assert '"items"' in captured.out
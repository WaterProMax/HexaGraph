from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.execution import diff_gate, scope_paths


def test_scope_normalize_rejects_escapes_and_normalizes_separators() -> None:
    assert scope_paths.normalize_scope_path(".\\src\\app.py") == "src/app.py"
    assert scope_paths.normalize_scope_path("src/app.py/") == "src/app.py/"
    with pytest.raises(ValueError):
        scope_paths.normalize_scope_path("src/../outside.py")
    with pytest.raises(ValueError):
        scope_paths.normalize_scope_path("")
    with pytest.raises(ValueError):
        scope_paths.normalize_scope_path("/etc/passwd")
    with pytest.raises(ValueError):
        scope_paths.normalize_scope_path("C:\\Windows\\system.ini")
    with pytest.raises(ValueError):
        scope_paths.normalize_scope_path("../outside.py")


def test_scope_overlap_is_strict_glob_and_case_insensitive() -> None:
    assert scope_paths.paths_overlap("src/App.py", "src/app.py")
    assert scope_paths.paths_overlap("src/*.py", "src/a.py")
    assert not scope_paths.paths_overlap("src/*.py", "src/nested/a.py")
    assert scope_paths.paths_overlap("src/**/*.py", "src/nested/a.py")
    assert scope_paths.paths_overlap("src/*/page.tsx", "src/home/page.tsx")
    assert not scope_paths.paths_overlap("src/*/page.tsx", "src/home/other.tsx")
    assert not scope_paths.paths_overlap("frontend/**", "backend/**")
    assert scope_paths.paths_overlap("src/", "src/app.py")
    assert scope_paths.scopes_overlap(["src/*.py", "docs/x.md"], ["src/a.py", "README.md"]) == [
        ("src/*.py", "src/a.py")
    ]


def test_scope_overlap_handles_nested_globs_and_brackets() -> None:
    assert scope_paths.paths_overlap("src/[ab].ts", "src/a.ts")
    assert not scope_paths.paths_overlap("src/[ab].ts", "src/c.ts")
    assert scope_paths.paths_overlap("**/test_*.py", "backend/tests/test_x.py")
    assert not scope_paths.paths_overlap("src/*", "other/a.txt")


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_diff_gate_rejects_out_of_scope_add_delete_and_shows_path(tmp_path: Path) -> None:
    baseline = tmp_path / "baseline"
    candidate = tmp_path / "candidate"
    baseline.mkdir()
    candidate.mkdir()
    _write(baseline, "src/app.py", "print('v1')\n")
    _write(baseline, "src/keep.py", "KEEP = 1\n")
    (candidate / "src").mkdir(parents=True, exist_ok=True)
    _write(candidate, "src/app.py", "print('v2')\n")
    _write(candidate, "src/escape.py", "BAD = 1\n")
    result = diff_gate.check_diff_gate(
        baseline=baseline,
        candidate=candidate,
        write_set=["src/app.py"],
    )
    assert not result.ok
    by_path = {item.path: item for item in result.violations}
    assert "src/escape.py" in by_path and "outside-write-set" in by_path["src/escape.py"].reason
    assert "src/keep.py" in by_path and "outside-write-set" in by_path["src/keep.py"].reason
    assert result.changed_paths == ["src/app.py", "src/escape.py", "src/keep.py"]


def test_diff_gate_detects_rename_both_ends(tmp_path: Path) -> None:
    baseline = tmp_path / "baseline"
    candidate = tmp_path / "candidate"
    baseline.mkdir()
    candidate.mkdir()
    _write(baseline, "src/old.py", "VALUE = 1\n")
    _write(candidate, "src/new.py", "VALUE = 1\n")
    result = diff_gate.check_diff_gate(
        baseline=baseline,
        candidate=candidate,
        write_set=["src/new.py"],
    )
    assert not result.ok
    assert any(v.path == "src/old.py" and "outside-write-set" in v.reason for v in result.violations)
    assert any(change.kind == "added" and change.renamed_from == "src/old.py" for change in result.changes)


def test_diff_gate_rejects_symlink_escape_and_parent_symlink(tmp_path: Path) -> None:
    baseline = tmp_path / "baseline"
    candidate = tmp_path / "candidate"
    baseline.mkdir()
    candidate.mkdir()
    _write(baseline, "src/app.py", "ok\n")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret\n", encoding="utf-8")
    (candidate / "src").mkdir(parents=True, exist_ok=True)
    os.symlink(outside, candidate / "src/escape.py")
    result = diff_gate.check_diff_gate(
        baseline=baseline,
        candidate=candidate,
        write_set=["src/escape.py"],
    )
    assert not result.ok
    assert any(v.path == "src/escape.py" and v.reason == "symlink" for v in result.violations)


def test_diff_gate_rejects_test_deletion_and_weakening(tmp_path: Path) -> None:
    baseline = tmp_path / "baseline"
    candidate = tmp_path / "candidate"
    baseline.mkdir()
    candidate.mkdir()
    test_text = "def test_one():\n    assert 1 == 1\n\ndef test_two():\n    assert 2 == 2\n"
    _write(baseline, "tests/test_app.py", test_text)
    _write(candidate, "tests/test_app.py", "def test_one():\n    assert 1 == 1\n")
    result = diff_gate.check_diff_gate(
        baseline=baseline,
        candidate=candidate,
        write_set=["tests/test_app.py"],
    )
    assert not result.ok
    assert any(v.path == "tests/test_app.py" and "test-weakened" in v.reason for v in result.violations)


def test_diff_gate_allows_explicit_artifact_and_in_scope_test_add(tmp_path: Path) -> None:
    baseline = tmp_path / "baseline"
    candidate = tmp_path / "candidate"
    baseline.mkdir()
    candidate.mkdir()
    _write(baseline, "src/app.py", "ok\n")
    _write(candidate, "src/app.py", "ok2\n")
    _write(candidate, "tests/test_app.py", "def test_new():\n    assert True\n")
    _write(candidate, ".pytest_cache/README.md", "cache\n")
    _write(candidate, ".ruff_cache/0.17.3/index", "cache\n")
    _write(candidate, "src/__pycache__/nested.pyc", "cache\n")
    result = diff_gate.check_diff_gate(
        baseline=baseline,
        candidate=candidate,
        write_set=["src/app.py", "tests/test_app.py"],
        artifact_patterns=[".pytest_cache/", ".ruff_cache", "__pycache__", "*.pyc"],
    )
    assert result.ok, result.violations
    assert result.ignored == [".pytest_cache/README.md", ".ruff_cache/0.17.3/index", "src/__pycache__/nested.pyc"]


def test_diff_gate_is_unaffected_by_trailing_slash_and_rejects_dotdot(tmp_path: Path) -> None:
    baseline = tmp_path / "baseline"
    candidate = tmp_path / "candidate"
    baseline.mkdir()
    candidate.mkdir()
    _write(baseline, "src/app.py", "ok\n")
    _write(candidate, "src/app.py", "ok2\n")
    assert diff_gate.check_diff_gate(baseline=baseline, candidate=candidate, write_set=["src/"]).ok
    with pytest.raises(ValueError):
        diff_gate.check_diff_gate(baseline=baseline, candidate=candidate, write_set=["../bad"])

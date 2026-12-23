from __future__ import annotations

import os
from pathlib import Path

from app.docs.checks import check_task_graph, plan_preflight_diagnostics
from app.schemas.common import AcceptanceCheck, Budget
from app.schemas.docs import DesignDoc, SpecDoc, SpecItem, TaskCard, TaskGraph


def _card(code: str, kind: str, *, depends_on=None, outputs=None, write_set=None, cmd=None) -> TaskCard:
    return TaskCard.model_validate({
        "code": code, "title": code, "kind": kind, "module": "M1", "sources": ["F1"],
        "description": "d", "write_set": list(write_set or []), "outputs": list(outputs or []),
        "acceptance": [AcceptanceCheck(cmd=list(cmd or ["python", "-m", "pytest", "-q"]),
                                       pass_criteria="ok", from_criterion="F1")],
        "depends_on": list(depends_on or []), "points": 1, "priority": "P0",
        "role": "tester" if kind == "test" else "coder", "budget": Budget(),
    })


def _graph(tasks: list[TaskCard]) -> TaskGraph:
    return TaskGraph(tasks=tasks)


def _spec() -> SpecDoc:
    return SpecDoc(features=[SpecItem(code="F1", kind="功能", title="t", priority="P0",
                                      acceptance=["a"], sources=[])])
def _design() -> DesignDoc:
    return DesignDoc.model_validate({"modules": [{"code": "M1", "name": "m", "responsibility": "r",
                                                   "sources": ["F1"], "depends_on": [], "provides": [],
                                                   "data": []}], "interfaces": []})


def test_existing_file_current_task_and_transitive_predecessor_outputs_are_allowed(tmp_path: Path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_existing.py").write_text("def test_ok(): pass\n")
    graph = _graph([
        _card("T1", "impl", outputs=["src/a.py"], write_set=["src/a.py"],
              cmd=["python", "-m", "pytest", "tests/test_existing.py::test_ok"]),
        _card("T2", "test", depends_on=["T1"], outputs=["tests/test_b.py"],
              write_set=["tests/test_b.py"], cmd=["python", "-m", "pytest", "tests/test_b.py", "src/a.py"]),
    ])
    findings = plan_preflight_diagnostics(graph, tmp_path)
    assert not [f for f in findings if f["severity"] == "error"], findings
    assert check_task_graph(graph, _spec(), _design(), 20, repo_root=tmp_path) == []


def test_successor_sibling_and_unowned_paths_are_rejected_with_fix(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    graph = _graph([
        _card("T1", "impl", outputs=["src/a.py"], write_set=["src/a.py"],
              cmd=["python", "-m", "pytest", "tests/successor.py", "tests/sibling.py", "tests/missing.py"]),
        _card("T2", "test", depends_on=[] , outputs=["tests/successor.py"],
              write_set=["tests/successor.py"], cmd=["python", "-m", "pytest", "tests/successor.py"]),
        _card("T3", "test", depends_on=[], outputs=["tests/sibling.py"],
              write_set=["tests/sibling.py"], cmd=["python", "-m", "pytest", "tests/sibling.py"]),
    ])
    # Make T1 an explicit predecessor of T2 so only T2 is a successor, not a sibling.
    t1, t2, t3 = graph.tasks
    t2.depends_on = ["T1"]
    findings = plan_preflight_diagnostics(graph, repo)
    by_path = {f["path"]: f for f in findings if f["code"] == "missing_plan_output"}
    assert by_path["tests/successor.py"]["task"] == "T1"
    assert "successor" in by_path["tests/successor.py"]["reason"] or "非前置" in by_path["tests/successor.py"]["reason"]
    assert by_path["tests/sibling.py"]["task"] == "T1"
    assert by_path["tests/missing.py"]["task"] == "T1"
    assert all(f["allowed_fix"] for f in by_path.values())
    assert all(f["command"] for f in by_path.values())


def test_write_set_without_any_committed_output_is_a_revision_suggestion(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    graph = _graph([
        _card("T1", "impl", outputs=["src/a.py"], write_set=["src/a.py", "src/helper.py"]),
        _card("T2", "test", depends_on=["T1"], outputs=["tests/test_b.py"], write_set=["tests/test_b.py"]),
    ])
    findings = plan_preflight_diagnostics(graph, repo)
    suggestion = next(f for f in findings if f["code"] == "write_set_without_output")
    assert suggestion["task"] == "T1"
    assert suggestion["path"] == "src/helper.py"
    assert suggestion["severity"] == "suggestion"
    assert suggestion["allowed_fix"]


def test_missing_declarations_are_checked_without_repo_root(tmp_path: Path):
    graph = _graph([
        _card("T1", "impl", outputs=["src/a.py"], write_set=["src/a.py"],
              cmd=["python", "-m", "pytest", "tests/test_missing.py"]),
        _card("T2", "test", depends_on=["T1"], outputs=["tests/test_own.py"],
              write_set=["tests/test_own.py"], cmd=["python", "-m", "pytest", "tests/test_own.py"]),
    ])
    findings = plan_preflight_diagnostics(graph, None)
    assert [f["code"] for f in findings if f["severity"] == "error"] == ["missing_plan_output"]
    assert findings[0]["task"] == "T1"
    assert findings[0]["path"] == "tests/test_missing.py"
    assert any("计划预检失败" in error for error in check_task_graph(graph, _spec(), _design(), 20))


def test_existing_readonly_baseline_requires_readable_trusted_repo(tmp_path: Path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_existing.py").write_text("def test_ok(): pass\n")
    graph = _graph([
        _card("T1", "impl", outputs=["src/a.py"], write_set=["src/a.py"],
              cmd=["python", "-m", "pytest", "tests/test_existing.py::test_ok"]),
        _card("T2", "test", depends_on=["T1"], outputs=["tests/test_own.py"],
              write_set=["tests/test_own.py"], cmd=["python", "-m", "pytest", "tests/test_own.py"]),
    ])
    assert check_task_graph(graph, _spec(), _design(), 20, repo_root=repo) == []
    assert any("tests/test_existing.py" in error
               for error in check_task_graph(graph, _spec(), _design(), 20))
    real_scandir = os.scandir

    def inaccessible_baseline(path):
        if Path(path) == repo:
            raise PermissionError("baseline is not readable")
        return real_scandir(path)

    # chmod(0) does not revoke directory reads on Windows (or for root).
    with monkeypatch.context() as scope:
        scope.setattr(os, "scandir", inaccessible_baseline)
        findings = plan_preflight_diagnostics(graph, repo)
        errors = check_task_graph(graph, _spec(), _design(), 20, repo_root=repo)
    assert any(f["code"] == "plan_baseline_unreadable" for f in findings)
    assert any(f["code"] == "plan_baseline_unreadable" and f["severity"] == "error"
               for f in findings)
    assert any("plan_baseline_unreadable" in error for error in errors)


def test_multiple_missing_paths_traversal_and_unrelated_owner_reported_together(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    graph = _graph([
        _card("T1", "impl", outputs=["src/a.py"], write_set=["src/a.py"],
              cmd=["python", "-m", "pytest",
                   "tests/missing_one.py", "tests/missing_two.py",
                   "tests/unrelated.py", "../escape.py"]),
        _card("T2", "test", outputs=["tests/unrelated.py"], write_set=["tests/unrelated.py"],
              cmd=["python", "-m", "pytest", "tests/unrelated.py"]),
    ])
    findings = plan_preflight_diagnostics(graph, repo)
    t1 = [f for f in findings if f["task"] == "T1" and f["severity"] == "error"]
    assert sum(f["code"] == "missing_plan_output" for f in t1) == 3
    assert {f["path"] for f in t1 if f["code"] == "missing_plan_output"} == {
        "tests/missing_one.py", "tests/missing_two.py", "tests/unrelated.py",
    }
    assert any(f["code"] == "invalid_path" and f["path"] == "../escape.py" for f in t1)
    unrelated = next(f for f in t1 if f["path"] == "tests/unrelated.py")
    assert "T2" in unrelated["reason"]


def test_existing_valid_plan_with_declared_and_readonly_paths_passes(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_existing.py").write_text("def test_ok(): pass\n")
    graph = _graph([
        _card("T1", "impl", outputs=["src/a.py"], write_set=["src/a.py"],
              cmd=["python", "-m", "pytest", "tests/test_existing.py"]),
        _card("T2", "test", depends_on=["T1"], outputs=["tests/test_new.py"],
              write_set=["tests/test_new.py"], cmd=["python", "-m", "pytest", "tests/test_new.py"]),
    ])
    assert check_task_graph(graph, _spec(), _design(), 20, repo_root=repo) == []


def test_command_preflight_rejects_traversal_quotes_and_unavailable_tools(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_ok.py").write_text("def test_ok(): pass\n")
    good = _graph([
        _card("T1", "impl", outputs=["src/a.py"], write_set=["src/a.py"],
              cmd=["node", "--test", "tests/"]),
        _card("T2", "test", depends_on=["T1"], outputs=["tests/test_b.py"],
              write_set=["tests/test_b.py"], cmd=["python", "-m", "pytest", "tests/test_ok.py::test_ok"]),
    ])
    findings = plan_preflight_diagnostics(good, repo)
    assert not [f for f in findings if f["severity"] == "error"], findings
    bad = _graph([
        _card("T1", "impl", outputs=["src/a.py"], write_set=["src/a.py"],
              cmd=["python", "-m", "pytest", "../outside.py"]),
        _card("T2", "test", depends_on=["T1"], outputs=["tests/test_b.py"],
              write_set=["tests/test_b.py"], cmd=["bash", "-c", "echo hi"]),
        _card("T3", "test", depends_on=["T1"], outputs=["tests/test_c.py"],
              write_set=["tests/test_c.py"], cmd=["definitely-not-installed-tool", "tests/test_c.py"]),
    ])
    bad_findings = plan_preflight_diagnostics(bad, repo)
    assert any(f["code"] == "invalid_path" for f in bad_findings)
    assert any(f["code"] == "acceptance_command_invalid" for f in bad_findings)
    # Plan validation never executes commands.
    assert "definitely-not-installed-tool" in str(bad_findings)

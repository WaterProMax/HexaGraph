from __future__ import annotations

from app.schemas.rework import ArtifactRef
from app.workflow.rework.impact import compute_impact


def _tasks(**states: str) -> dict[str, dict]:
    return {code: {"state": state, "card": {"write_set": [f"src/{code}.py"]}} for code, state in states.items()}


def _task_ref(code: str) -> ArtifactRef:
    return ArtifactRef(kind="task", id=code)


def test_target_itself_is_always_in_impact() -> None:
    impact = compute_impact([_task_ref("T-01")], [], _tasks(**{"T-01": "done"}))
    assert impact.redo == ["T-01"]
    assert "T-01" in impact.reasons


def test_diamond_dependency_marks_only_downstream() -> None:
    links = [
        {"from": "T-01", "to": "T-02", "kind": "dependency"},
        {"from": "T-01", "to": "T-03", "kind": "dependency"},
        {"from": "T-02", "to": "T-04", "kind": "dependency"},
        {"from": "T-03", "to": "T-04", "kind": "dependency"},
    ]
    impact = compute_impact(
        [_task_ref("T-01")], links, _tasks(**{"T-01": "done", "T-02": "done", "T-03": "done", "T-04": "done"})
    )
    assert set(impact.redo) == {"T-01", "T-02", "T-03", "T-04"}


def test_shared_ancestor_does_not_redo_siblings() -> None:
    links = [
        {"from": "SPEC:F1", "to": "T-01", "kind": "definition"},
        {"from": "SPEC:F1", "to": "T-02", "kind": "definition"},
        {"from": "T-01", "to": "T-03", "kind": "dependency"},
    ]
    impact = compute_impact(
        [_task_ref("T-01")], links, _tasks(**{"T-01": "done", "T-02": "done", "T-03": "done"})
    )
    assert set(impact.redo) == {"T-01", "T-03"}
    assert "T-02" in impact.unaffected


def test_cross_module_interface_consumer_is_found() -> None:
    links = [
        {"from": "T-01", "to": "iface:payments", "kind": "implementation"},
        {"from": "iface:payments", "to": "T-09", "kind": "consumption"},
    ]
    impact = compute_impact(
        [_task_ref("T-01")], links, _tasks(**{"T-01": "done", "T-09": "done"})
    )
    assert "T-09" in impact.redo


def test_done_running_and_pending_are_separated() -> None:
    links = [
        {"from": "T-01", "to": "T-02", "kind": "dependency"},
        {"from": "T-01", "to": "T-03", "kind": "dependency"},
        {"from": "T-01", "to": "T-04", "kind": "dependency"},
    ]
    impact = compute_impact(
        [_task_ref("T-01")],
        links,
        _tasks(**{"T-01": "done", "T-02": "done", "T-03": "running", "T-04": "ready"}),
    )
    assert "T-02" in impact.redo
    assert "T-03" in impact.wait
    assert "T-04" in impact.wait


def test_verification_only_edge_means_reverify_not_redo() -> None:
    links = [{"from": "iface:api", "to": "T-05", "kind": "verification"}]
    impact = compute_impact(
        [ArtifactRef(kind="DESIGN", id="iface:api")],
        links,
        _tasks(**{"T-05": "done"}),
    )
    assert impact.reverify == ["T-05"]
    assert impact.redo == []


def test_unknown_relation_is_unknown_and_not_auto_approved() -> None:
    links = [{"from": "T-01", "to": "T-02", "kind": "mystery"}]
    impact = compute_impact(
        [_task_ref("T-01")], links, _tasks(**{"T-01": "done", "T-02": "done"})
    )
    assert "T-02" in impact.unknown
    assert "T-02" not in impact.redo


def test_unknown_target_is_reported_not_guessed() -> None:
    impact = compute_impact(
        [ArtifactRef(kind="task", id="T-404")], [], _tasks(**{"T-01": "done"})
    )
    assert "T-404" in impact.unknown
    assert impact.redo == []


def test_cycle_is_detected_without_hanging() -> None:
    links = [
        {"from": "T-01", "to": "T-02", "kind": "dependency"},
        {"from": "T-02", "to": "T-01", "kind": "dependency"},
    ]
    impact = compute_impact(
        [_task_ref("T-01")], links, _tasks(**{"T-01": "done", "T-02": "done"})
    )
    assert impact.paths
    assert "cycle" in impact.reasons


def test_two_overlapping_problems_union_without_duplicates() -> None:
    links = [{"from": "T-01", "to": "T-02", "kind": "dependency"}]
    impact = compute_impact(
        [_task_ref("T-01"), _task_ref("T-02")],
        links,
        _tasks(**{"T-01": "done", "T-02": "done"}),
    )
    assert impact.redo == ["T-01", "T-02"]
    assert len(impact.redo) == len(set(impact.redo))


def test_unaffected_lists_all_other_tasks_with_reason() -> None:
    impact = compute_impact(
        [_task_ref("T-01")], [], _tasks(**{"T-01": "done", "T-02": "done", "T-03": "ready"})
    )
    assert impact.unaffected == ["T-02", "T-03"]
    assert impact.reasons["T-02"]

def test_stale_trace_edge_is_unknown() -> None:
    links = [{"from": "iface:api", "to": "T-05", "kind": "verification", "version": "1.0"}]
    impact = compute_impact(
        [ArtifactRef(kind="DESIGN", id="iface:api")],
        links,
        _tasks(**{"T-05": "done"}),
        approved_versions={"iface:api": "2.0"},
    )
    assert "T-05" in impact.unknown
    assert "T-05" not in impact.reverify


def test_dependency_path_promotes_a_verification_only_node_to_redo() -> None:
    links = [
        {"from": "iface:api", "to": "T-05", "kind": "verification"},
        {"from": "iface:api", "to": "T-06", "kind": "dependency"},
        {"from": "T-06", "to": "T-05", "kind": "dependency"},
    ]
    impact = compute_impact(
        [ArtifactRef(kind="DESIGN", id="iface:api")],
        links,
        _tasks(**{"T-05": "done", "T-06": "done"}),
    )
    assert "T-05" in impact.redo
    assert "T-05" not in impact.reverify


def test_check_group_accepts_task_prefixed_check_ref_for_same_task() -> None:
    from app.schemas.rework import ArtifactRef
    from app.workflow.rework.service import _check_group

    refs = [ArtifactRef(kind="check", id="T-02:0")]
    assert _check_group("T-02:acceptance", refs, "T-02") is True
    assert _check_group("T-02:acceptance", refs, "") is False
    assert _check_group("T-01:acceptance", refs, "T-01") is False

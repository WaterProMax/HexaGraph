"""Authoritative product-verification view: signoff linkage, suite binding, history."""

from __future__ import annotations

import copy
import json
import os
import time
from pathlib import Path

import pytest

from app.agents.runtime import RoleRegistry
from app.execution.baseline import hash_artifact
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.services.runtime import ValidationFailed, Workbench
from app.settings import load_models, load_roles
from app.workflow.browser_verification import RUNNER, archive_round, load_suite, sha256_file
from app.workflow.product_verification import candidate_digest


def _bench(tmp_path: Path) -> Workbench:
    return Workbench(
        Gateway(load_models(), ScriptedProvider([])),
        RoleRegistry(load_roles()),
        tmp_path,
        execution_policy=ExecutionPolicy(simulated=True),
    )


def _run(bench: Workbench):
    project = bench.create_project("verification view")
    run = bench.create_run(project["id"], "idea")
    spec = {"features": [{"code": "F-01", "title": "添加", "acceptance": ["a"]}]}
    run.artifacts["spec"] = spec
    run.artifacts["approved_specification_sha256"] = hash_artifact(spec)
    run.artifacts["plan_approval_version"] = 2
    return run


def _binding(run) -> dict:
    return {
        "plan_version": 2,
        "spec_hash": run.artifacts["approved_specification_sha256"],
    }


def _suite(path: Path, spec_hash: str) -> None:
    path.write_text(json.dumps({
        "spec_hash": spec_hash,
        "before_restart": [{
            "id": "visible",
            "actions": [{"op": "visible", "selector": "body"}],
            "expected": {"op": "visible", "selector": "body"},
        }],
        "after_restart": [],
    }), "utf-8")


def _prepare_delivery(bench: Workbench, run, tmp_path: Path):
    repo = bench.run_directory(run) / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "server.js").write_text("console.log('v1')", "utf-8")
    suite = tmp_path / "outside" / "todo.browser.json"
    suite.parent.mkdir(exist_ok=True)
    digest = run.artifacts["approved_specification_sha256"]
    _suite(suite, digest)
    _loaded, suite_digest = load_suite(suite, workspace=repo, spec_hash=digest)
    run.artifacts["browser_suite_path"] = str(suite)
    return repo, suite, candidate_digest(repo), suite_digest


def _report(run, candidate: str, suite_digest: str) -> dict:
    return {
        "run_id": run.id, "status": "passed", "plan_version": 2,
        "spec_hash": run.artifacts["approved_specification_sha256"],
        "candidate_digest": candidate, "candidate_digest_version": "candidate-files-v2",
        "suite_digest": suite_digest,
        "checks": {"build": "passed", "start": "passed", "probe": "passed",
                   "business": "passed", "persistence": "unverified",
                   "evidence": "passed", "cleanup": "passed"},
        "errors": [],
    }


def test_product_pass_without_linked_acceptance_is_not_signed(tmp_path: Path) -> None:
    bench = _bench(tmp_path)
    run = _run(bench)
    _repo, _suite_path, candidate, suite_digest = _prepare_delivery(bench, run, tmp_path)
    run.artifacts["product_verification"] = _report(run, candidate, suite_digest)
    view = bench.product_verification_view(run)
    assert view["status"] == "passed"
    assert view["freshness"] == "current"
    assert view["freshness_reason"]
    assert view["current"]["candidate_digest"] == candidate
    assert view["current"]["suite_digest"] == suite_digest
    assert view["signoff"]["state"] == "unsigned"
    assert view["signoff"]["label"] == "未签收"


def test_old_acceptance_without_binding_needs_review(tmp_path: Path) -> None:
    bench = _bench(tmp_path)
    run = _run(bench)
    run.gates.append({"id": "g-old", "kind": "验收确认", "status": "approved",
                      "payload": {"pass": True}, "resolved_by": "automation"})
    before_artifacts = copy.deepcopy(run.artifacts)
    before_gates = copy.deepcopy(run.gates)
    signoff = bench.product_verification_view(run)["signoff"]
    assert signoff["state"] == "unverified"
    assert signoff["label"] == "待核对"
    assert signoff["linked"] is False
    assert signoff["historical"]["label"] == "历史验收已批准（自动）"
    assert signoff["summary"] == "历史验收已批准（自动） · 当前版本待核对"
    assert signoff["next_step"]
    assert signoff["source"] == "none" and signoff["automatic"] is False
    # Read-only compatibility: GET never backfills the old gate or artifacts.
    assert run.artifacts == before_artifacts
    assert run.gates == before_gates
    assert run.gates[-1]["payload"] == {"pass": True}


def test_malformed_binding_and_plan_version_degrade_conservatively(tmp_path: Path) -> None:
    bench = _bench(tmp_path)
    run = _run(bench)
    run.artifacts["plan_approval_version"] = "not-a-number"
    for payload in (
        {"pass": True, "binding": "bad"},
        {"pass": True, "binding": {}},
        {"pass": True, "binding": {"plan_version": "bad", "spec_hash": "x"}},
        {"pass": True, "binding": None},
    ):
        run.gates = [{"id": "g", "kind": "验收确认", "status": "approved",
                      "payload": payload, "resolved_by": "automation"}]
        view = bench.product_verification_view(run)
        assert view["signoff"]["state"] == "unverified"
        assert view["signoff"]["label"] == "待核对"

    run.artifacts["plan_approval_version"] = 2
    run.gates = [{"id": "g", "kind": "验收确认", "status": "approved",
                  "payload": {"pass": True, "binding": {"plan_version": "bad", "spec_hash": "x"}},
                  "resolved_by": "automation"}]
    assert bench.product_verification_view(run)["signoff"]["binding_basis"] == "malformed"


def test_pending_signed_and_automation_source_require_matching_version(tmp_path: Path) -> None:
    bench = _bench(tmp_path)
    run = _run(bench)
    run.gates.append({"id": "g", "kind": "验收确认", "status": "pending",
                      "payload": {"pass": True, "binding": _binding(run)}})
    assert bench.product_verification_view(run)["signoff"]["state"] == "pending"

    run.gates[-1].update(status="approved", resolved_by="automation")
    signed = bench.product_verification_view(run)["signoff"]
    assert signed["state"] == "signed" and signed["label"] == "已签收"
    assert signed["source"] == "automation" and signed["automatic"] is True

    run.gates[-1]["resolved_by"] = "owner"
    manual = bench.product_verification_view(run)["signoff"]
    assert manual["source"] == "manual" and manual["automatic"] is False

    # A new plan version does not inherit the earlier approval.
    run.artifacts["plan_approval_version"] = 3
    stale = bench.product_verification_view(run)["signoff"]
    assert stale["state"] == "unverified" and stale["label"] == "待核对"
    assert stale["linked"] is False


def test_manual_override_is_never_presented_as_passed(tmp_path: Path) -> None:
    bench = _bench(tmp_path)
    run = _run(bench)
    run.gates.append({"id": "g", "kind": "验收确认", "status": "approved",
                      "payload": {"pass": False, "binding": _binding(run)},
                      "resolved_by": "owner"})
    signoff = bench.product_verification_view(run)["signoff"]
    assert signoff["state"] == "overridden"
    assert signoff["label"] == "人工覆盖（验收未通过）"
    assert signoff["pass"] is False


def test_suite_binding_reports_source_and_never_leaks_env_path(tmp_path: Path, monkeypatch) -> None:
    bench = _bench(tmp_path)
    run = _run(bench)
    assert bench.product_verification_view(run)["suite_binding"]["availability"] == "none"

    secret_dir = tmp_path / "outside" / "private-env-dir"
    secret_dir.mkdir(parents=True)
    missing = secret_dir / "missing.browser.json"
    monkeypatch.setenv("HEXAGRAPH_BROWSER_SUITE", str(missing))
    binding = bench.product_verification_view(run)["suite_binding"]
    assert binding["source"] == "env"
    assert binding["display_name"] == "missing.browser.json"
    assert binding["availability"] == "missing"
    assert str(secret_dir) not in json.dumps(binding, ensure_ascii=False)

    repo = bench.run_directory(run) / "repo"
    (repo / ".git").mkdir(parents=True)
    suite = tmp_path / "outside" / "todo.browser.json"
    _suite(suite, "wrong-spec")
    monkeypatch.setenv("HEXAGRAPH_BROWSER_SUITE", str(suite))
    invalid = bench.product_verification_view(run)["suite_binding"]
    assert invalid["source"] == "env"
    assert invalid["availability"] == "invalid"
    assert invalid["available"] is False
    assert "当前批准规格摘要" in invalid["error"]
    assert str(tmp_path) not in json.dumps(invalid, ensure_ascii=False)

    _suite(suite, run.artifacts["approved_specification_sha256"])
    run.artifacts["browser_suite_path"] = str(suite)
    available = bench.product_verification_view(run)["suite_binding"]
    assert available["source"] == "run"
    assert available["display_name"] == "todo.browser.json"
    assert available["availability"] == "available" and available["available"] is True


@pytest.mark.asyncio
async def test_invalid_override_preserves_previous_valid_binding(tmp_path: Path, monkeypatch) -> None:
    bench = _bench(tmp_path)
    run = _run(bench)
    repo = bench.run_directory(run) / "repo"
    (repo / ".git").mkdir(parents=True)
    valid = tmp_path / "outside" / "valid.browser.json"
    valid.parent.mkdir(exist_ok=True)
    _suite(valid, run.artifacts["approved_specification_sha256"])
    run.artifacts["browser_suite_path"] = str(valid)

    async def allow(*_args, **_kwargs):
        return None

    monkeypatch.setattr(bench, "_require_execution_authorization", allow)
    with pytest.raises(ValidationFailed, match="文件不存在"):
        await bench.verify_run_product(run, suite_path=str(tmp_path / "outside" / "missing.json"))
    assert run.artifacts["browser_suite_path"] == str(valid)

    wrong = tmp_path / "outside" / "wrong.browser.json"
    _suite(wrong, "other-spec")
    with pytest.raises(ValidationFailed, match="当前批准规格摘要"):
        await bench.verify_run_product(run, suite_path=str(wrong))
    assert run.artifacts["browser_suite_path"] == str(valid)
    assert "product_verification" not in run.artifacts


def test_history_only_contains_evidenced_rounds_of_this_run(tmp_path: Path) -> None:
    bench = _bench(tmp_path)
    run = _run(bench)
    run.artifacts["product_verification_history"] = [
        {"run_id": "another", "round": "other-run-1", "evidence_passed": True, "round_dir": None},
        {"run_id": run.id, "round": "no-evidence", "evidence_passed": False, "round_dir": None},
        {"run_id": run.id, "round": "old", "evidence_passed": True, "round_dir": None},
        {"run_id": run.id, "round": "new", "evidence_passed": True, "round_dir": None},
    ]
    history = bench.product_verification_view(run)["history"]
    assert [item["round"] for item in history] == ["new", "old"]


def test_freshness_requires_current_run_repo_suite_spec_and_plan(tmp_path: Path, monkeypatch) -> None:
    bench = _bench(tmp_path)
    run = _run(bench)
    repo, suite, candidate, suite_digest = _prepare_delivery(bench, run, tmp_path)
    run.artifacts["product_verification"] = _report(run, candidate, suite_digest)

    view = bench.product_verification_view(run)
    assert view["freshness"] == "current"

    # Old reports missing digest/run identity never become current.
    old_report = _report(run, candidate, suite_digest)
    old_report.pop("run_id")
    run.artifacts["product_verification"] = old_report
    old_view = bench.product_verification_view(run)
    assert old_view["status"] == "passed" and old_view["freshness"] == "unknown"
    assert "缺少" in old_view["freshness_reason"] and old_view["freshness_next_step"]

    # Wrong run report is stale.
    wrong_run = _report(run, candidate, suite_digest)
    wrong_run["run_id"] = "another-run"
    run.artifacts["product_verification"] = wrong_run
    assert bench.product_verification_view(run)["freshness"] == "stale"

    # Change only delivered code -> deterministic stale.
    run.artifacts["product_verification"] = _report(run, candidate, suite_digest)
    (repo / "server.js").write_text("console.log('v2')", "utf-8")
    changed_code = bench.product_verification_view(run)
    assert changed_code["freshness"] == "stale"
    assert "交付代码" in changed_code["freshness_reason"] and changed_code["freshness_next_step"]

    # Restore code, then change same-path suite content -> stale.
    (repo / "server.js").write_text("console.log('v1')", "utf-8")
    _suite(suite, run.artifacts["approved_specification_sha256"] + "-changed")
    # Keep it loadable by binding it to the current spec but changing content.
    data = json.loads(suite.read_text("utf-8"))
    data["spec_hash"] = run.artifacts["approved_specification_sha256"]
    data["before_restart"][0]["id"] = "visible-changed"
    suite.write_text(json.dumps(data), "utf-8")
    changed_suite = bench.product_verification_view(run)
    assert changed_suite["freshness"] == "stale"
    assert "套件" in changed_suite["freshness_reason"]

    # Missing current suite -> unknown, never current.
    suite.unlink()
    missing_suite = bench.product_verification_view(run)
    assert missing_suite["freshness"] == "unknown"
    assert "套件" in missing_suite["freshness_reason"]

    # Restore suite, then spec/plan change -> stale.
    _suite(suite, run.artifacts["approved_specification_sha256"])
    run.artifacts["product_verification"] = _report(run, candidate, suite_digest)
    run.artifacts["plan_approval_version"] = 3
    assert bench.product_verification_view(run)["freshness"] == "stale"
    original_spec = run.artifacts["approved_specification_sha256"]
    run.artifacts["plan_approval_version"] = 2
    run.artifacts["approved_specification_sha256"] = "different-spec"
    assert bench.product_verification_view(run)["freshness"] == "stale"

    # Unreadable/uninspectable candidate -> unknown.
    run.artifacts["approved_specification_sha256"] = original_spec
    def uninspectable_candidate(_path):
        raise OSError("candidate cannot be inspected")

    monkeypatch.setattr("app.workflow.product_verification.candidate_digest", uninspectable_candidate)
    unreadable = bench.product_verification_view(run)
    assert unreadable["freshness"] == "unknown"
    assert unreadable["freshness_next_step"]


def test_new_digest_version_ignores_git_pointer_and_env_but_invalidates_business_change(tmp_path: Path) -> None:
    bench = _bench(tmp_path)
    run = _run(bench)
    repo, suite, candidate, suite_digest = _prepare_delivery(bench, run, tmp_path)
    (repo / ".git").write_text("gitdir: fake-pointer\n", "utf-8")
    (repo / ".env").write_text("FAKE_SECRET=not-real\n", "utf-8")
    # Digest excludes ignored files; adding them after _prepare_delivery must not
    # invalidate a report whose digest came from the same selected snapshot.
    current_candidate = candidate_digest(repo)
    assert current_candidate == candidate
    run.artifacts["product_verification"] = _report(run, current_candidate, suite_digest)
    view = bench.product_verification_view(run)
    assert view["freshness"] == "current"
    assert view["candidate_digest_version"] == "candidate-files-v2"
    (repo / ".git").write_text("gitdir: changed\n", "utf-8")
    (repo / ".env").write_text("FAKE_SECRET=changed\n", "utf-8")
    assert bench.product_verification_view(run)["freshness"] == "current"
    (repo / "server.js").write_text("console.log('business changed')", "utf-8")
    stale = bench.product_verification_view(run)
    assert stale["freshness"] == "stale"
    assert "交付代码" in stale["freshness_reason"]


def test_legacy_reports_without_digest_version_need_review_without_rewriting(tmp_path: Path) -> None:
    bench = _bench(tmp_path)
    run = _run(bench)
    repo, suite, candidate, suite_digest = _prepare_delivery(bench, run, tmp_path)
    (repo / ".git").write_text("gitdir: fake-pointer\n", "utf-8")
    (repo / ".env").write_text("FAKE_SECRET=not-real\n", "utf-8")
    current_candidate = candidate_digest(repo)
    assert current_candidate == candidate

    # Accidental match of an old digest must not be trusted as current.
    legacy = _report(run, current_candidate, suite_digest)
    legacy.pop("candidate_digest_version")
    run.artifacts["product_verification"] = copy.deepcopy(legacy)
    view = bench.product_verification_view(run)
    assert view["status"] == "passed"
    assert view["freshness"] == "unknown"
    assert view["freshness_reason"]
    assert "摘要规则" in view["freshness_reason"] or "版本" in view["freshness_reason"]
    assert view["freshness_next_step"]
    assert run.artifacts["product_verification"] == legacy
    assert "candidate_digest_version" not in run.artifacts["product_verification"]

    # Old digest that hashed the .git pointer / .env file is not trusted either.
    files = {"server.js": sha256_file(repo / "server.js"),
             ".git": sha256_file(repo / ".git"),
             ".env": sha256_file(repo / ".env")}
    old_digest = __import__("hashlib").sha256(json.dumps(sorted(files.items())).encode()).hexdigest()
    old_report = _report(run, old_digest, suite_digest)
    old_report.pop("candidate_digest_version")
    run.artifacts["product_verification"] = copy.deepcopy(old_report)
    old_view = bench.product_verification_view(run)
    assert old_view["freshness"] == "unknown"
    assert old_view["freshness_reason"]
    assert "candidate_digest_version" not in run.artifacts["product_verification"]

    # Missing pointer scenario keeps the same raw historical fact, still unknown.
    (repo / ".git").unlink()
    missing_pointer = bench.product_verification_view(run)
    assert missing_pointer["freshness"] == "unknown"

    # Legacy business source change cannot prove the old rule selection; keep
    # it as needs-review (a new-version report becomes stale instead).
    (repo / "server.js").write_text("console.log('legacy business changed')", "utf-8")
    legacy_changed = bench.product_verification_view(run)
    assert legacy_changed["freshness"] == "unknown"
    assert legacy_changed["freshness_reason"]
    (repo / "server.js").write_text("console.log('v1')", "utf-8")

    # Deterministic spec/plan/suite/run mismatches remain stale for old reports.
    run.artifacts["product_verification"] = copy.deepcopy(legacy)
    run.artifacts["approved_specification_sha256"] = "changed-spec"
    assert bench.product_verification_view(run)["freshness"] == "stale"
    run.artifacts["approved_specification_sha256"] = _binding(run)["spec_hash"]
    run.artifacts["plan_approval_version"] = 3
    assert bench.product_verification_view(run)["freshness"] == "stale"
    run.artifacts["plan_approval_version"] = 2
    wrong_run = copy.deepcopy(legacy)
    wrong_run["run_id"] = "other-run"
    run.artifacts["product_verification"] = wrong_run
    assert bench.product_verification_view(run)["freshness"] == "stale"
    run.artifacts["product_verification"] = copy.deepcopy(legacy)
    data = json.loads(suite.read_text("utf-8"))
    data["before_restart"][0]["id"] = "visible-changed"
    suite.write_text(json.dumps(data), "utf-8")
    assert bench.product_verification_view(run)["freshness"] == "stale"


def test_legacy_report_history_remains_historical_after_restart(tmp_path: Path) -> None:
    bench = _bench(tmp_path)
    run = _run(bench)
    _repo, suite, candidate, suite_digest = _prepare_delivery(bench, run, tmp_path)
    legacy = _report(run, candidate, suite_digest)
    legacy.pop("candidate_digest_version")
    run.artifacts["product_verification"] = copy.deepcopy(legacy)
    view = bench.product_verification_view(run)
    assert view["status"] == "passed"
    assert view["freshness"] == "unknown"

    # A fresh Workbench instance reading the persisted snapshot keeps the raw
    # old report fact and still refuses to call it current.
    restarted = _bench(tmp_path)
    restarted_project = restarted.create_project("verification view")
    restarted_run = restarted.create_run(restarted_project["id"], "idea")
    restarted_run.id = run.id
    restarted_run.artifacts = copy.deepcopy(run.artifacts)
    restarted_run.gates = copy.deepcopy(run.gates)
    restarted_view = restarted.product_verification_view(restarted_run)
    assert restarted_view["status"] == "passed"
    assert restarted_view["freshness"] == "unknown"
    assert restarted_view["freshness_reason"]
    assert restarted_run.artifacts["product_verification"] == legacy


def test_default_suite_switch_changes_freshness(tmp_path: Path, monkeypatch) -> None:
    bench = _bench(tmp_path)
    run = _run(bench)
    _repo, suite, candidate, suite_digest = _prepare_delivery(bench, run, tmp_path)
    run.artifacts["product_verification"] = _report(run, candidate, suite_digest)
    assert bench.product_verification_view(run)["freshness"] == "current"
    other = tmp_path / "outside" / "other.browser.json"
    data = json.loads(suite.read_text("utf-8"))
    data["before_restart"][0]["id"] = "other-step"
    other.write_text(json.dumps(data), "utf-8")
    run.artifacts.pop("browser_suite_path", None)
    monkeypatch.setenv("HEXAGRAPH_BROWSER_SUITE", str(other))
    switched = bench.product_verification_view(run)
    assert switched["freshness"] == "stale"
    assert "套件" in switched["freshness_reason"]


def test_history_reads_validated_archives_and_degrades_on_unreliable_data(tmp_path: Path) -> None:
    bench = _bench(tmp_path)
    run = _run(bench)
    _repo, suite, _candidate, suite_digest = _prepare_delivery(bench, run, tmp_path)
    identity = run.artifacts["approved_specification_sha256"]

    def archive(name: str, *, mtime: float) -> Path:
        target = tmp_path / "verification" / run.id / "rounds" / name
        archive_round(
            target, run_id=run.id, spec_hash=identity, plan_version=2,
            candidate_digest="cand-1", suite_source=suite, suite_digest=suite_digest,
            verifier_digest=sha256_file(RUNNER),
            phases={"before_restart": {"status": "passed", "observations": []},
                    "after_restart": {"status": "passed", "observations": []}},
            logs=[], commands=[],
        )
        os.utime(target, (mtime, mtime))
        return target

    older = archive(f"{run.id}-100", mtime=1000)
    newer = archive(f"{run.id}-200", mtime=2000)
    # Artifact summary duplicate of an archived round is deduplicated.
    run.artifacts["product_verification_history"] = [
        {"run_id": run.id, "round": newer.name, "recorded_at": "2026-01-01T00:00:02+00:00",
         "evidence_passed": True, "round_dir": None, "status": "passed",
         "candidate_digest": "cand-1", "suite_digest": suite_digest},
        {"run_id": "other-run", "round": "other-run-1", "evidence_passed": True, "round_dir": None},
    ]
    view = bench.product_verification_view(run)
    assert view["history_state"]["status"] == "available"
    assert [item["round"] for item in view["history"]] == [newer.name, older.name]
    assert all(item.get("round_dir") is None for item in view["history"])
    assert str(tmp_path) not in json.dumps(view["history"], ensure_ascii=False)

    # Simulated restart: archive view does not need in-memory history summaries.
    run.artifacts.pop("product_verification_history", None)
    recovered = bench.product_verification_view(run)
    assert [item["round"] for item in recovered["history"]] == [newer.name, older.name]
    assert recovered["history_state"]["status"] == "available"

    # Unrelated/corrupt content in a round makes history explicitly unavailable.
    (newer / "extra.txt").write_text("tamper", "utf-8")
    broken = bench.product_verification_view(run)
    assert broken["history_state"]["status"] == "unavailable"
    assert "历史明细不可用" in broken["history_state"]["reason"]
    assert older.name in [item["round"] for item in broken["history"]]


@pytest.mark.asyncio
async def test_client_spec_digest_cannot_override_server(tmp_path: Path, monkeypatch) -> None:
    bench = _bench(tmp_path)
    run = _run(bench)
    _repo, suite, _candidate, _suite_digest = _prepare_delivery(bench, run, tmp_path)
    run.artifacts["browser_suite_path"] = str(suite)

    async def allow(*_args, **_kwargs):
        return None

    monkeypatch.setattr(bench, "_require_execution_authorization", allow)
    with pytest.raises(ValidationFailed, match="当前批准规格"):
        await bench.verify_run_product(run, spec_hash="client-chosen")
    assert "product_verification" not in run.artifacts
    assert run.artifacts["browser_suite_path"] == str(suite)

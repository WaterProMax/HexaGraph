import importlib.util
import json
from pathlib import Path

import pytest

from app.execution.baseline import hash_artifact


def test_receipt_rejects_stale_or_missing_evidence(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "receipt", Path(__file__).resolve().parents[3] / "scripts/check_delivery_receipt.py")
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "app").write_bytes(b"one")
    probe = tmp_path / "probe"
    probe.write_bytes(b"probe")
    root = tmp_path / "logs"
    root.mkdir()
    (root / "one").write_text("observed")
    (root / "link").symlink_to(probe)
    source, script = checker.delivery_digests(bundle, probe)
    assert source == hash_artifact({"app": hash_artifact(b"one")})
    assert script == hash_artifact(b"probe")
    case = dict(id="add", passed=True, skipped=False, evidence_path="one")
    receipt = dict(run_id="run", plan_version=2, source_digest=source, probe_digest=script,
                   termination_confirmed=True, cases=[case])

    def errors(**changes):
        return checker.receipt_errors(dict(receipt, **changes), source, script, {"add"}, root, "run", 2)

    assert errors() == []
    # An unstructured log can satisfy the receipt format but cannot establish provenance.
    def verify_logs():
        return checker.probe_log_errors(receipt, source, script, {"add"}, root, "run", 2)

    assert verify_logs()
    record = dict(run_id="run", plan_version=2, source_digest=source, probe_digest=script,
                  id="add", passed=True, skipped=False, before="empty", after="two records")
    for key, value in dict(run_id="old", plan_version=1, source_digest="old", probe_digest="old",
                           id="edit", passed=False, skipped=True, before="", after="").items():
        (root / "one").write_text(json.dumps(dict(record, **{key: value})))
        assert verify_logs()
    (root / "one").write_text(json.dumps(record))
    assert verify_logs() == []
    for key, value in dict(run_id="old", plan_version=1, source_digest="old", probe_digest="old",
                           termination_confirmed=False, cases=[]).items():
        assert errors(**{key: value})
    assert errors(cases=[case, case])
    for changes in (dict(id="other"), dict(passed=False), dict(skipped=True), dict(failed=True),
                    dict(evidence_path="missing"), dict(evidence_path="../probe"), dict(evidence_path="link")):
        assert errors(cases=[dict(case, **changes)])
    (bundle / "link").symlink_to(probe)
    with pytest.raises(ValueError):
        checker.delivery_digests(bundle, probe)

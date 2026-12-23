"""Snapshot selection and isolated-copy integrity rules for product verification."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from app.workflow import product_verification
from app.workflow.browser_verification import RUNNER, BrowserEvidenceError, archive_round, sha256_file
from app.workflow.product_verification import candidate_digest, prepare_isolated_copy, verify_product

DIGEST_VERSION = "candidate-files-v2"


def _business_tree(root: Path) -> None:
    (root / "src").mkdir(parents=True)
    (root / "app.txt").write_text("ledger v1\n", "utf-8")
    (root / "src" / "server.js").write_text("console.log('ledger')\n", "utf-8")
    (root / ".github" / "workflows").mkdir(parents=True)
    (root / ".git" / "hooks").mkdir(parents=True)
    (root / ".git" / "config").write_text("[core]\n", "utf-8")
    (root / ".github" / "workflows" / "ci.yml").write_text("name: ci\n", "utf-8")
    (root / ".gitignore").write_text("node_modules/\n", "utf-8")


def test_ignored_files_and_dirs_do_not_change_digest_or_enter_copy(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _business_tree(source)
    baseline = candidate_digest(source)
    (source / "src" / ".env").write_text("FAKE_SECRET=not-real\n", "utf-8")
    (source / "src" / ".git").write_text("gitdir: nested-fake\n", "utf-8")
    (source / "node_modules").mkdir()
    (source / "node_modules" / "pkg.js").write_text("x", "utf-8")
    (source / "dist").mkdir()
    (source / "dist" / "bundle.js").write_text("x", "utf-8")
    (source / "__pycache__").mkdir()
    (source / "__pycache__" / "x.pyc").write_text("x", "utf-8")
    assert candidate_digest(source) == baseline

    target = tmp_path / "copy"
    digest = prepare_isolated_copy(source, target)
    assert digest == baseline
    assert candidate_digest(target) == digest
    assert not (target / ".git").exists()
    assert not (target / "src" / ".env").exists()
    assert not (target / "src" / ".git").exists()
    assert not (target / "node_modules").exists()
    assert not (target / "dist").exists()
    assert (target / ".github" / "workflows" / "ci.yml").is_file()
    assert (target / ".gitignore").is_file()

    # A root .git pointer file is also ignored for digest and copy.
    pointer_source = tmp_path / "pointer-source"
    pointer_source.mkdir()
    (pointer_source / "app.txt").write_text("same\n", "utf-8")
    before = candidate_digest(pointer_source)
    (pointer_source / ".git").write_text("gitdir: fake\n", "utf-8")
    (pointer_source / ".env").write_text("FAKE_SECRET=not-real\n", "utf-8")
    assert candidate_digest(pointer_source) == before
    (pointer_source / ".git").write_text("gitdir: modified\n", "utf-8")
    (pointer_source / ".env").unlink()
    (pointer_source / "sub").mkdir()
    (pointer_source / "sub" / ".git").write_text("gitdir: nested\n", "utf-8")
    (pointer_source / "sub" / ".env").write_text("FAKE=1\n", "utf-8")
    assert candidate_digest(pointer_source) == before
    pointer_copy = tmp_path / "pointer-copy"
    assert prepare_isolated_copy(pointer_source, pointer_copy) == before
    assert not (pointer_copy / ".git").exists()
    assert not (pointer_copy / ".env").exists()
    assert not (pointer_copy / "sub" / ".git").exists()
    assert not (pointer_copy / "sub" / ".env").exists()


def test_business_and_deliverable_dotfiles_change_digest(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _business_tree(source)
    baseline = candidate_digest(source)
    (source / ".github" / "workflows" / "ci.yml").write_text("name: changed\n", "utf-8")
    changed_ci = candidate_digest(source)
    assert changed_ci != baseline
    (source / ".gitignore").write_text("dist/\n", "utf-8")
    assert candidate_digest(source) != changed_ci

    other = tmp_path / "other" / "nested"
    other.mkdir(parents=True)
    shutil.copytree(source, other / "copy", dirs_exist_ok=True)
    assert candidate_digest(other / "copy") == candidate_digest(source)

    (source / "src" / "new.js").write_text("new\n", "utf-8")
    added = candidate_digest(source)
    assert added != candidate_digest(other / "copy")
    (source / "app.txt").rename(source / "app2.txt")
    assert candidate_digest(source) != added


def test_only_ignored_content_or_symlinks_fail_safely(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(BrowserEvidenceError, match="候选快照为空"):
        candidate_digest(empty)
    ignored_only = tmp_path / "ignored-only"
    ignored_only.mkdir()
    (ignored_only / ".env").write_text("FAKE=1\n", "utf-8")
    (ignored_only / "node_modules").mkdir()
    (ignored_only / "node_modules" / "x.js").write_text("x", "utf-8")
    with pytest.raises(BrowserEvidenceError, match="候选快照为空"):
        candidate_digest(ignored_only)

    source = tmp_path / "source"
    _business_tree(source)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside-secret", "utf-8")
    try:
        (source / "outside-link").symlink_to(outside)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symbolic-link creation privilege is unavailable")
        raise
    with pytest.raises(BrowserEvidenceError, match="符号链接"):
        candidate_digest(source)
    target = tmp_path / "copy"
    with pytest.raises(BrowserEvidenceError, match="符号链接"):
        prepare_isolated_copy(source, target)
    assert not target.exists()

    (source / "outside-link").unlink()
    (source / "dir-link").symlink_to(tmp_path / "outside-dir", target_is_directory=True)
    with pytest.raises(BrowserEvidenceError, match="符号链接"):
        candidate_digest(source)
    # An ignored name is excluded without reading the link target.
    (source / "dir-link").unlink()
    (source / ".env").symlink_to(outside)
    assert candidate_digest(source) == candidate_digest(source)
    copy = tmp_path / "copy2"
    prepare_isolated_copy(source, copy)
    assert not (copy / ".env").exists()


def test_unreadable_business_file_is_not_silently_ignored(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "source"
    _business_tree(source)
    unreadable = source / "src" / "secret-business.txt"
    unreadable.write_text("business", "utf-8")
    original_digest = product_verification.sha256_file

    def unreadable_digest(path):
        if Path(path) == unreadable:
            raise PermissionError("business file is not readable")
        return original_digest(path)

    monkeypatch.setattr(product_verification, "sha256_file", unreadable_digest)
    with pytest.raises(PermissionError):
        candidate_digest(source)


def test_source_change_during_copy_rejects_and_does_not_report_verified(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _business_tree(source)
    target = tmp_path / "copy"
    real_copy2 = shutil.copy2
    mutated = {"done": False}

    def mutating_copy(src, dst, *args, **kwargs):
        result = real_copy2(src, dst, *args, **kwargs)
        if not mutated["done"] and Path(src).name == "app.txt":
            mutated["done"] = True
            (source / "app.txt").write_text("changed during copy\n", "utf-8")
        return result

    shutil.copy2 = mutating_copy
    try:
        with pytest.raises(BrowserEvidenceError, match="重新准备候选"):
            prepare_isolated_copy(source, target)
    finally:
        shutil.copy2 = real_copy2
    assert not target.exists()


def test_copy_deviation_is_rejected(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _business_tree(source)
    target = tmp_path / "copy"
    real_copy2 = shutil.copy2
    mutated = {"done": False}

    def corrupting_copy(src, dst, *args, **kwargs):
        result = real_copy2(src, dst, *args, **kwargs)
        if not mutated["done"] and Path(src).name == "app.txt":
            mutated["done"] = True
            Path(dst).write_text("copy deviation\n", "utf-8")
        return result

    shutil.copy2 = corrupting_copy
    try:
        with pytest.raises(BrowserEvidenceError, match="重新准备候选"):
            prepare_isolated_copy(source, target)
    finally:
        shutil.copy2 = real_copy2
    assert not target.exists()


def _archived_round(tmp_path: Path, source: Path, suite: Path, *, version: str = DIGEST_VERSION) -> tuple[Path, Path, str]:
    output = tmp_path / "verification"
    source.mkdir(parents=True, exist_ok=True)
    (source / "app.txt").write_text("ledger\n", "utf-8")
    digest = candidate_digest(source)
    suite.write_text(json.dumps({
        "spec_hash": "spec-snapshot",
        "before_restart": [{"id": "s", "actions": [], "expected": {"op": "visible", "selector": "body"}}],
        "after_restart": [],
    }), "utf-8")
    suite_digest = sha256_file(suite)
    round_dir = output / "rounds" / "run-snapshot-100"
    archive_round(
        round_dir,
        run_id="run-snapshot", spec_hash="spec-snapshot", plan_version=1,
        candidate_digest=digest, suite_source=suite, suite_digest=suite_digest,
        verifier_digest=sha256_file(RUNNER),
        phases={
            "before_restart": {"status": "passed", "observations": []},
            "after_restart": {"status": "unrun", "observations": []},
        },
        logs=[], commands=[], candidate_digest_version=version,
    )
    checks = {
        "build": "passed", "start": "passed", "probe": "passed",
        "business": "passed", "persistence": "unverified",
        "evidence": "passed", "cleanup": "passed",
    }
    receipt = {
        "run_id": "run-snapshot", "spec_hash": "spec-snapshot", "plan_version": 1,
        "status": "passed", "checks": checks, "errors": [],
        "round_dir": str(round_dir), "candidate_digest": digest,
        "candidate_digest_version": version, "suite_digest": suite_digest,
        "verifier_digest": sha256_file(RUNNER),
    }
    receipt_path = output / "preview_receipt.json"
    receipt_path.write_text(json.dumps(receipt), "utf-8")
    return output, receipt_path, digest


@pytest.mark.asyncio
async def test_receipt_reuse_requires_current_digest_version_and_matching_archive(tmp_path: Path) -> None:
    source = tmp_path / "source"
    suite = tmp_path / "outside" / "snapshot.browser.json"
    suite.parent.mkdir()
    output, receipt_path, digest = _archived_round(tmp_path, source, suite)
    args = dict(
        candidate=source, workspace=source, suite_path=suite, output_root=output,
        run_id="run-snapshot", spec_hash="spec-snapshot", plan_version=1,
        receipt_path=receipt_path,
    )
    reused = await verify_product(**args)
    assert reused["status"] == "passed"
    assert reused["candidate_digest"] == digest
    assert reused["candidate_digest_version"] == DIGEST_VERSION

    # Old-format receipt (no digest version) must never be reused.
    receipt = json.loads(receipt_path.read_text("utf-8"))
    receipt.pop("candidate_digest_version")
    receipt_path.write_text(json.dumps(receipt), "utf-8")
    rejected = await verify_product(**args)
    assert rejected["status"] != "passed"
    assert rejected["candidate_digest_version"] == DIGEST_VERSION

    # A version-mismatched receipt is rejected as well.
    receipt["candidate_digest_version"] = "candidate-files-v1"
    receipt_path.write_text(json.dumps(receipt), "utf-8")
    rejected_v1 = await verify_product(**args)
    assert rejected_v1["status"] != "passed"

    # Tampered archive evidence digest version rejects reuse.
    receipt["candidate_digest_version"] = DIGEST_VERSION
    receipt_path.write_text(json.dumps(receipt), "utf-8")
    manifest_path = Path(receipt["round_dir"]) / "manifest.json"
    manifest = json.loads(manifest_path.read_text("utf-8"))
    manifest["evidence"]["candidate_digest_version"] = "legacy"
    (Path(receipt["round_dir"]) / "evidence.json").write_text(json.dumps(manifest["evidence"]), "utf-8")
    manifest["files"]["evidence.json"] = sha256_file(Path(receipt["round_dir"]) / "evidence.json")
    manifest_path.write_text(json.dumps(manifest), "utf-8")
    rejected_archive = await verify_product(**args)
    assert rejected_archive["status"] != "passed"

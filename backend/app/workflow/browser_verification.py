"""Real-browser acceptance evidence with immutable, re-hashed round archives."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from app.execution.scope_paths import normalize_scope_path

ROOT = Path(__file__).resolve().parents[3]
RUNNER = ROOT / "frontend" / "scripts" / "verify_browser.cjs"
DEFAULT_NODE_MODULES = ROOT / "frontend" / "node_modules"


class BrowserEvidenceError(ValueError):
    pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_step(step: Any, label: str) -> None:
    if not isinstance(step, dict) or not isinstance(step.get("id"), str) or not step["id"].strip():
        raise BrowserEvidenceError(f"{label} 缺少步骤 id")
    actions = step.get("actions")
    if not isinstance(actions, list) or not 0 <= len(actions) <= 16:
        raise BrowserEvidenceError(f"{label}/{step.get('id')} actions 数量必须为 0-16")
    for action in actions:
        if not isinstance(action, dict) or action.get("op") not in {
            "click", "fill", "visible", "count", "reload", "navigation"
        }:
            raise BrowserEvidenceError(f"{label}/{step['id']} action 不支持")
        if action.get("op") in {"click", "fill", "visible", "count"}:
            selector = action.get("selector")
            if not isinstance(selector, str) or not selector.strip():
                raise BrowserEvidenceError(f"{label}/{step['id']} 缺少 selector")
            if any(token in selector.lower() for token in ("javascript:", "<script", ">>", "text=")):
                raise BrowserEvidenceError(f"{label}/{step['id']} selector 必须是稳定的 CSS 选择器")
    expected = step.get("expected")
    if not isinstance(expected, dict) or expected.get("op") not in {"text", "count", "visible", "absent"}:
        raise BrowserEvidenceError(f"{label}/{step['id']} 缺少可观察断言")
    if not isinstance(expected.get("selector"), str) or not expected["selector"].strip():
        raise BrowserEvidenceError(f"{label}/{step['id']} expected 缺少 selector")


def load_suite(suite_path: Path, *, workspace: Path, spec_hash: str) -> tuple[dict[str, Any], str]:
    path = Path(suite_path)
    if path.is_symlink() or not path.is_file():
        raise BrowserEvidenceError("浏览器验收套件必须是常规文件")
    if path.resolve().is_relative_to(Path(workspace).resolve()):
        raise BrowserEvidenceError("浏览器验收套件必须位于 Bot 可写工作区之外")
    if path.stat().st_size > 512 * 1024:
        raise BrowserEvidenceError("浏览器验收套件超过 512KB")
    try:
        suite = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise BrowserEvidenceError(f"浏览器验收套件无法解析: {exc}") from exc
    if not isinstance(suite, dict) or suite.get("spec_hash") != spec_hash:
        raise BrowserEvidenceError("浏览器验收套件未绑定当前批准规格摘要")
    before = suite.get("before_restart")
    after = suite.get("after_restart", [])
    if not isinstance(before, list) or not 1 <= len(before) <= 24:
        raise BrowserEvidenceError("before_restart 必须为 1-24 个步骤")
    if not isinstance(after, list) or not 0 <= len(after) <= 24:
        raise BrowserEvidenceError("after_restart 必须为 0-24 个步骤")
    seen: set[str] = set()
    for label, steps in (("before_restart", before), ("after_restart", after)):
        for step in steps:
            _validate_step(step, label)
            if step["id"] in seen:
                raise BrowserEvidenceError(f"步骤 id 重复: {step['id']}")
            seen.add(step["id"])
    for value in suite.get("contracts", []) or []:
        normalize_scope_path(value)
    return suite, sha256_file(path)


def run_browser_phase(
    url: str,
    suite_path: Path,
    phase: str,
    work_dir: Path,
    *,
    timeout: int = 120,
) -> dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    output = work_dir / f"{phase}.json"
    screenshots = work_dir / f"{phase}-screenshots"
    node = shutil.which("node")
    if not node or not RUNNER.is_file():
        return {"status": "unverified", "reason": "缺少真实浏览器运行器", "phase": phase, "screenshots": []}
    env = {key: value for key, value in os.environ.items() if key.upper() in {
        "PATH", "HOME", "USERPROFILE", "TEMP", "TMP", "SystemRoot", "PLAYWRIGHT_BROWSERS_PATH"
    }}
    env["NODE_PATH"] = str(DEFAULT_NODE_MODULES)
    started = time.time()
    try:
        proc = subprocess.run(
            [node, str(RUNNER), url, str(suite_path), phase, str(output), str(screenshots)],
            capture_output=True, text=True, timeout=timeout, env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"status": "unverified", "reason": f"浏览器运行失败: {exc}", "phase": phase, "screenshots": []}
    data: dict[str, Any] = {}
    if output.is_file() and output.stat().st_size <= 2 * 1024 * 1024:
        try:
            data = json.loads(output.read_text("utf-8"))
        except ValueError:
            data = {}
    if not data:
        data = {"status": "failed", "phase": phase, "errors": [proc.stderr[-2000:] or "浏览器运行器未输出结果"], "screenshots": []}
    data["duration_ms"] = int((time.time() - started) * 1000)
    data["command"] = [node, str(RUNNER)]
    data["exit_code"] = proc.returncode
    data["screenshots_dir"] = str(screenshots)
    return data


def _walk_files(root: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise BrowserEvidenceError(f"归档中不允许符号链接: {path}")
        if path.is_file():
            files[path.relative_to(root).as_posix()] = sha256_file(path)
    return files


def archive_round(
    round_dir: Path,
    *,
    run_id: str,
    spec_hash: str,
    plan_version: int,
    candidate_digest: str,
    candidate_digest_version: str = "",
    suite_source: Path,
    suite_digest: str,
    verifier_digest: str,
    phases: dict[str, Any],
    logs: list[dict[str, Any]],
    commands: list[dict[str, Any]],
) -> dict[str, Any]:
    round_dir = Path(round_dir)
    if round_dir.exists():
        shutil.rmtree(round_dir)
    round_dir.mkdir(parents=True)
    suite_copy = round_dir / "suite.json"
    shutil.copyfile(suite_source, suite_copy)
    if sha256_file(suite_copy) != suite_digest:
        raise BrowserEvidenceError("验收套件在运行期间发生变化")
    # Copy screenshots referenced by each phase into archive subdirs.
    archived_phases: dict[str, Any] = {}
    for phase, data in phases.items():
        item = {key: value for key, value in data.items() if key != "screenshots_dir"}
        source_dir = Path(str(data.get("screenshots_dir") or ""))
        if source_dir.is_dir():
            target = round_dir / "screenshots" / phase
            target.mkdir(parents=True, exist_ok=True)
            for name in sorted(set(data.get("screenshots") or [])):
                src = source_dir / name
                if src.is_file():
                    shutil.copyfile(src, target / name)
        archived_phases[phase] = item
    evidence = {
        "run_id": run_id,
        "spec_hash": spec_hash,
        "plan_version": plan_version,
        "candidate_digest": candidate_digest,
        "candidate_digest_version": candidate_digest_version,
        "suite_digest": suite_digest,
        "verifier_digest": verifier_digest,
        "phases": archived_phases,
        "logs": logs,
        "commands": commands,
        "conclusion": _conclusion(archived_phases),
    }
    (round_dir / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), "utf-8")
    manifest = {"files": _walk_files(round_dir), "evidence": evidence}
    (round_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), "utf-8")
    return manifest


def _conclusion(phases: dict[str, Any]) -> str:
    statuses = [str((phases.get(key) or {}).get("status") or "missing") for key in ("before_restart", "after_restart")]
    if any(status == "failed" for status in statuses):
        return "business_failed"
    if all(status == "passed" for status in statuses):
        return "passed"
    return "unverified"


def read_round(round_dir: Path) -> dict[str, Any]:
    """Reload a round after recomputing every digest; reject tampering."""
    round_dir = Path(round_dir)
    manifest_path = round_dir / "manifest.json"
    if round_dir.is_symlink() or manifest_path.is_symlink() or not manifest_path.is_file():
        raise BrowserEvidenceError("验收归档不存在或为符号链接")
    try:
        manifest = json.loads(manifest_path.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise BrowserEvidenceError(f"验收归档无法读取: {exc}") from exc
    listed = manifest.get("files")
    if not isinstance(listed, dict) or not listed:
        raise BrowserEvidenceError("验收归档清单为空")
    try:
        actual = _walk_files(round_dir)
    except BrowserEvidenceError:
        raise
    actual.pop("manifest.json", None)
    if set(actual) != set(listed):
        raise BrowserEvidenceError("验收归档存在缺失或额外文件")
    for name, digest in listed.items():
        if actual.get(name) != digest:
            raise BrowserEvidenceError(f"验收归档文件摘要不一致: {name}")
    evidence = manifest.get("evidence") or {}
    evidence_path = round_dir / "evidence.json"
    if not evidence_path.is_file():
        raise BrowserEvidenceError("验收归档缺少 evidence.json")
    try:
        evidence_file = json.loads(evidence_path.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise BrowserEvidenceError(f"验收归档证据无法读取: {exc}") from exc
    if evidence_file != evidence:
        raise BrowserEvidenceError("验收归档证据与清单不一致")
    suite_copy = round_dir / "suite.json"
    if sha256_file(suite_copy) != evidence.get("suite_digest"):
        raise BrowserEvidenceError("验收套件摘要不一致")
    # Re-hash screenshots inside evidence.
    for phase, data in (evidence.get("phases") or {}).items():
        for observation in data.get("observations") or []:
            shot = observation.get("screenshot")
            if not shot:
                continue
            path = round_dir / "screenshots" / phase / shot
            if not path.is_file() or sha256_file(path) != observation.get("screenshot_sha256"):
                raise BrowserEvidenceError(f"截图摘要不一致: {phase}/{shot}")
    return manifest


__all__ = [
    "BrowserEvidenceError", "load_suite", "run_browser_phase", "archive_round",
    "read_round", "sha256_file", "RUNNER",
]

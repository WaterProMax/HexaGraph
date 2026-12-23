"""Independent product verification on an isolated copy of an integrated candidate.

The verifier never runs from the Bot's development tree and never returns a
released port.  Startup is system-managed through the existing LocalRunManager;
the real Chromium runner only sees a loopback URL and an external suite.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from app.workflow.delivery import inspect_delivery
from app.workspace.local_run import LocalRunManager, plan as local_plan
from app.workflow.browser_verification import (
    BrowserEvidenceError,
    RUNNER,
    archive_round,
    load_suite,
    read_round,
    run_browser_phase,
    sha256_file,
)

IGNORED = {
    ".git", "node_modules", ".venv", ".env", ".hexagraph", "runs", "secrets",
    "dist", "build", "__pycache__", ".pytest_cache", "coverage", "playwright-report",
    "test-results",
}

# Version of the selected-file snapshot rule. Bump whenever selection or
# hashing semantics change so legacy reports/receipts are never trusted by
# accident.
CANDIDATE_DIGEST_VERSION = "candidate-files-v2"


def _snapshot(root: Path) -> tuple[str, list[Path], list[Path]]:
    """Walk one explicit selection rule shared by digest and isolated copy.

    Ignored names are excluded for both files and directories. Selected
    symlinks or special files are rejected before any content is read/copied.
    Unreadable selected files raise OSError and are never silently skipped.
    """
    root = Path(root).resolve()
    if not root.is_dir():
        raise BrowserEvidenceError("候选快照为空")
    dirs: list[Path] = []
    files: list[Path] = []

    def visit(directory: Path) -> None:
        with os.scandir(directory) as iterator:
            entries = sorted(iterator, key=lambda entry: entry.name)
        for entry in entries:
            if entry.name in IGNORED:
                continue
            path = Path(entry.path)
            if entry.is_symlink():
                raise BrowserEvidenceError(f"候选快照不允许符号链接: {path.relative_to(root).as_posix()}")
            if entry.is_dir(follow_symlinks=False):
                dirs.append(path)
                visit(path)
            elif entry.is_file(follow_symlinks=False):
                files.append(path)
            else:
                raise BrowserEvidenceError(f"候选快照包含不支持的文件类型: {path.relative_to(root).as_posix()}")

    try:
        visit(root)
    except OSError:
        raise
    files.sort(key=lambda path: path.relative_to(root).as_posix())
    dirs.sort(key=lambda path: path.relative_to(root).as_posix())
    if not files:
        raise BrowserEvidenceError("候选快照为空")
    mapping: dict[str, str] = {}
    for path in files:
        mapping[path.relative_to(root).as_posix()] = sha256_file(path)
    digest = hashlib.sha256(json.dumps(sorted(mapping.items())).encode()).hexdigest()
    return digest, dirs, files


def candidate_digest(root: Path) -> str:
    digest, _dirs, _files = _snapshot(root)
    return digest


def prepare_isolated_copy(candidate: Path, target: Path) -> str:
    candidate = Path(candidate).resolve()
    target = Path(target)
    if target.exists():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        source_before, dirs, files = _snapshot(candidate)
        target.mkdir(parents=True, exist_ok=True)
        for directory in dirs:
            (target / directory.relative_to(candidate)).mkdir(parents=True, exist_ok=True)
        for path in files:
            destination = target / path.relative_to(candidate)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, destination)
        for path in target.rglob("*"):
            if path.is_symlink():
                raise BrowserEvidenceError(f"隔离副本出现符号链接: {path.relative_to(target).as_posix()}")
        copy_digest, _copy_dirs, _copy_files = _snapshot(target)
        source_after = candidate_digest(candidate)
        if copy_digest != source_before or source_after != source_before:
            raise BrowserEvidenceError("交付代码在准备隔离副本期间发生变化或副本内容不一致，请重新准备候选后再验收")
        return copy_digest
    except Exception:
        shutil.rmtree(target, ignore_errors=True)
        raise


async def _wait_running(manager: LocalRunManager, key: str, deadline: float) -> dict[str, Any]:
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        last = manager.snapshot(key)
        if last.get("status") == "running":
            return last
        if last.get("status") in {"failed", "interrupted", "stopped"}:
            return last
        await asyncio.sleep(0.1)
    return last


async def _noop_prepare(cwd: Path, session: Any, service: Any) -> None:
    return None


def _status(ok: bool) -> str:
    return "passed" if ok else "failed"


async def verify_product(
    *,
    candidate: Path,
    workspace: Path,
    suite_path: Path,
    output_root: Path,
    run_id: str,
    spec_hash: str,
    plan_version: int,
    receipt_path: Path | None = None,
) -> dict[str, Any]:
    output_root = Path(output_root)
    output_root.mkdir(parents=True, exist_ok=True)
    try:
        verifier_digest = sha256_file(RUNNER) if RUNNER.is_file() else ""
    except OSError:
        verifier_digest = ""
    result: dict[str, Any] = {
        "run_id": run_id, "spec_hash": spec_hash, "plan_version": plan_version,
        "status": "unverified",
        "checks": {
            "build": "unrun", "start": "unrun", "probe": "unrun",
            "business": "unrun", "persistence": "unrun", "evidence": "unrun", "cleanup": "unrun",
        },
        "errors": [], "round_dir": "", "candidate_digest": "", "suite_digest": "",
        "candidate_digest_version": CANDIDATE_DIGEST_VERSION,
        "verifier_digest": verifier_digest,
    }
    try:
        suite, suite_digest = load_suite(suite_path, workspace=workspace, spec_hash=spec_hash)
        result["suite_digest"] = suite_digest
        source = Path(candidate).resolve()
        digest = candidate_digest(source)
        result["candidate_digest"] = digest
    except (BrowserEvidenceError, OSError) as exc:
        result["errors"].append(str(exc))
        result["checks"]["business"] = "failed"
        return result

    current_run_dir = output_root / "rounds" / f"{run_id}-{int(time.time() * 1000)}"
    if receipt_path and receipt_path.is_file():
        try:
            receipt = json.loads(receipt_path.read_text("utf-8"))
            checks = receipt.get("checks") if isinstance(receipt.get("checks"), dict) else {}
            round_value = str(receipt.get("round_dir") or "")
            allowed_rounds = (output_root / "rounds").resolve()
            round_dir = Path(round_value).resolve() if round_value else None
            valid_round = bool(
                round_value
                and round_dir is not None
                and not Path(round_value).is_symlink()
                and round_dir.is_relative_to(allowed_rounds)
                and round_dir.parent == allowed_rounds
                and round_dir.name.startswith(f"{run_id}-")
            )
            if (
                verifier_digest
                and receipt.get("status") == "passed"
                and receipt.get("run_id") == run_id
                and receipt.get("candidate_digest") == digest
                and receipt.get("candidate_digest_version") == CANDIDATE_DIGEST_VERSION
                and receipt.get("suite_digest") == suite_digest
                and receipt.get("spec_hash") == spec_hash
                and int(receipt.get("plan_version") or 0) == plan_version
                and receipt.get("verifier_digest") == verifier_digest
                and checks.get("build") == "passed" and checks.get("start") == "passed"
                and checks.get("probe") == "passed" and checks.get("business") == "passed"
                and checks.get("persistence") in {"passed", "unverified"}
                and checks.get("evidence") == "passed" and checks.get("cleanup") == "passed"
                and valid_round
            ):
                manifest = read_round(round_dir)
                evidence = manifest.get("evidence") or {}
                phases = evidence.get("phases") or {}
                before = phases.get("before_restart") or {}
                after = phases.get("after_restart") or {}
                after_status = after.get("status")
                evidence_ok = (
                    evidence.get("run_id") == run_id
                    and evidence.get("candidate_digest") == digest
                    and evidence.get("candidate_digest_version") == CANDIDATE_DIGEST_VERSION
                    and evidence.get("suite_digest") == suite_digest
                    and evidence.get("spec_hash") == spec_hash
                    and int(evidence.get("plan_version") or 0) == plan_version
                    and evidence.get("verifier_digest") == verifier_digest
                    and before.get("status") == "passed"
                    and (
                        (evidence.get("conclusion") == "passed" and after_status == "passed")
                        or (after_status in {"unrun", None} and checks.get("persistence") == "unverified")
                    )
                )
                if evidence_ok:
                    result.update(receipt)
                    result["verifier_digest"] = verifier_digest
                    return result
        except (OSError, ValueError, TypeError, BrowserEvidenceError):
            pass

    work = output_root / "working" / uuid.uuid4().hex
    product = work / "product"
    manager = LocalRunManager()
    key = f"verify-{uuid.uuid4().hex[:12]}"
    commands: list[dict[str, Any]] = []
    try:
        digest = prepare_isolated_copy(source, product)
        result["candidate_digest"] = digest
        report = inspect_delivery(product)
        if report["issues"]:
            result["errors"].extend(report["issues"])
            result["checks"]["build"] = "failed"
            return result
        runtime = local_plan(product)
        if not runtime.get("available") or not runtime.get("config"):
            result["errors"].append(runtime.get("reason") or "候选缺少可运行入口")
            result["checks"]["build"] = "failed"
            return result
        result["checks"]["build"] = "passed"
        # Only node/static are self-contained without external package installs.
        runtimes = {service["runtime"] for service in runtime["config"]["services"]}
        if not runtimes <= {"node", "static"}:
            result["errors"].append("隔离产品验证当前仅支持无需额外依赖安装的 Node/静态入口")
            result["checks"]["start"] = "failed"
            return result

        phases: dict[str, Any] = {}
        logs: list[dict[str, Any]] = []
        started_ok = False
        try:
            for cycle in ("before_restart", "after_restart"):
                if cycle == "after_restart" and not suite.get("after_restart"):
                    phases[cycle] = {"status": "unrun", "phase": cycle, "observations": [], "screenshots": []}
                    continue
                current_runtime = local_plan(product)
                await manager.start(key, product, current_runtime["config_hash"], _noop_prepare)
                snapshot = await _wait_running(manager, key, time.monotonic() + 45)
                logs.extend(snapshot.get("logs") or [])
                if snapshot.get("status") != "running" or not snapshot.get("services"):
                    result["errors"].append(snapshot.get("error") or "隔离服务启动失败")
                    result["checks"]["start"] = "failed"
                    phases[cycle] = {"status": "failed", "phase": cycle, "errors": ["service did not start"]}
                    break
                started_ok = True
                url = snapshot["services"][0]["url"]
                result["preview_url"] = url
                try:
                    async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
                        response = await client.get(url)
                    probe_ok = response.status_code < 400
                except httpx.HTTPError as exc:
                    probe_ok = False
                    result["errors"].append(f"健康探测失败: {exc}")
                result["checks"]["start"] = _status(True)
                result["checks"]["probe"] = _status(probe_ok)
                if not probe_ok:
                    phases[cycle] = {"status": "failed", "phase": cycle, "errors": ["probe failed"]}
                    break
                phase = await asyncio.to_thread(
                    run_browser_phase, url, suite_path, cycle, work / cycle
                )
                phases[cycle] = phase
                if phase.get("status") == "failed":
                    result["errors"].extend(phase.get("errors") or ["浏览器业务断言失败"])
                # Always stop between cycles; restart uses the same data dir.
                await manager.stop(key)
                started_ok = False
                if phase.get("status") != "passed" and cycle == "before_restart":
                    break
            before = phases.get("before_restart") or {}
            after = phases.get("after_restart") or {}
            if before.get("status") == "passed":
                result["checks"]["business"] = "passed"
            elif before:
                result["checks"]["business"] = "failed"
            if suite.get("after_restart"):
                if after.get("status") == "passed":
                    result["checks"]["persistence"] = "passed"
                elif after:
                    result["checks"]["persistence"] = "failed"
            else:
                result["checks"]["persistence"] = "unverified"
        finally:
            try:
                await manager.stop(key)
                result["checks"]["cleanup"] = "passed"
            except Exception as exc:  # noqa: BLE001
                result["checks"]["cleanup"] = "failed"
                result["errors"].append(f"清理验证进程失败: {exc}")
            await manager.close()
            try:
                commands.append({
                    "argv": ["node", str(RUNNER)], "cwd": str(work),
                    "exit_codes": {name: (data.get("exit_code") if isinstance(data, dict) else None)
                                   for name, data in phases.items()},
                })
                verifier_digest = sha256_file(RUNNER)
                if phases:
                    archive_round(
                        current_run_dir,
                        run_id=run_id, spec_hash=spec_hash, plan_version=plan_version,
                        candidate_digest=digest, candidate_digest_version=CANDIDATE_DIGEST_VERSION,
                        suite_source=suite_path, suite_digest=suite_digest,
                        verifier_digest=verifier_digest,
                        phases=phases, logs=logs, commands=commands,
                    )
                    read_round(current_run_dir)
                    result["checks"]["evidence"] = "passed"
                    result["round_dir"] = str(current_run_dir)
            except (BrowserEvidenceError, OSError) as exc:
                result["checks"]["evidence"] = "failed"
                result["errors"].append(f"验收归档校验失败: {exc}")

        business_ok = result["checks"]["business"] == "passed"
        persistence_ok = result["checks"]["persistence"] in {"passed", "unverified"}
        verified = (
            result["checks"]["build"] == "passed"
            and result["checks"]["start"] == "passed"
            and result["checks"]["probe"] == "passed"
            and business_ok and persistence_ok
            and result["checks"]["evidence"] == "passed"
            and result["checks"]["cleanup"] == "passed"
        )
        result["status"] = "passed" if verified else "failed"
        if verified and receipt_path:
            receipt_path.parent.mkdir(parents=True, exist_ok=True)
            receipt_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), "utf-8")
    except (BrowserEvidenceError, OSError, ValueError) as exc:
        result["errors"].append(str(exc))
        result["status"] = "failed"
    finally:
        # Remove working copy (data is disposable; preview runs from approved copy).
        shutil.rmtree(work, ignore_errors=True)
    return result


__all__ = ["CANDIDATE_DIGEST_VERSION", "candidate_digest", "prepare_isolated_copy", "verify_product"]

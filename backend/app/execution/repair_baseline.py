"""Persistent, trusted repair baselines for retained task worktrees.

Three distinct states are kept apart:

* the trusted integration baseline snapshot (this module), persisted outside
  the coder-writable worktree;
* the latest diff-gate-passing test contents for tests this task added or
  changed, retained so later repair rounds cannot silently erase them;
* the editable failed worktree, which is never used to rebuild trust.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.execution.diff_gate import (
    DiffViolation,
    SnapshotEntry,
    _JS_TEST_DEF,
    _PY_TEST_DEF,
    _test_file,
    _test_inventory,
    snapshot_workspace,
)
from app.execution.scope_paths import normalize_scope_path, path_in_scope
from app.workspace.atomic import write_text_atomic

_IGNORE = shutil.ignore_patterns(
    ".git", "node_modules", ".venv", "__pycache__", ".pytest_cache",
    ".hexagraph", ".ruff_cache", ".mypy_cache", ".coverage", ".tox",
    "htmlcov", "*.egg-info",
)
_JS_TEST_ITER = re.compile(r"\b(?:it|test)\s*\(\s*(['\"`])(?P<name>.+?)\1")


class BaselineError(RuntimeError):
    """The persisted baseline is missing, corrupt, or bound to another run."""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


def _root(run_dir: Path, code: str) -> Path:
    if not code or Path(code).name != code or code in {".", ".."}:
        raise BaselineError("invalid_task_code", code)
    return run_dir / "task_baselines" / code


def _manifest_path(run_dir: Path, code: str) -> Path:
    return _root(run_dir, code) / "manifest.json"


def _snapshot_dir(run_dir: Path, code: str) -> Path:
    return _root(run_dir, code) / "snapshot"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _entries_json(entries: dict[str, SnapshotEntry]) -> dict[str, list[str]]:
    return {path: [entry.kind, entry.digest] for path, entry in sorted(entries.items())}


def _entries_from_json(raw: Any) -> dict[str, SnapshotEntry]:
    if not isinstance(raw, dict):
        raise BaselineError("corrupt_baseline", "entries must be an object")
    result: dict[str, SnapshotEntry] = {}
    for path, pair in raw.items():
        if not isinstance(path, str) or not isinstance(pair, list) or len(pair) != 2:
            raise BaselineError("corrupt_baseline", "invalid snapshot entry")
        kind, digest = pair
        if not isinstance(kind, str) or not isinstance(digest, str):
            raise BaselineError("corrupt_baseline", "invalid snapshot entry values")
        result[path] = SnapshotEntry(kind, digest)
    return result


def _safe_rel(path: str) -> bool:
    if not path or "\x00" in path or path.startswith("/") or "\\" in path:
        return False
    parts = path.split("/")
    return "." not in parts and ".." not in parts


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_manifest(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def _load_manifest(run_dir: Path, code: str, *, verify_snapshot: bool = True) -> dict[str, Any]:
    path = _manifest_path(run_dir, code)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise BaselineError("missing_baseline", "persisted baseline manifest is missing") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise BaselineError("corrupt_baseline", str(exc)) from exc
    if not isinstance(payload, dict) or payload.get("schema") != 1:
        raise BaselineError("corrupt_baseline", "unsupported baseline manifest schema")
    required = {
        "run_id": str, "task_code": str, "approved_baseline_hashes": dict,
        "start_integration_sha": str, "integration_sha": str, "write_set": list,
        "entries": dict, "source_attempt": str,
    }
    for key, kind in required.items():
        if key not in payload or not isinstance(payload[key], kind):
            raise BaselineError("corrupt_baseline", f"manifest field {key} is invalid")
    if payload.get("task_code") != code:
        raise BaselineError("baseline_task_mismatch", code)
    snapshot = _snapshot_dir(run_dir, code)
    if not snapshot.is_dir():
        raise BaselineError("missing_baseline", "trusted snapshot directory is missing")
    entries = _entries_from_json(payload["entries"])
    if verify_snapshot:
        actual = snapshot_workspace(snapshot)
        if actual != entries:
            raise BaselineError("corrupt_baseline", "snapshot contents do not match manifest digest")
    result = dict(payload)
    result["baseline_path"] = str(snapshot)
    result["manifest_path"] = str(path)
    return result


def _integration_clean(wt: Path, integration_sha: str) -> bool:
    if not integration_sha:
        return False
    code, status = _run_git(wt, "status", "--porcelain")
    if code != 0 or status.strip():
        return False
    code, head = _run_git(wt, "rev-parse", "HEAD")
    return code == 0 and head.strip() == integration_sha


def _bindings_match(
    manifest: dict[str, Any],
    *,
    run_id: str,
    task_code: str,
    approved_baseline_hashes: dict[str, Any],
    write_set: list[str],
    allow_plan_transition: Callable[[dict[str, Any], list[str]], dict[str, Any] | None] | None = None,
) -> dict[str, Any] | None:
    if manifest.get("run_id") != run_id:
        raise BaselineError("baseline_run_mismatch", "baseline belongs to another run")
    if manifest.get("task_code") != task_code:
        raise BaselineError("baseline_task_mismatch", "baseline belongs to another task")
    normalized = [normalize_scope_path(item) for item in write_set]
    hashes_match = manifest.get("approved_baseline_hashes") == approved_baseline_hashes
    write_set_matches = manifest.get("write_set") == normalized
    if hashes_match and write_set_matches:
        return None
    if not hashes_match and allow_plan_transition is not None:
        source_hashes = manifest.get("approved_baseline_hashes")
        source_write_set = manifest.get("write_set")
        if isinstance(source_hashes, dict) and isinstance(source_write_set, list):
            proof = allow_plan_transition(dict(source_hashes), list(source_write_set))
            if proof is not None:
                return proof if isinstance(proof, dict) else {}
    if not hashes_match:
        raise BaselineError(
            "baseline_version_mismatch",
            "approved SPEC/DESIGN/PLAN baseline changed; pending human revision check",
        )
    raise BaselineError("baseline_write_set_mismatch", "approved write_set changed")


def prepare_task_baseline(
    *,
    run_dir: Path,
    run_id: str,
    code: str,
    task: dict[str, Any],
    approved_baseline_hashes: dict[str, Any],
    write_set: list[str],
    wt: Path,
    integration_sha: str,
    allow_plan_transition: Callable[[dict[str, Any], list[str]], dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """Load the trusted baseline or create it once from a clean integration tree.

    A retained repair worktree is never copied into the trusted baseline.  If
    a baseline is missing/corrupt after any prior attempt, this raises
    ``BaselineError`` so the caller pauses for reconciliation.
    """
    run_dir = Path(run_dir)
    wt = Path(wt)
    attempt = task.get("attempt") or {}
    attempt_id = str(attempt.get("attempt_id") or "")
    # Only attempts created under the trusted-baseline mechanism count as
    # prior repair attempts.  Legacy read-only attempt records remain
    # compatible: an explicit new execution may create the initial baseline
    # from a clean integration tree, never from a dirty retained tree.
    prior_attempts = any(
        isinstance(previous, dict) and (previous.get("baseline_manifest") or previous.get("diff_baseline"))
        for previous in (task.get("attempt_history") or [])
    )
    manifest_path = _manifest_path(run_dir, code)
    snapshot = _snapshot_dir(run_dir, code)
    if manifest_path.exists() or snapshot.exists():
        manifest = _load_manifest(run_dir, code)
        transition = _bindings_match(
            manifest, run_id=run_id, task_code=code,
            approved_baseline_hashes=approved_baseline_hashes, write_set=write_set,
            allow_plan_transition=allow_plan_transition,
        )
        changed = False
        if transition is not None:
            if not isinstance(manifest.get("plan_transitions"), list):
                manifest["plan_transitions"] = []
            manifest["plan_transitions"].append({
                "from_hashes": dict(manifest["approved_baseline_hashes"]),
                "from_write_set": list(manifest["write_set"]),
                "to_hashes": dict(approved_baseline_hashes),
                "to_write_set": [normalize_scope_path(item) for item in write_set],
                "rebound_at": _now(),
                **transition,
            })
            manifest["approved_baseline_hashes"] = dict(approved_baseline_hashes)
            manifest["write_set"] = [normalize_scope_path(item) for item in write_set]
            changed = True
        if not isinstance(manifest.get("repair_chain"), list):
            manifest["repair_chain"] = []
        if attempt_id and attempt_id not in manifest["repair_chain"]:
            manifest["repair_chain"].append(attempt_id)
            changed = True
        if changed:
            _write_manifest(manifest_path, {key: value for key, value in manifest.items()
                                            if key not in {"baseline_path", "manifest_path"}})
        manifest["baseline_path"] = str(snapshot)
        manifest["manifest_path"] = str(manifest_path)
        return manifest

    if prior_attempts:
        raise BaselineError(
            "missing_baseline",
            "retry has no trusted baseline; refusing to rebuild trust from the retained failed worktree",
        )
    if wt.is_symlink() or not wt.is_dir():
        raise BaselineError("baseline_source_missing", "task worktree does not exist")
    if not _integration_clean(wt, integration_sha):
        raise BaselineError(
            "baseline_source_not_clean",
            "initial baseline must come from a clean worktree at the frozen integration SHA",
        )
    root = _root(run_dir, code)
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / f"snapshot-tmp-{attempt_id or 'initial'}"
    if tmp.exists():
        shutil.rmtree(tmp)
    try:
        shutil.copytree(wt, tmp, symlinks=True, ignore=_IGNORE)
        entries = snapshot_workspace(tmp)
        tmp.rename(snapshot)
    except Exception as exc:  # noqa: BLE001
        shutil.rmtree(tmp, ignore_errors=True)
        raise BaselineError("baseline_create_failed", str(exc)) from exc
    manifest = {
        "schema": 1,
        "run_id": run_id,
        "task_code": code,
        "approved_baseline_hashes": dict(approved_baseline_hashes),
        "start_integration_sha": integration_sha,
        "integration_sha": integration_sha,
        "write_set": [normalize_scope_path(item) for item in write_set],
        "source_attempt": attempt_id,
        "created_at": _now(),
        "repair_chain": [attempt_id] if attempt_id else [],
        "entries": _entries_json(entries),
        "upstream_syncs": [],
    }
    _write_manifest(manifest_path, manifest)
    result = dict(manifest)
    result["baseline_path"] = str(snapshot)
    result["manifest_path"] = str(manifest_path)
    return result


def verify_task_baseline(
    *,
    run_dir: Path,
    run_id: str,
    code: str,
    approved_baseline_hashes: dict[str, Any],
    write_set: list[str],
    integration_sha: str,
) -> dict[str, Any]:
    manifest = _load_manifest(Path(run_dir), code)
    _bindings_match(
        manifest, run_id=run_id, task_code=code,
        approved_baseline_hashes=approved_baseline_hashes, write_set=write_set,
    )
    if integration_sha and manifest.get("integration_sha") != integration_sha:
        raise BaselineError(
            "baseline_integration_mismatch",
            f"baseline is pinned to {manifest.get('integration_sha')}, attempt expects {integration_sha}",
        )
    return manifest


def _run_git(cwd: Path, *args: str) -> tuple[int, str]:
    proc = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    return proc.returncode, proc.stdout + proc.stderr


def _run_git_bytes(cwd: Path, *args: str) -> tuple[int, bytes]:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True)
    return proc.returncode, proc.stdout


def _scope_covers(path: str, write_set: list[str]) -> bool:
    for raw in write_set:
        try:
            if path_in_scope(path, raw):
                return True
        except ValueError:
            continue
    return False


def _current_entry(path: Path) -> SnapshotEntry | None:
    if not path.exists() and not path.is_symlink():
        return None
    info = os.lstat(path)
    import stat as stat_module

    if stat_module.S_ISLNK(info.st_mode):
        return SnapshotEntry("symlink", os.readlink(path))
    if stat_module.S_ISREG(info.st_mode):
        return SnapshotEntry("file", _hash_file(path))
    return SnapshotEntry("other", str(stat_module.S_IFMT(info.st_mode)))


def _changed_paths(repo: Path, old_sha: str, new_sha: str) -> list[tuple[str, str]]:
    code, output = _run_git(repo, "diff", "--no-renames", "--name-status", old_sha, new_sha, "--")
    if code != 0:
        raise BaselineError("upstream_diff_failed", output[:1000])
    changes: list[tuple[str, str]] = []
    for line in output.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        status, path = parts[0].strip(), parts[-1].strip()
        if _safe_rel(path):
            changes.append((status[:1], path))
    return changes


def compute_upstream_sync_plan(
    *,
    run_dir: Path,
    code: str,
    wt: Path,
    new_integration_sha: str,
    repo: Path,
    write_set: list[str],
) -> dict[str, Any]:
    """Identify upstream paths the worker left exactly at baseline content.

    Only those paths may be refreshed.  Worker modifications/deletions stay
    untouched so the diff gate still sees them; write_set paths are never
    overwritten by upstream sync.
    """
    manifest = _load_manifest(Path(run_dir), code, verify_snapshot=False)
    old_sha = str(manifest.get("integration_sha") or "")
    if not old_sha or old_sha == new_integration_sha:
        return {"old_sha": old_sha, "new_sha": new_integration_sha, "paths": [], "statuses": {}}
    entries = _entries_from_json(manifest["entries"])
    changes = _changed_paths(Path(repo), old_sha, new_integration_sha)
    eligible: list[str] = []
    statuses: dict[str, str] = {}
    for status, path in changes:
        if _scope_covers(path, write_set):
            continue
        old_entry = entries.get(path)
        current = _current_entry(Path(wt) / path)
        if old_entry is None:
            if current is not None:
                continue
        else:
            if current is None or current != old_entry:
                continue
        eligible.append(path)
        statuses[path] = status
    return {
        "old_sha": old_sha,
        "new_sha": new_integration_sha,
        "paths": sorted(set(eligible)),
        "statuses": statuses,
    }


def apply_upstream_sync(
    *,
    run_dir: Path,
    code: str,
    repo: Path,
    new_integration_sha: str,
    plan: dict[str, Any],
) -> list[str]:
    """Update baseline snapshot entries for the paths approved by the plan."""
    run_dir = Path(run_dir)
    manifest = _load_manifest(run_dir, code, verify_snapshot=False)
    snapshot = _snapshot_dir(run_dir, code)
    synced: list[str] = []
    for path in plan.get("paths") or []:
        if not _safe_rel(str(path)):
            raise BaselineError("invalid_upstream_path", str(path))
        status = str((plan.get("statuses") or {}).get(path) or "")
        target = snapshot / path
        if status == "D":
            if target.is_symlink() or target.is_file():
                target.unlink()
                synced.append(path)
            elif target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
                synced.append(path)
            continue
        code_ls, listing = _run_git(repo, "ls-tree", new_integration_sha, "--", path)
        if code_ls != 0:
            raise BaselineError("upstream_read_failed", listing[:1000])
        fields = listing.strip().split()
        if not fields:
            continue
        mode = fields[0]
        if mode not in {"100644", "100755"}:
            # Symlinks/submodules are never trusted baseline files.
            continue
        code_show, data = _run_git_bytes(repo, "show", f"{new_integration_sha}:{path}")
        if code_show != 0:
            raise BaselineError("upstream_read_failed", path)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_symlink() or target.is_file():
            target.unlink()
        target.write_bytes(data)
        synced.append(path)
    if synced:
        entries = snapshot_workspace(snapshot)
        manifest["entries"] = _entries_json(entries)
    old_sha = str(plan.get("old_sha") or "")
    if old_sha and old_sha != new_integration_sha:
        manifest["integration_sha"] = new_integration_sha
        syncs = manifest.setdefault("upstream_syncs", [])
        if not isinstance(syncs, list):
            syncs = []
            manifest["upstream_syncs"] = syncs
        syncs.append({
            "from_sha": old_sha,
            "to_sha": new_integration_sha,
            "paths": sorted(synced),
            "at": _now(),
        })
    if synced or (old_sha and old_sha != new_integration_sha):
        clean = {key: value for key, value in manifest.items()
                 if key not in {"baseline_path", "manifest_path"}}
        _write_manifest(_manifest_path(run_dir, code), clean)
    return sorted(synced)


def _test_names(text: str) -> list[str]:
    names = [m.group(0) for m in _PY_TEST_DEF.finditer(text)]
    names.extend(m.group("name") for m in _JS_TEST_ITER.finditer(text))
    return sorted(names)


def _latest_paths(run_dir: Path, code: str) -> tuple[Path, Path]:
    root = _root(run_dir, code)
    return root / "latest_tests.json", root / "latest_tests"


def record_passing_tests(
    *,
    run_dir: Path,
    code: str,
    candidate: Path,
    write_set: list[str],
) -> dict[str, Any]:
    """Retain test contents after a diff gate pass for later repair rounds."""
    run_dir = Path(run_dir)
    candidate = Path(candidate)
    manifest = _load_manifest(run_dir, code)
    baseline_entries = _entries_from_json(manifest["entries"])
    index_path, content_root = _latest_paths(run_dir, code)
    try:
        existing = json.loads(index_path.read_text(encoding="utf-8"))
        tests: dict[str, Any] = existing.get("tests", {}) if isinstance(existing, dict) else {}
    except (OSError, json.JSONDecodeError):
        tests = {}
    changed: list[str] = []
    for path, entry in snapshot_workspace(candidate).items():
        if entry.kind != "file" or not _test_file(path):
            continue
        if not _scope_covers(path, write_set):
            continue
        if baseline_entries.get(path) == entry:
            continue
        source = candidate / path
        try:
            text = source.read_text("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if "\x00" in text:
            continue
        target = content_root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(target, text)
        test_count, assertion_count = _test_inventory(text)
        tests[path] = {
            "sha256": entry.digest,
            "content_file": str(target.relative_to(_root(run_dir, code))),
            "test_count": test_count,
            "assertion_count": assertion_count,
            "test_names": _test_names(text),
        }
        changed.append(path)
    payload = {"schema": 1, "task_code": code, "updated_at": _now(), "tests": tests}
    write_text_atomic(index_path, json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return {"retained": sorted(changed), "total": len(tests)}


def check_protected_tests(
    *,
    run_dir: Path,
    code: str,
    candidate: Path,
    write_set: list[str],
) -> list[DiffViolation]:
    """Reject deletion/weakening of tests this task previously passed the gate with."""
    run_dir = Path(run_dir)
    candidate = Path(candidate)
    index_path, _ = _latest_paths(run_dir, code)
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, json.JSONDecodeError) as exc:
        return [DiffViolation("", "corrupt-protected-tests", str(exc))]
    tests = payload.get("tests") if isinstance(payload, dict) else None
    if not isinstance(tests, dict):
        return []
    violations: list[DiffViolation] = []
    for path, saved in sorted(tests.items()):
        if not _safe_rel(path):
            continue
        target = candidate / path
        if not target.is_file() or target.is_symlink():
            violations.append(DiffViolation(
                path, "test-deleted",
                "test retained from an earlier gate-passing attempt was deleted or replaced",
            ))
            continue
        try:
            text = target.read_text("utf-8")
        except (OSError, UnicodeDecodeError):
            violations.append(DiffViolation(path, "test-weakened", "test content is no longer readable UTF-8 text"))
            continue
        current_tests, current_asserts = _test_inventory(text)
        saved_tests = int(saved.get("test_count") or 0)
        saved_asserts = int(saved.get("assertion_count") or 0)
        saved_names = set(saved.get("test_names") or [])
        current_names = set(_test_names(text))
        missing_names = sorted(saved_names - current_names)
        if current_tests < saved_tests or (saved_asserts and current_asserts < saved_asserts) or missing_names:
            violations.append(DiffViolation(
                path, "test-weakened",
                f"retained tests/assertions={saved_tests}/{saved_asserts}, candidate={current_tests}/{current_asserts}"
                + (f", missing tests={missing_names}" if missing_names else ""),
            ))
    return violations


def cleanup_attempt_temp(*, run_dir: Path, code: str, attempt_id: str) -> list[str]:
    """Cancel cleanup removes only per-attempt temp dirs, never audit artifacts."""
    root = _root(Path(run_dir), code)
    removed: list[str] = []
    for name in (f"snapshot-tmp-{attempt_id}", f"attempt-tmp-{attempt_id}"):
        target = root / name
        if target.exists() or target.is_symlink():
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            else:
                target.unlink(missing_ok=True)
            removed.append(name)
    return removed


__all__ = [
    "BaselineError",
    "apply_upstream_sync",
    "check_protected_tests",
    "cleanup_attempt_temp",
    "compute_upstream_sync_plan",
    "prepare_task_baseline",
    "record_passing_tests",
    "verify_task_baseline",
]

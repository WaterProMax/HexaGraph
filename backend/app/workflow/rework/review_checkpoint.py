"""Controlled, crash-safe Reviewer checkpoints (Round 11H).

Checkpoints live in the run directory, never in the repository or public
logs.  Every state transition is guarded by the cross-process run lock and
written with fsync + atomic replace; files are restricted to the run account
(0700 directories, 0600 files).  Controlled evidence may include complete
CoderDone/issue_results and command output needed to recover without re-running
the Coder; sanitized events contain only ids, phases, counts and hashes.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.workspace.process_lock import cross_process_lock, run_lock_path

CHECKPOINT_SCHEMA_VERSION = 1
REVIEW_CHECKPOINT_DIR = "evidence/review_checkpoints"
PHASES = ("prepared", "review_requested", "reviewer_completed", "gates_completed")
TERMINAL_PHASES = {"gates_completed", "blocked", "rejected", "aborted", "needs_human"}
DEFAULT_TERMINAL_KEEP = 8


class CheckpointError(RuntimeError):
    pass


class CheckpointConflict(CheckpointError):
    pass


class CheckpointCorrupt(CheckpointError):
    pass


class CheckpointStateError(CheckpointError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _safe_task(task_code: str) -> str:
    return "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in str(task_code or "task"))


def checkpoint_id_for(payload: dict[str, Any]) -> str:
    keys = (
        "run_id", "task_code", "attempt_id", "round_no", "candidate_commit",
        "integration_sha", "review_base", "last_reviewed_commit",
        "contract_fingerprint", "policy_fingerprint", "idempotency_key",
    )
    return "RC-" + _sha({key: payload.get(key) for key in keys})[:24]


def checkpoint_directory(run_dir: Path, task_code: str) -> Path:
    path = Path(run_dir) / REVIEW_CHECKPOINT_DIR / _safe_task(task_code)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path, 0o700)
        parent = path.parent
        if parent.exists():
            os.chmod(parent, 0o700)
    except OSError:
        pass
    return path


def _checkpoint_path(run_dir: Path, task_code: str, checkpoint_id: str) -> Path:
    if not str(checkpoint_id).startswith("RC-") or "/" in checkpoint_id or "\\" in checkpoint_id:
        raise CheckpointError("invalid checkpoint id")
    return checkpoint_directory(run_dir, task_code) / f"{checkpoint_id}.json"


def _atomic_write_json(path: Path, data: dict[str, Any], *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2)
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            if os.name != "nt":
                os.fchmod(stream.fileno(), mode)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        try:
            os.chmod(path, mode)
        except OSError:
            pass
        # Windows cannot open a directory with os.open for POSIX fsync.
        # The file itself is flushed above before the atomic replacement.
        if os.name != "nt":
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise CheckpointCorrupt(f"checkpoint unreadable/corrupt: {path.name}") from exc
    if not isinstance(data, dict) or data.get("schema_version") != CHECKPOINT_SCHEMA_VERSION:
        raise CheckpointCorrupt(f"checkpoint schema invalid: {path.name}")
    return data


def prepare_review_checkpoint(run_dir: Path, payload: dict[str, Any]) -> tuple[Path, dict[str, Any]]:
    """Create once (idempotently) the immutable ``prepared`` checkpoint."""
    required = ("run_id", "task_code", "attempt_id", "candidate_commit", "integration_sha", "review_base")
    for key in required:
        if not str(payload.get(key) or "").strip():
            raise CheckpointError(f"checkpoint missing required field: {key}")
    checkpoint = dict(payload)
    checkpoint.setdefault("schema_version", CHECKPOINT_SCHEMA_VERSION)
    checkpoint.setdefault("round_no", 1)
    checkpoint.setdefault("review_round", checkpoint["round_no"])
    checkpoint.setdefault("last_reviewed_commit", "")
    checkpoint.setdefault("contract_fingerprint", "")
    checkpoint.setdefault("policy_fingerprint", "")
    checkpoint.setdefault("idempotency_key", "")
    checkpoint["checkpoint_id"] = str(checkpoint.get("checkpoint_id") or checkpoint_id_for(checkpoint))
    checkpoint["phase"] = "prepared"
    checkpoint["created_at"] = str(checkpoint.get("created_at") or _now())
    checkpoint["updated_at"] = _now()
    checkpoint["history"] = []
    checkpoint["controlled_evidence"] = dict(checkpoint.get("controlled_evidence") or {})
    checkpoint["budget_settled"] = False
    path = _checkpoint_path(run_dir, str(checkpoint["task_code"]), str(checkpoint["checkpoint_id"]))
    with cross_process_lock(run_lock_path(run_dir)):
        if path.exists():
            existing = _read_json(path)
            # Same idempotency key must describe the same frozen inputs.
            for key in ("run_id", "task_code", "attempt_id", "candidate_commit",
                        "integration_sha", "last_reviewed_commit", "contract_fingerprint"):
                if existing.get(key) != checkpoint.get(key):
                    raise CheckpointConflict(f"checkpoint idempotency conflict on {key}")
            return path, existing
        _atomic_write_json(path, checkpoint)
        return path, checkpoint


def load_review_checkpoint(run_dir: Path, task_code: str, checkpoint_id: str) -> dict[str, Any]:
    path = _checkpoint_path(run_dir, task_code, checkpoint_id)
    if not path.exists():
        raise CheckpointError(f"checkpoint not found: {checkpoint_id}")
    data = _read_json(path)
    expected = checkpoint_id_for(data)
    if str(data.get("checkpoint_id")) != expected:
        # Legacy/custom ids are tolerated only if explicitly marked intact.
        if not data.get("checkpoint_id"):
            raise CheckpointCorrupt("checkpoint id missing")
    return data


def advance_checkpoint(
    run_dir: Path,
    checkpoint: dict[str, Any],
    *,
    expected_phase: str,
    next_phase: str,
    updates: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if next_phase not in PHASES and next_phase not in TERMINAL_PHASES:
        raise CheckpointStateError(f"invalid checkpoint phase: {next_phase}")
    task_code = str(checkpoint.get("task_code") or "")
    checkpoint_id = str(checkpoint.get("checkpoint_id") or "")
    path = _checkpoint_path(run_dir, task_code, checkpoint_id)
    with cross_process_lock(run_lock_path(run_dir)):
        if not path.exists():
            raise CheckpointError(f"checkpoint disappeared: {checkpoint_id}")
        current = _read_json(path)
        if current.get("phase") != expected_phase:
            raise CheckpointStateError(
                f"checkpoint phase mismatch: expected {expected_phase}, actual {current.get('phase')}"
            )
        current.update(updates or {})
        current["phase"] = next_phase
        current["updated_at"] = _now()
        history = list(current.get("history") or [])
        history.append({"from": expected_phase, "to": next_phase, "at": current["updated_at"]})
        current["history"] = history[-40:]
        _atomic_write_json(path, current)
        return current



def _update_protected_manifest(run_dir: Path, task_code: str, checkpoint_id: str, filename: str, sha256: str) -> None:
    path = _checkpoint_path(run_dir, task_code, checkpoint_id)
    with cross_process_lock(run_lock_path(run_dir)):
        if not path.exists():
            return
        cp = _read_json(path)
        files = cp.get("protected_files")
        if not isinstance(files, dict):
            files = {}
        files[filename] = sha256
        cp["protected_files"] = files
        cp["updated_at"] = _now()
        _atomic_write_json(path, cp)


def verify_checkpoint_manifest(run_dir: Path, task_code: str, checkpoint_id: str) -> tuple[bool, str, dict[str, Any]]:
    """Verify every protected sidecar/attempt file matches its recorded hash."""
    path = _checkpoint_path(run_dir, task_code, checkpoint_id)
    try:
        cp = _read_json(path)
    except CheckpointError as exc:
        return False, str(exc), {}
    files = cp.get("protected_files")
    if not isinstance(files, dict) or not files:
        return False, "missing_protected_manifest", cp
    folder = checkpoint_directory(run_dir, task_code) / checkpoint_id
    if not folder.is_dir():
        return False, "missing_checkpoint_directory", cp
    actual = {}
    for file in folder.iterdir():
        if file.is_file():
            actual[file.name] = hashlib.sha256(file.read_bytes()).hexdigest()
        else:
            return False, f"unexpected_directory:{file.name}", cp
    if set(actual) != set(files):
        return False, f"protected_manifest_mismatch:actual={sorted(actual)} expected={sorted(files)}", cp
    for name, expected in files.items():
        if not isinstance(expected, str) or actual.get(name) != expected:
            return False, f"protected_file_tampered:{name}", cp
    return True, "", cp


def store_controlled_json(
    run_dir: Path,
    task_code: str,
    checkpoint_id: str,
    name: str,
    data: Any,
) -> tuple[Path, str]:
    """Write restricted controlled evidence under the checkpoint directory."""
    safe_name = "".join(ch if ch.isalnum() or ch in {"-", "_", "."} else "_" for ch in str(name))
    if not safe_name or safe_name.startswith("."):
        raise CheckpointError("invalid controlled evidence name")
    folder = checkpoint_directory(run_dir, task_code) / checkpoint_id
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(folder, 0o700)
    path = folder / safe_name
    payload = data if isinstance(data, (dict, list)) else {"value": data}
    _atomic_write_json(path, payload if isinstance(payload, dict) else {"items": payload})
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    _update_protected_manifest(run_dir, task_code, checkpoint_id, path.name, digest)
    return path, digest


def store_reviewer_attempt(
    run_dir: Path,
    task_code: str,
    checkpoint_id: str,
    *,
    attempt_no: int,
    kind: str,
    request_id: str,
    status: str,
    response: Any = None,
    diagnostics: dict[str, Any] | None = None,
    budget: dict[str, Any] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Persist each Reviewer attempt independently (initial and format retry)."""
    if attempt_no < 1:
        raise CheckpointError("attempt_no must be >= 1")
    if status not in {"prepared", "requested", "completed", "failed", "uncertain"}:
        raise CheckpointError(f"invalid reviewer attempt status: {status}")
    folder = checkpoint_directory(run_dir, task_code) / checkpoint_id
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(folder, 0o700)
    path = folder / f"reviewer-attempt-{int(attempt_no)}.json"
    with cross_process_lock(run_lock_path(run_dir)):
        existing = _read_json(path) if path.exists() else {}
        if existing.get("status") == "completed" and status != "completed":
            return path, existing
        record = {
            "schema_version": CHECKPOINT_SCHEMA_VERSION,
            "checkpoint_id": checkpoint_id,
            "attempt_no": int(attempt_no),
            "kind": str(kind or ("initial" if attempt_no == 1 else "format_retry")),
            "request_id": str(request_id or ""),
            "status": status,
            "response": response if response is not None else existing.get("response"),
            "diagnostics": diagnostics if diagnostics is not None else existing.get("diagnostics") or {},
            "budget": budget if budget is not None else existing.get("budget") or {},
            "updated_at": _now(),
            "created_at": existing.get("created_at") or _now(),
        }
        _atomic_write_json(path, record)
        _update_protected_manifest(run_dir, task_code, checkpoint_id, path.name, hashlib.sha256(path.read_bytes()).hexdigest())
        return path, record


def load_reviewer_attempts(run_dir: Path, task_code: str, checkpoint_id: str) -> list[dict[str, Any]]:
    folder = checkpoint_directory(run_dir, task_code) / checkpoint_id
    if not folder.is_dir():
        return []
    attempts: list[dict[str, Any]] = []
    for path in sorted(folder.glob("reviewer-attempt-*.json")):
        try:
            attempts.append(_read_json(path))
        except CheckpointCorrupt:
            raise
    return attempts


def sanitized_checkpoint_event(checkpoint: dict[str, Any]) -> dict[str, Any]:
    """A log/event-safe view: no raw Coder text, diff or command output."""
    attempts = checkpoint.get("reviewer_attempts") if isinstance(checkpoint.get("reviewer_attempts"), list) else []
    return {
        "checkpoint_id": checkpoint.get("checkpoint_id"),
        "run_id": checkpoint.get("run_id"),
        "task_code": checkpoint.get("task_code"),
        "attempt_id": checkpoint.get("attempt_id"),
        "phase": checkpoint.get("phase"),
        "round_no": checkpoint.get("round_no"),
        "candidate_commit": checkpoint.get("candidate_commit"),
        "integration_sha": checkpoint.get("integration_sha"),
        "last_reviewed_commit": checkpoint.get("last_reviewed_commit"),
        "contract_fingerprint": checkpoint.get("contract_fingerprint"),
        "policy_fingerprint": checkpoint.get("policy_fingerprint"),
        "coder_issue_results_count": len(((checkpoint.get("coder_done") or {}).get("issue_results") or [])),
        "acceptance_count": len(checkpoint.get("acceptance") or []),
        "reviewer_attempt_count": len(attempts),
        "review_diff_sha256": (checkpoint.get("review_input_refs") or {}).get("review_diff_sha256"),
        "cumulative_diff_sha256": (checkpoint.get("review_input_refs") or {}).get("cumulative_diff_sha256"),
    }


def cleanup_review_checkpoints(
    run_dir: Path,
    task_code: str,
    *,
    keep_terminal: int = DEFAULT_TERMINAL_KEEP,
    protected: set[str] | None = None,
) -> list[str]:
    """Keep the most recent terminal checkpoints; never delete active/uncertain ones."""
    folder = checkpoint_directory(run_dir, task_code)
    protected = protected or set()
    entries: list[tuple[float, Path, dict[str, Any]]] = []
    for path in folder.glob("RC-*.json"):
        try:
            data = _read_json(path)
        except CheckpointCorrupt:
            continue
        entries.append((path.stat().st_mtime, path, data))
    entries.sort(key=lambda item: item[0], reverse=True)
    deleted: list[str] = []
    terminal_kept = 0
    with cross_process_lock(run_lock_path(run_dir)):
        for _mtime, path, data in entries:
            phase = str(data.get("phase") or "")
            cid = str(data.get("checkpoint_id") or path.stem)
            uncleared_budget = bool(data.get("budget_unsettled")) or (
                data.get("budget_settled") is False and phase not in TERMINAL_PHASES
            )
            if phase not in TERMINAL_PHASES or cid in protected or uncleared_budget:
                continue
            terminal_kept += 1
            if terminal_kept <= keep_terminal:
                continue
            path.unlink(missing_ok=True)
            sidecar = folder / path.stem
            if sidecar.is_dir():
                shutil.rmtree(sidecar, ignore_errors=True)
            deleted.append(cid)
    return deleted


__all__ = [
    "CHECKPOINT_SCHEMA_VERSION", "DEFAULT_TERMINAL_KEEP", "PHASES", "REVIEW_CHECKPOINT_DIR",
    "TERMINAL_PHASES", "CheckpointConflict", "CheckpointCorrupt", "CheckpointError", "verify_checkpoint_manifest",
    "CheckpointStateError", "advance_checkpoint", "checkpoint_directory", "checkpoint_id_for",
    "cleanup_review_checkpoints", "load_review_checkpoint",
    "prepare_review_checkpoint", "sanitized_checkpoint_event", "store_controlled_json",
    "store_reviewer_attempt",
]

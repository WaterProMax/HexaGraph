"""Read-only checks for a stopped candidate and independent probe evidence."""

import json
from pathlib import Path

from app.execution.baseline import hash_artifact


def delivery_digests(bundle: Path, probe: Path) -> tuple[str, str]:
    if bundle.is_symlink() or not bundle.is_dir() or probe.is_symlink() or not probe.is_file():
        raise ValueError("Expected a clean directory and a regular probe file")
    if probe.resolve().is_relative_to(bundle.resolve()):
        raise ValueError("Keep probe outside the candidate")
    files = {}
    for path in bundle.rglob("*"):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError("Invalid candidate entry")
        if path.is_file():
            files[path.relative_to(bundle).as_posix()] = hash_artifact(path.read_bytes())
    if not files or not probe.stat().st_size:
        raise ValueError("Empty candidate or probe")
    return hash_artifact(files), hash_artifact(probe.read_bytes())


def _valid_log(root: Path, raw: str) -> bool:
    if not isinstance(raw, str) or not raw or "\0" in raw or "\\" in raw:
        return False
    path = Path(raw)
    if path.is_absolute() or ".." in path.parts or root.is_symlink():
        return False
    current = root
    try:
        for part in path.parts:
            current /= part
            if current.is_symlink():
                return False
        return (current.resolve(strict=True).is_relative_to(root.resolve(strict=True))
                and current.is_file() and current.stat().st_size > 0)
    except (OSError, RuntimeError):
        return False


def receipt_errors(receipt: dict, source_digest: str, probe_digest: str, required: set[str],
                   evidence_root: Path, run_id: str, plan_version: int) -> list[str]:
    if not isinstance(receipt, dict) or not required:
        return ["Missing receipt or approved cases"]
    expected = dict(source_digest=source_digest, probe_digest=probe_digest, run_id=run_id,
                    plan_version=plan_version, termination_confirmed=True)
    errors = [key for key, value in expected.items()
              if not value or type(receipt.get(key)) is not type(value) or receipt.get(key) != value]
    cases = receipt.get("cases")
    if not isinstance(cases, list) or not cases:
        return errors + ["Missing cases"]
    seen = set()
    for row in cases:
        key = row.get("id") if isinstance(row, dict) else None
        if not isinstance(key, str) or not key.strip() or key in seen:
            errors.append("Invalid or duplicate case")
            continue
        seen.add(key)
        if row.get("passed") is not True or row.get("skipped") is not False or row.get("failed", False) is not False:
            errors.append(f"Unverified case: {key}")
        if not _valid_log(evidence_root, row.get("evidence_path")):
            errors.append(f"Invalid evidence: {key}")
    return errors + [f"Missing case: {key}" for key in sorted(required - seen)]


def probe_log_errors(receipt: dict, source_digest: str, probe_digest: str, required: set[str],
                     evidence_root: Path, run_id: str, plan_version: int) -> list[str]:
    """Delivery gate: check receipt plus one independent JSON observation per case."""
    errors = receipt_errors(receipt, source_digest, probe_digest, required, evidence_root, run_id, plan_version)
    if errors:
        return errors
    for case in receipt["cases"]:
        expected = dict(run_id=run_id, plan_version=plan_version, source_digest=source_digest,
                        probe_digest=probe_digest, id=case["id"], passed=True, skipped=False)
        try:
            log = json.loads((evidence_root / case["evidence_path"]).read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            log = None
        if (not isinstance(log, dict)
                or any(type(log.get(k)) is not type(v) or log[k] != v for k, v in expected.items())
                or log.get("failed", False) is not False
                or any(not isinstance(log.get(k), str) or not log[k].strip() for k in ("before", "after"))):
            errors.append(f"Missing or mismatched probe observation: {case['id']}")
    return errors

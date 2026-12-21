"""Post-execution diff gate: unauthorized paths, symlinks and weakened tests fail.

The gate is deliberately independent of the scheduler's success signal.  It
compares an immutable baseline snapshot with a candidate workspace and returns
explicit violations; it never silently drops an unsafe change and reports a
successful execution.
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path

from app.errors import WriteDenied
from app.execution.scope_paths import normalize_scope_path, path_in_scope

_TEST_NAME = re.compile(r"(?:^test_.*\.py$|_test\.py$|\.(?:test|spec)\.[cm]?[jt]sx?$)")
_PY_TEST_DEF = re.compile(r"(?m)^\s*(?:async\s+)?def\s+test_[A-Za-z0-9_]+\s*\(")
_JS_TEST_DEF = re.compile(r"(?m)\b(?:it|test)\s*\(\s*(['\"`])(?P<name>.+?)\1")
_ASSERTION = re.compile(r"(?m)\b(?:assert\b|expect\s*\(|assert_eq|assertEqual|should\s*\()")


@dataclass(frozen=True)
class SnapshotEntry:
    kind: str  # file | symlink | other
    digest: str


@dataclass(frozen=True)
class WorkspaceChange:
    path: str
    kind: str  # added | modified | deleted
    renamed_from: str = ""


@dataclass(frozen=True)
class DiffViolation:
    path: str
    reason: str
    detail: str = ""


@dataclass
class DiffGateResult:
    changes: list[WorkspaceChange] = field(default_factory=list)
    violations: list[DiffViolation] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.violations

    @property
    def changed_paths(self) -> list[str]:
        return sorted(change.path for change in self.changes)


class DiffGateRejected(WriteDenied):
    def __init__(self, violations: list[DiffViolation]) -> None:
        self.violations = list(violations)
        message = "diff gate rejected: " + "; ".join(
            f"{item.path} ({item.reason})" for item in violations
        )
        super().__init__(message)


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _entry(path: Path) -> SnapshotEntry:
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode):
        try:
            target = os.readlink(path)
        except OSError:
            target = ""
        return SnapshotEntry("symlink", target)
    if stat.S_ISREG(info.st_mode):
        return SnapshotEntry("file", _hash_file(path))
    return SnapshotEntry("other", stat.S_IFMT(info.st_mode).__str__())


def snapshot_workspace(root: Path) -> dict[str, SnapshotEntry]:
    """Snapshot files and symlinks without following links."""
    root = root.resolve()
    result: dict[str, SnapshotEntry] = {}
    if not root.is_dir():
        return result
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        directory = Path(dirpath)
        for name in list(dirnames):
            candidate = directory / name
            if candidate.is_symlink():
                dirnames.remove(name)
                rel = candidate.relative_to(root).as_posix()
                result[rel] = _entry(candidate)
        for name in filenames:
            candidate = directory / name
            rel = candidate.relative_to(root).as_posix()
            result[rel] = _entry(candidate)
    return result


def _safe_relative(path: str) -> bool:
    if not path or "\x00" in path or path.startswith("/") or "\\" in path:
        return False
    parts = path.rstrip("/").split("/")
    return "." not in parts and ".." not in parts and bool(path.strip("/"))


def _is_artifact(path: str, patterns: list[str]) -> bool:
    for pattern in patterns:
        if path_in_scope(path, pattern):
            return True
        # Cache/build artifacts may appear at any depth (e.g. src/__pycache__).
        normalized = pattern.rstrip("/")
        if "/" not in normalized and any(
            fnmatch.fnmatchcase(part.casefold(), normalized.casefold())
            for part in path.split("/")
        ):
            return True
    return False


def _test_inventory(text: str) -> tuple[int, int]:
    names = _PY_TEST_DEF.findall(text) + [m.group("name") for m in _JS_TEST_DEF.finditer(text)]
    return len(names), len(_ASSERTION.findall(text))


def _test_file(path: str) -> bool:
    lowered = path.casefold()
    if not (lowered.startswith("tests/") or "/tests/" in lowered or "/test/" in lowered):
        # A production filename such as ``src/latest.ts`` is not a test file.
        if not _TEST_NAME.search(lowered.rsplit("/", 1)[-1]):
            return False
    return bool(_TEST_NAME.search(lowered.rsplit("/", 1)[-1])) or lowered.endswith(
        ("_test.py", ".test.py", ".test.js", ".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx")
    )


def check_diff_gate(
    *,
    baseline: Path,
    candidate: Path,
    write_set: list[str],
    artifact_patterns: list[str] | None = None,
    test_paths: list[str] | None = None,
) -> DiffGateResult:
    """Verify every candidate change against the approved write set.

    Raises ``ValueError`` for an invalid/escaping write_set entry.  All unsafe
    candidate changes are returned as explicit violations for the caller.
    """
    baseline = Path(baseline).resolve()
    candidate = Path(candidate).resolve()
    scope = [normalize_scope_path(item) for item in (write_set or [])]
    artifacts = [normalize_scope_path(item) for item in (artifact_patterns or [])]
    for item in scope + artifacts:
        if item.startswith("/"):
            raise ValueError(f"scope path must be repo-relative: {item!r}")

    before = snapshot_workspace(baseline)
    after = snapshot_workspace(candidate)
    result = DiffGateResult()

    # Detect renames conservatively: a deleted and an added regular file with
    # the same content digest, when the pairing is unambiguous.
    deleted_by_digest: dict[str, list[str]] = {}
    for path in sorted(set(before) - set(after)):
        entry = before[path]
        if entry.kind == "file":
            deleted_by_digest.setdefault(entry.digest, []).append(path)
    added_by_digest: dict[str, list[str]] = {}
    for path in sorted(set(after) - set(before)):
        entry = after[path]
        if entry.kind == "file":
            added_by_digest.setdefault(entry.digest, []).append(path)
    rename_from: dict[str, str] = {}
    for digest, added_paths in added_by_digest.items():
        deleted_paths = deleted_by_digest.get(digest, [])
        if len(added_paths) == 1 and len(deleted_paths) == 1:
            rename_from[added_paths[0]] = deleted_paths[0]

    for path in sorted(set(before) | set(after)):
        old = before.get(path)
        new = after.get(path)
        if old == new:
            continue
        if not _safe_relative(path):
            result.violations.append(DiffViolation(path, "invalid-path", "path is not repo-relative"))
            continue
        kind = "added" if old is None else ("deleted" if new is None else "modified")
        result.changes.append(WorkspaceChange(path, kind, rename_from.get(path, "")))

        # Explicit temporary artifacts (node_modules, caches, build output)
        # are outside the delivered source diff, including dependency symlinks
        # created by package managers inside those directories.
        if _is_artifact(path, artifacts):
            result.ignored.append(path)
            continue
        # Symlinks are never acceptable in a candidate source diff, whether or
        # not their lexical path is in the write set.
        changed_entries = [entry for entry in (old, new) if entry is not None]
        if any(entry.kind == "symlink" for entry in changed_entries):
            details = []
            for entry in changed_entries:
                if entry.kind == "symlink":
                    target = Path(entry.digest)
                    resolved = (candidate / path).resolve() if new is not None else (baseline / path).resolve()
                    escape = not (
                        str(resolved).startswith(str(candidate) + os.sep)
                        or resolved == candidate
                        or str(resolved).startswith(str(baseline) + os.sep)
                        or resolved == baseline
                    )
                    details.append(f"target={entry.digest!r}" + (" (escapes workspace)" if escape else ""))
            result.violations.append(DiffViolation(path, "symlink", "; ".join(details)))
            continue
        if any(entry.kind == "other" for entry in changed_entries):
            result.violations.append(DiffViolation(path, "unsupported-file-type", "not a regular file"))
            continue
        if not any(path_in_scope(path, item) for item in scope):
            result.violations.append(
                DiffViolation(path, "outside-write-set", f"changed path is not covered by write_set: {path}")
            )
            continue
        # Baseline test deletion/weakening is always rejected, even when the
        # test path is inside the task's write set.
        if old is not None and _test_file(path):
            if new is None:
                result.violations.append(DiffViolation(path, "test-deleted", "baseline test file was deleted"))
                continue
            if old.kind == "file" and new.kind == "file":
                old_tests, old_asserts = _test_inventory((baseline / path).read_text("utf-8", errors="replace"))
                new_tests, new_asserts = _test_inventory((candidate / path).read_text("utf-8", errors="replace"))
                if new_tests < old_tests or (old_asserts and new_asserts < old_asserts):
                    result.violations.append(
                        DiffViolation(
                            path,
                            "test-weakened",
                            f"baseline tests/assertions={old_tests}/{old_asserts}, candidate={new_tests}/{new_asserts}",
                        )
                    )
    for explicit in test_paths or []:
        if explicit in before and not (after.get(explicit) == before.get(explicit)):
            if not any(v.path == explicit and v.reason.startswith("test-") for v in result.violations):
                result.violations.append(DiffViolation(explicit, "test-deleted", "protected test changed"))
    return result


def enforce_diff_gate(**kwargs) -> DiffGateResult:
    result = check_diff_gate(**kwargs)
    if not result.ok:
        raise DiffGateRejected(result.violations)
    return result


__all__ = [
    "DiffGateRejected",
    "DiffGateResult",
    "DiffViolation",
    "SnapshotEntry",
    "WorkspaceChange",
    "check_diff_gate",
    "enforce_diff_gate",
    "snapshot_workspace",
]

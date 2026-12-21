"""Repo-relative scope path normalization and strict overlap detection.

Adapted from Olympus4SWE's conservative scope helper (MIT, see
``THIRD_PARTY_NOTICES/Olympus4SWE-LICENSE.txt``).  HexaGraph rejects more
escapes and applies segment-level glob matching so ``*`` never crosses a path
separator.
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Collection, Iterable
from functools import lru_cache
from pathlib import PurePosixPath

_GLOB_CHARS = ("*", "?", "[")
_DRIVE = re.compile(r"^[A-Za-z]:")


def normalize_scope_path(raw: str) -> str:
    """Normalize a repo-relative POSIX scope pattern or raise ``ValueError``."""
    if not isinstance(raw, str):
        raise ValueError(f"scope path must be a string, got {type(raw).__name__}")
    cleaned = raw.strip().replace("\\", "/")
    if not cleaned:
        raise ValueError("scope path cannot be empty")
    if "\x00" in cleaned:
        raise ValueError(f"scope path cannot contain NUL: {raw!r}")
    if cleaned.startswith("/") or _DRIVE.match(cleaned) or cleaned.startswith("//"):
        raise ValueError(f"scope path must be repo-relative: {raw!r}")
    trailing = cleaned.endswith("/")
    pure = PurePosixPath(cleaned.rstrip("/") or ".")
    if any(part == ".." for part in pure.parts):
        raise ValueError(f"scope path cannot contain '..': {raw!r}")
    if any(part in {"", "."} for part in pure.parts):
        raise ValueError(f"scope path contains an empty or current-directory segment: {raw!r}")
    normalized = pure.as_posix()
    if normalized == ".":
        return "." if not trailing else "./"
    return f"{normalized}/" if trailing else normalized


def _has_glob(text: str) -> bool:
    return any(char in text for char in _GLOB_CHARS)


def _glob_literal_prefix(pattern: str) -> str:
    cut = min((pattern.find(char) for char in _GLOB_CHARS if char in pattern), default=len(pattern))
    return pattern[:cut]


def _segments(path: str) -> list[str]:
    body = path.rstrip("/")
    if body in {"", "."}:
        return []
    return body.split("/")


def _segment_is_glob(segment: str) -> bool:
    return _has_glob(segment)


@lru_cache(maxsize=4096)
def _segment_compatible(a: str, b: str) -> bool:
    """Whether two single path segments have a non-empty intersection."""
    ca, cb = a.casefold(), b.casefold()
    if a == "**" or b == "**":
        return True
    glob_a, glob_b = _segment_is_glob(a), _segment_is_glob(b)
    if not glob_a and not glob_b:
        return ca == cb
    if glob_a and not glob_b:
        return fnmatch.fnmatchcase(cb, ca)
    if glob_b and not glob_a:
        return fnmatch.fnmatchcase(ca, cb)
    # Two glob segments: treat as compatible unless both are fixed single-char
    # classes with no common character.   Conservatively accepting a conflict
    # is safe; silently missing one is not.
    return True


@lru_cache(maxsize=4096)
def _parts_overlap(a: tuple[str, ...], b: tuple[str, ...]) -> bool:
    """Strict segment-level overlap; ``*`` and ``?`` never cross ``/``."""
    if not a or not b:
        # Empty/root scope covers the whole repository.
        return True
    head_a, tail_a = a[0], a[1:]
    head_b, tail_b = b[0], b[1:]
    if head_a == "**":
        return _parts_overlap(a[1:], b) or _parts_overlap(a, tail_b)
    if head_b == "**":
        return _parts_overlap(a, b[1:]) or _parts_overlap(tail_a, b)
    if not _segment_compatible(head_a, head_b):
        return False
    if not tail_a or not tail_b:
        # One scope is a directory/path prefix of the other.
        return True
    return _parts_overlap(tail_a, tail_b)


def paths_overlap(a_raw: str, b_raw: str) -> bool:
    """Return True when two normalized scope patterns can name the same path."""
    a = normalize_scope_path(a_raw)
    b = normalize_scope_path(b_raw)
    if a in {".", "./"} or b in {".", "./"}:
        return True
    a_parts = tuple(a.rstrip("/").split("/"))
    b_parts = tuple(b.rstrip("/").split("/"))
    if len(a_parts) == len(b_parts) and a.casefold() == b.casefold():
        return True
    return _parts_overlap(a_parts, b_parts)


def scopes_overlap(scope_a: Iterable[str], scope_b: Iterable[str]) -> list[tuple[str, str]]:
    """Return conflicting pairs between two scope collections."""
    left = list(scope_a)
    right = list(scope_b)
    return [(a, b) for a in left for b in right if paths_overlap(a, b)]


def overlap_messages(label: str, left: Collection[str], right: Collection[str]) -> list[str]:
    return [f"{label}: {a}<->{b}" for a, b in scopes_overlap(left, right)]


def normalized_scopes(raw_paths: Collection[str], label: str, issues: list[str]) -> list[str]:
    result: list[str] = []
    for raw in raw_paths:
        try:
            result.append(normalize_scope_path(raw))
        except ValueError as exc:
            issues.append(f"{label} invalid path ({raw}): {exc}")
    return result


def path_in_scope(path: str, scope: str) -> bool:
    """Return whether concrete repo path ``path`` is covered by one pattern.

    A scope entry also covers descendants, matching the executor's historical
    write-set semantics; segment matching stays strict so a wildcard never
    consumes a path separator.
    """
    concrete = normalize_scope_path(path)
    pattern = normalize_scope_path(scope)
    if pattern in {".", "./"}:
        return True
    parts = tuple(concrete.rstrip("/").split("/"))
    pat = tuple(pattern.rstrip("/").split("/"))

    def match(i: int, j: int) -> bool:
        if j == len(pat):
            # A matched directory/pattern covers every descendant path.
            return True
        if pat[j] == "**":
            if match(i, j + 1):
                return True
            return i < len(parts) and match(i + 1, j)
        if i == len(parts):
            return False
        return _segment_compatible(pat[j], parts[i]) and match(i + 1, j + 1)

    return match(0, 0)


__all__ = [
    "normalize_scope_path",
    "normalized_scopes",
    "overlap_messages",
    "path_in_scope",
    "paths_overlap",
    "scopes_overlap",
]

"""Cross-process, re-entrant run lock built on a single run lock file.

The asyncio/thread locks only serialize one Python process.  Checkpoint state
transitions, budget ledger read-modify-write and merge idempotency need an OS
level exclusive lock shared by every process touching the same run directory.
"""
from __future__ import annotations

import fcntl
import os
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

_GUARD = threading.RLock()
_HELD: dict[str, dict[str, object]] = {}


@contextmanager
def cross_process_lock(lock_path: Path, *, mode: int = 0o600) -> Iterator[None]:
    path = Path(lock_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    key = str(path.resolve())
    with _GUARD:
        held = _HELD.get(key)
        if held is not None:
            held["depth"] = int(held["depth"]) + 1
            try:
                yield
            finally:
                with _GUARD:
                    held["depth"] = int(held["depth"]) - 1
                    if int(held["depth"]) <= 0:
                        _HELD.pop(key, None)
                        fd = int(held["fd"])
                        try:
                            fcntl.flock(fd, fcntl.LOCK_UN)
                        finally:
                            os.close(fd)
            return
        fd = os.open(path, os.O_CREAT | os.O_RDWR, mode)
        try:
            os.fchmod(fd, mode)
            fcntl.flock(fd, fcntl.LOCK_EX)
        except BaseException:
            os.close(fd)
            raise
        _HELD[key] = {"fd": fd, "depth": 1}
    try:
        yield
    finally:
        with _GUARD:
            held = _HELD.pop(key, None)
            if held is not None:
                fd = int(held["fd"])
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)


def run_lock_path(run_dir: Path) -> Path:
    return Path(run_dir) / ".run.lock"


__all__ = ["cross_process_lock", "run_lock_path"]

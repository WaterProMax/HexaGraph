"""Cross-process, re-entrant run lock built on a single run lock file.

The asyncio/thread locks only serialize one Python process.  Checkpoint state
transitions, budget ledger read-modify-write and merge idempotency need an OS
level exclusive lock shared by every process touching the same run directory.
"""
from __future__ import annotations

import errno
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

if os.name == "nt":
    import msvcrt
else:
    import fcntl

_GUARD = threading.RLock()
_HELD: dict[str, dict[str, object]] = {}


def _lock_file(fd: int) -> None:
    if os.name != "nt":
        fcntl.flock(fd, fcntl.LOCK_EX)
        return
    # Lock the same byte even for a newly created, empty lock file. LK_LOCK
    # has a finite retry limit; retry the nonblocking operation so a long
    # running owner has the same blocking semantics as POSIX flock.
    os.lseek(fd, 0, os.SEEK_SET)
    while True:
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return
        except OSError as exc:
            if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise
            time.sleep(0.05)


def _unlock_file(fd: int) -> None:
    if os.name == "nt":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextmanager
def cross_process_lock(lock_path: Path, *, mode: int = 0o600) -> Iterator[None]:
    path = Path(lock_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    key = os.path.normcase(str(path.resolve()))
    with _GUARD:
        # Keep process-wide re-entry: execution holds this OS lock across
        # awaits while ledger/checkpoint helpers may run in worker threads.
        # The existing run/ledger locks serialize those in-process writes.
        held = _HELD.get(key)
        if held is not None:
            held["depth"] = int(held["depth"]) + 1
        else:
            fd = os.open(path, os.O_CREAT | os.O_RDWR, mode)
            try:
                if os.name != "nt":
                    os.fchmod(fd, mode)
                _lock_file(fd)
            except BaseException:
                os.close(fd)
                raise
            held = {"fd": fd, "depth": 1}
            _HELD[key] = held
    # Never hold the bookkeeping mutex across yield/await: a nested execution
    # may await a ledger helper on another thread, which must be able to re-enter.
    try:
        yield
    finally:
        with _GUARD:
            held["depth"] = int(held["depth"]) - 1
            if int(held["depth"]) == 0:
                _HELD.pop(key, None)
                fd = int(held["fd"])
                try:
                    _unlock_file(fd)
                finally:
                    os.close(fd)


def run_lock_path(run_dir: Path) -> Path:
    return Path(run_dir) / ".run.lock"


__all__ = ["cross_process_lock", "run_lock_path"]

"""Atomic local records, including concurrent exporters on Windows."""

from __future__ import annotations

import os
import tempfile
import threading
import time
from pathlib import Path

_locks: dict[str, threading.RLock] = {}
_registry_lock = threading.Lock()


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    key = str(path.resolve())
    with _registry_lock:
        lock = _locks.setdefault(key, threading.RLock())
    with lock:
        # Baselines rarely change, while task snapshots are exported frequently.
        if path.is_file() and path.read_text(encoding="utf-8") == text:
            return
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
            ) as handle:
                temporary = Path(handle.name)
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            for attempt in range(5):
                try:
                    os.replace(temporary, path)
                    return
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(.02 * (2 ** attempt))
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

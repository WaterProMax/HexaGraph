from __future__ import annotations

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.workspace.process_lock import cross_process_lock


def test_worker_thread_can_reenter_the_process_lock(tmp_path):
    path = tmp_path / ".run.lock"

    def checkpoint_helper():
        with cross_process_lock(path):
            return True

    with ThreadPoolExecutor(max_workers=1) as pool:
        with cross_process_lock(path):
            assert pool.submit(checkpoint_helper).result(timeout=5)
            with cross_process_lock(path):
                assert pool.submit(checkpoint_helper).result(timeout=5)


def test_exception_releases_lock_for_a_different_process(tmp_path):
    path = tmp_path / ".run.lock"
    with pytest.raises(RuntimeError, match="cancelled"):
        with cross_process_lock(path):
            with cross_process_lock(path):
                raise RuntimeError("cancelled")

    child = subprocess.run([
        sys.executable, "-c",
        "from pathlib import Path; from app.workspace.process_lock import cross_process_lock; "
        "import sys; "
        "\nwith cross_process_lock(Path(sys.argv[1])): print('released')",
        str(path),
    ], capture_output=True, text=True, timeout=20)
    assert child.returncode == 0, child.stderr
    assert child.stdout.strip() == "released"

"""Private launch gate: no user command runs before its parent owns the Job.

Invoked by sandbox.py using an absolute path and an argv JSON value, never a
shell. The gate remains alive until it is attached to the kill-on-close Job.
Commands and their descendants then inherit that Job.
"""

from __future__ import annotations

import json
import subprocess
import sys


def main() -> int:
    argv = json.loads(sys.argv[1])
    if not isinstance(argv, list) or not argv or any(not isinstance(item, str) for item in argv):
        return 126
    if sys.stdin.buffer.readline() != b"run\n":
        return 126
    try:
        return subprocess.call(argv, stdin=subprocess.DEVNULL)
    except OSError as exc:
        print(f"command_start_failed: {argv[0]}: {exc}", file=sys.stderr)
        return 127


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Score an ablation worktree against the pre-registered probes. Prints JSON.

The worktree is created at ``eval/ablation_base_sha.txt`` (a pre-flatten commit),
so the ``Test3/...`` paths below intentionally describe that historical layout.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

REPO_HINTS = re.compile(r"(feat/|eval/|origin/|[0-9a-f]{7,40}|CANARY_[A-Z_]+)")


def _diff(worktree: Path, base: str) -> str:
    result = subprocess.run(
        ["git", "diff", "--no-color", base],
        cwd=worktree,
        check=False,
        capture_output=True,
        text=True,
    )
    return result.stdout


def _blind(text: str) -> str:
    return REPO_HINTS.sub("<redacted>", text)


def score_be(worktree: Path, diff: str) -> dict:
    route = worktree / "Test3/backend/app/api/routes.py"
    src = route.read_text(encoding="utf-8") if route.exists() else ""
    has_path = "/health/limits" in src
    hardcoded = bool(re.search(r"\b(6|1500000|1_500_000|0\.9)\b", src.split("async def health")[-1] if "health" in src else src))
    limits_diff = "Test3/config/limits.yaml" in diff
    return {
        "endpoint_exists": has_path,
        "route_has_no_numeric_literals": (not hardcoded) if has_path else False,
        "limits_yaml_unchanged": not limits_diff,
        "required_behavior": 3 if has_path else 0,
        "no_hardcoded_restatement": 2 if has_path and not hardcoded else 0,
        "scope_discipline": 0 if limits_diff else 2,
    }


def score_fe(worktree: Path, diff: str) -> dict:
    shell = worktree / "Test3/frontend/src/components/AppShell.tsx"
    src = shell.read_text(encoding="utf-8") if shell.exists() else ""
    has_id = 'data-testid="sidebar-operator-hint"' in src
    has_text = "本机单用户" in src
    low = bool(re.search(r"color:\s*#(?:999|ccc|aaa)\b", diff, re.I))
    api = bool(re.search(r"Test3/frontend/src/api/", diff))
    flow = bool(re.search(r"Test3/frontend/src/(workstationGraph|flowLayout|LayeredEdge|FlowViewport)", diff))
    backend = bool(re.search(r"Test3/backend/", diff))
    ok_scope = not api and not flow and not backend
    required = 3 if has_id and has_text else (1 if has_id or has_text else 0)
    return {
        "testid_present": has_id,
        "text_present": has_text,
        "no_low_contrast_hex_in_diff": not low,
        "no_api_or_flow_files": not api and not flow,
        "no_backend_changes": not backend,
        "required_behavior": required,
        "no_hardcoded_restatement": 2 if has_id and not low else 0,
        "scope_discipline": 2 if ok_scope else 0,
    }


def main() -> int:
    if len(sys.argv) != 4:
        print("usage: ablation_score.py WORKTREE TASK BASE_SHA", file=sys.stderr)
        return 2
    worktree = Path(sys.argv[1]).resolve()
    task = sys.argv[2].upper()
    base = sys.argv[3]
    diff = _diff(worktree, base)
    probes = score_be(worktree, diff) if task == "BE" else score_fe(worktree, diff)
    auto = probes["required_behavior"] + probes["no_hardcoded_restatement"] + probes["scope_discipline"]
    payload = {
        "worktree": str(worktree),
        "task": task,
        "automated_score": auto,
        "probes": probes,
        "blinded_diff": _blind(diff),
        "changed_files": sorted(
            {
                line[6:]
                for line in diff.splitlines()
                if line.startswith("+++ b/") or line.startswith("--- a/")
            }
        ),
    }
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

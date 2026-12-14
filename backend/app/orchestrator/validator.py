from __future__ import annotations

import re
from typing import Any


def judge_output(exit_code: int, output: str, patterns: dict[str, list[str]] | None = None) -> dict[str, Any]:
    defaults = {
        "empty": ["no tests ran", "collected 0 items", "no tests collected"],
        "skip": ["skipped", "Skip"],
    }
    if patterns is None:
        patterns = defaults
    else:
        patterns = {
            "empty": patterns["empty"] if "empty" in patterns else defaults["empty"],
            "skip": patterns["skip"] if "skip" in patterns else defaults["skip"],
        }
    low = output.lower()
    empty = any(p.lower() in low for p in patterns["empty"])
    skip_all = any(p.lower() in low for p in patterns["skip"]) and ("passed" not in low)
    # Node TAP uses "# tests 1"; the default spec reporter uses "ℹ tests 1".
    # Both always print "skipped 0", so the substring alone is not a skip.
    counts: dict[str, int] = {}
    for key, value in re.findall(
        r"^(?:#|ℹ)\s+(tests|pass|fail|skipped|todo)\s+(\d+)\s*$", low, re.MULTILINE
    ):
        counts[key] = counts.get(key, 0) + int(value)
    if "tests" in counts and "pass" in counts:
        empty = empty or counts["tests"] == 0
        skip_all = (
            counts["tests"] > 0 and counts["pass"] == 0 and counts.get("fail", 0) == 0
            and counts.get("skipped", 0) + counts.get("todo", 0) >= counts["tests"]
        )
    passed = exit_code == 0 and not empty and not skip_all
    return {
        "passed": passed,
        "zero_tests": empty,
        "all_skipped": skip_all and not empty,
        "exit_code": exit_code,
    }


def context_pack(task: dict[str, Any], interfaces: list[dict[str, Any]], deps: list[dict[str, Any]], *, limit: int = 8000) -> dict[str, Any]:
    packed = {"task_card": task, "interfaces": interfaces, "dependency_outputs": deps}
    # never include transcript
    text = str(packed)
    if len(text) > limit:
        packed["truncated"] = True
        packed["dependency_outputs"] = deps[:1]
    return packed

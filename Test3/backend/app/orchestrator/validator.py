from __future__ import annotations

import re
from typing import Any


def expects_no_grep_match(cmd: list[str], criteria: str) -> bool:
    return (
        len(cmd) == 4
        and cmd[:2] == ["grep", "-c"]
        and all(arg and not arg.startswith("-") for arg in cmd[2:])
        and bool(re.match(r"^\s*(?:命令)?退出码\s*(?:非\s*0|(?:为|等于|[=:：])\s*1)\s*[（(]\s*无匹配\s*[）)]", criteria))
    )


def acceptance_exit_code(result: dict[str, Any], *, expects_no_match: bool = False) -> int:
    """Return the check verdict code while leaving the process result intact."""
    code = result.get("exit_code")
    if result.get("timeout") or result.get("error_category") or result.get("denied"):
        return int(code or 1)
    if expects_no_match:
        no_match = code == 1 and not result.get("truncated") and str(result.get("output") or "").strip() == "0"
        return 0 if no_match else int(code or 1)
    return int(code if code is not None else 1)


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
    # Node's TAP summary always prints "skipped 0"; presence alone is not a skip.
    counts: dict[str, int] = {}
    for key, value in re.findall(r"^#\s+(tests|pass|fail|skipped|todo)\s+(\d+)\s*$", low, re.MULTILINE):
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

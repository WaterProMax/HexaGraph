from __future__ import annotations

import re
from typing import Any

from app.tools.sandbox import split_simple_command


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


def judge_command(argv: list[str], exit_code: int, output: str, patterns: dict | None = None) -> dict:
    argv = split_simple_command(argv)
    result = judge_output(exit_code, output, patterns)
    pytest = argv[:1] == ["pytest"] or argv[:3] in (["python", "-m", "pytest"], ["python3", "-m", "pytest"])
    node = argv[:2] == ["node", "--test"]
    if not pytest and not node:
        return result
    if pytest:
        last = output.strip().splitlines()[-1].strip("= ") if output.strip() else ""
        count = r"\d+ (?:subtests? )?(?:passed|failed|skipped|errors?|warnings?|deselected|xfailed|xpassed|rerun)"
        summary = re.fullmatch(rf"{count}(?:, {count})*(?: in [\d.]+s(?: \([\d:]+\))?)?", last)
        pairs = re.findall(r"(\d+) (\w+)", last) if summary else []
        passed = sum(int(n) for n, key in pairs if key == "passed")
        failed = any(int(n) for n, key in pairs if key in {"failed", "error", "errors"})
        reliable = bool(summary)
    else:
        rows = re.findall(r"^(?:#|ℹ)\s+(tests|pass|fail|cancelled)\s+(\d+)\s*$", output, re.M)
        counts = {k: int(v) for k, v in rows}
        passed = counts.get("pass", 0)
        failed = bool(counts.get("fail") or counts.get("cancelled"))
        reliable = (len(counts) == len(rows) and {"tests", "pass", "fail"} <= counts.keys()
                    and counts["tests"] >= passed)
    result.update(test_passes=passed, insufficient_evidence=not reliable,
                  passed=bool(result["passed"] and reliable and passed and not failed))
    return result


def context_pack(task: dict[str, Any], interfaces: list[dict[str, Any]], deps: list[dict[str, Any]], *, limit: int = 8000) -> dict[str, Any]:
    packed = {"task_card": task, "interfaces": interfaces, "dependency_outputs": deps}
    # never include transcript
    text = str(packed)
    if len(text) > limit:
        packed["truncated"] = True
        packed["dependency_outputs"] = deps[:1]
    return packed

"""Deterministic constraints for the explicit planning 2.1 protocol."""

import copy

from app.tools.sandbox import command_allowed

PYTEST = ("python", "-m", "pytest", "-q")
NODE_TEST = ("node", "--test")


def test_file_patterns(context: dict) -> list[str]:
    """Filename conventions only; the concrete path still needs authorization."""
    patterns = []
    for runner, names in ((PYTEST, ("test_*.py", "*_test.py")),
                          (NODE_TEST, ("*.test.js", "*.test.mjs", "*.test.cjs"))):
        if runner[0] in context.get("available_host_commands", []) and command_allowed(
            list(runner), context.get("allowed_command_prefixes", []), context.get("forbidden_command_prefixes")
        ):
            patterns.extend(names)
    return patterns


def canonical_file(path: str) -> bool:
    return (isinstance(path, str) and path == path.strip()
            and not any(c in path for c in "\\:\x00\r\n")
            and all(part not in ("", ".", "..") for part in path.split("/")))


def binding_context(package: str, artifacts: list[dict], baseline_files: set[str]) -> dict[str, list[str]]:
    return {
        "may_provide": sorted({row["artifact_id"] for row in artifacts if row["provider_package"] == package}),
        "may_consume": sorted({row["artifact_id"] for row in artifacts if package in row["consumer_packages"]}),
        "baseline_files": sorted(path for path in baseline_files if canonical_file(path)),
    }


def verification_context(
    package: str,
    assignments: list[dict],
    verification: list[dict],
    acceptance_index: list[dict],
) -> dict:
    """Separate own acceptance responsibility from explicit collaboration."""
    approved: list[str] = []
    for row in acceptance_index:
        index = row.get("index") if isinstance(row, dict) else None
        if isinstance(index, str) and index and index not in approved:
            approved.append(index)
    approved_set = set(approved)
    assignment = next(
        (row for row in assignments if isinstance(row, dict) and row.get("package_code") == package),
        {},
    )
    owned_set = {
        index
        for index in (assignment.get("acceptance_indexes") or [])
        if index in approved_set
    }
    own_collaborators = {
        value for value in (assignment.get("collaborators") or []) if isinstance(value, str)
    }
    related_packages = set()
    for other in assignments:
        if not isinstance(other, dict):
            continue
        other_code = other.get("package_code")
        if not isinstance(other_code, str) or not other_code or other_code == package:
            continue
        if other_code in own_collaborators:
            related_packages.add(other_code)
    supporting_set = set()
    for other in assignments:
        if not isinstance(other, dict) or other.get("package_code") not in related_packages:
            continue
        supporting_set.update(
            index
            for index in (other.get("acceptance_indexes") or [])
            if index in approved_set and index not in owned_set
        )
    owned_indexes = [index for index in approved if index in owned_set]
    supporting_indexes = [index for index in approved if index in supporting_set]
    related_indexes = [
        index for index in approved if index in owned_set or index in supporting_set
    ]
    verification_by_index: dict[str, list[dict]] = {index: [] for index in related_indexes}
    for row in verification:
        if not isinstance(row, dict):
            continue
        index = row.get("acceptance_index")
        if index in verification_by_index:
            verification_by_index[index].append(copy.deepcopy(row))
    return {
        "owned_indexes": owned_indexes,
        "supporting_indexes": supporting_indexes,
        "verification_by_index": verification_by_index,
    }


def task_verification_context(tasks: list[dict], context: dict) -> dict[str, dict]:
    """Show each task its package-level responsibility without guessing a final prover."""
    result: dict[str, dict] = {}
    for task in tasks:
        if not isinstance(task, dict):
            continue
        task_code = task.get("task_code")
        if not isinstance(task_code, str) or not task_code:
            continue
        associated = {index for index in (task.get("acceptance_indexes") or []) if isinstance(index, str)}
        result[task_code] = {
            "related_indexes": [
                index for index in (context.get("verification_by_index") or {}) if index in associated
            ],
            "owned_indexes": [
                index for index in (context.get("owned_indexes") or []) if index in associated
            ],
            "supporting_indexes": [
                index for index in (context.get("supporting_indexes") or []) if index in associated
            ],
        }
    return result


def command_candidates(files: list[str], context: dict) -> list[list[str]]:
    commands = []
    for path in sorted(set(files)):
        if not canonical_file(path) or path.startswith("-") or path in context.get("placeholder_files", []):
            continue
        name = path.rsplit("/", 1)[-1]
        if name.endswith("_test.py") or (name.startswith("test_") and name.endswith(".py")):
            cmd = [*PYTEST, path]
        elif name.endswith((".test.js", ".test.mjs", ".test.cjs")):
            cmd = [*NODE_TEST, path]
        else:
            continue
        if cmd[0] in context.get("available_host_commands", []) and command_allowed(
            cmd, context.get("allowed_command_prefixes", []), context.get("forbidden_command_prefixes")
        ) and not any(ch in path for ch in context.get("shell_metacharacters", [])):
            commands.append(cmd)
    return sorted(commands)


def unavailable_entries(files: set[str], context: dict) -> list[str]:
    """Report only forced, missing test operands. Open prefixes allow custom checks."""
    missing = []
    for prefix in context.get("allowed_command_prefixes", []):
        argv = prefix.split()
        if not argv or not command_allowed(argv, [prefix], context.get("forbidden_command_prefixes")):
            continue
        if argv[:3] == ["python", "-m", "pytest"]:
            args = argv[3:]
        elif argv[:1] == ["pytest"]:
            args = argv[1:]
        elif argv[:2] == ["node", "--test"]:
            args = argv[2:]
        else:
            return []
        if args[:1] == ["-q"]:
            args = args[1:]
        if not args or args[0].startswith("-"):
            return []
        path = args[0].split("::")[0]
        if not path.endswith((".py", ".js", ".mjs", ".cjs")) or path in files:
            return []
        missing.append(path)
    return missing

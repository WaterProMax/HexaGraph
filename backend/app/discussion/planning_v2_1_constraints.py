"""Deterministic constraints for the explicit planning 2.1 protocol."""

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

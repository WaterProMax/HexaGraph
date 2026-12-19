"""Deterministic constraints for the explicit planning 2.1 protocol."""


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

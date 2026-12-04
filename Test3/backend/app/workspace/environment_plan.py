"""Bounded source evidence for the model; executable commands are never model output."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import sys
import time
import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.execution.trace_log import redact_text
from app.workspace.local_run import CONFIG_FILE, LocalRunError, RunConfig, _project_env, _read_json, inside, validate_paths

ANALYSIS_FILE = "environment/analysis.json"
_SKIP = {
    ".git", ".venv", ".hexagraph", "node_modules", "runs", "secrets", "environment",
    "__pycache__", "dist", "build", "target", "bin", "obj", "vendor", ".next", "docs", "audit",
}
_EXTENSIONS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".html", ".css", ".json", ".toml", ".txt",
    ".go", ".rs", ".cs", ".csproj", ".xml", ".php", ".java", ".kt", ".vue", ".svelte",
    ".mod", ".sum", ".lock", ".gradle", ".rb", ".c", ".cpp", ".swift", ".dart",
}
_MANIFESTS = {
    "package.json", "pyproject.toml", "requirements.txt", "requirements-dev.txt",
    "go.mod", "Cargo.toml", "pom.xml", "composer.json", "Gemfile", "pubspec.yaml",
}
_SECRET_ASSIGNMENT = re.compile(
    r"""(?im)((?:["']?[\w-]*(?:secret|password|token|api[_-]?key|credential)[\w-]*["']?)\s*[:=]\s*)(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;}\r\n]+)"""
)


class AnalysisRecord(BaseModel):
    source: Literal["model", "manual"]
    languages: list[str] = Field(max_length=12)
    summary: str = Field(max_length=1200)
    blockers: list[str] = Field(max_length=20)
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    config_digest: str | None = None
    analyzed_at: str | None = None
    model_slot: str | None = None


def safe_text(value: str, secrets: set[str]) -> str:
    for secret in sorted(secrets, key=len, reverse=True):
        if secret:
            value = value.replace(secret, "[REDACTED]")
    value = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*", "Bearer [REDACTED]", value)
    return redact_text(_SECRET_ASSIGNMENT.sub(r'\1"[REDACTED]"', value))


def project_secrets(root: Path) -> set[str]:
    secrets: set[str] = set()
    for folder, directories, _ in os.walk(root, followlinks=False):
        directories[:] = [
            name for name in directories
            if name not in _SKIP and not name.startswith(".") and not (Path(folder) / name).is_symlink()
        ]
        for value in _project_env(root, Path(folder)).values():
            secrets.update(part for part in [value, *value.splitlines()] if part)
    return secrets


_EVIDENCE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


_PKG_SPLIT = re.compile(r"[<>=!~;\[]")


def _norm_pkg(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _requirement_name(line: str) -> str:
    text = line.split("#", 1)[0].strip()
    if not text or text.startswith("-"):
        return ""
    return _norm_pkg(_PKG_SPLIT.split(text, maxsplit=1)[0].strip())


def declared_python_packages(root: Path, config: RunConfig) -> set[str]:
    names: set[str] = set()
    for service in config.services:
        cwd = inside(root, service.cwd, directory=True)
        for path in sorted(cwd.glob("requirements*.txt")):
            for line in path.read_text(encoding="utf-8").splitlines():
                name = _requirement_name(line)
                if name:
                    names.add(name)
        pyproject = cwd / "pyproject.toml"
        if not pyproject.is_file():
            continue
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            continue
        project = data.get("project") if isinstance(data, dict) else None
        dependencies = project.get("dependencies") if isinstance(project, dict) else None
        if not isinstance(dependencies, list):
            continue
        for item in dependencies:
            if isinstance(item, str):
                name = _requirement_name(item)
                if name:
                    names.add(name)
    return names


def invalidate_evidence(root: Path) -> None:
    _EVIDENCE_CACHE.pop(str(Path(root).resolve()), None)


def source_evidence(root: Path, *, use_cache: bool = False) -> dict[str, Any]:
    key = str(Path(root).resolve())
    if use_cache:
        cached = _EVIDENCE_CACHE.get(key)
        if cached is not None and time.monotonic() - cached[0] < 3:
            return cached[1]
    result = _collect_source_evidence(root)
    if use_cache:
        _EVIDENCE_CACHE[key] = (time.monotonic(), result)
    return result


def _collect_source_evidence(root: Path) -> dict[str, Any]:
    """Hash all eligible source, but send at most 60K redacted characters to the model."""
    root = root.resolve()
    files: list[tuple[str, bytes]] = []
    total = 0
    secrets = project_secrets(root)
    for folder, directories, filenames in os.walk(root, followlinks=False):
        directories[:] = sorted(
            name for name in directories
            if name not in _SKIP and not name.startswith(".") and not (Path(folder) / name).is_symlink()
        )
        for name in sorted(filenames):
            path = Path(folder) / name
            relative = path.relative_to(root).as_posix()
            if path.is_symlink() or name.startswith(".") or path.suffix.lower() not in _EXTENSIONS and name not in _MANIFESTS:
                continue
            if re.search(r"(?i)(secret|credential|private|token|password|api[-_]?key)", name):
                continue
            if path.stat().st_size > 2 * 1024 * 1024:
                raise LocalRunError(f"源码文件过大，不能自动分析：{relative}")
            data = path.read_bytes()
            total += len(data)
            if len(files) >= 800 or total > 12 * 1024 * 1024:
                raise LocalRunError("项目源码超过自动分析上限，请精简构建产物或手动配置运行方案")
            files.append((relative, data))
    digest = hashlib.sha256()
    for relative, data in sorted(files):
        digest.update(relative.encode() + b"\0" + data + b"\0")
    evidence: list[dict[str, str]] = []
    remaining = 60000
    for relative, data in sorted(files, key=lambda item: (Path(item[0]).name not in _MANIFESTS, item[0])):
        if remaining <= 0:
            break
        text = safe_text(data.decode("utf-8", errors="replace"), secrets)
        limit = min(remaining, 12000 if Path(relative).name in _MANIFESTS else 4000)
        evidence.append({"path": relative, "content": text[:limit], "truncated": len(text) > limit})
        remaining -= min(len(text), limit)
    return {
        "fingerprint": digest.hexdigest(),
        "toolchains": {name: bool(shutil.which(executable)) for name, executable in {
            "node": "node", "npm": "npm", "go": "go", "rust": "cargo",
            "dotnet": "dotnet", "maven": "mvn", "java": "java", "php": "php", "composer": "composer",
        }.items()},
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}",
        "files": [relative for relative, _ in files],
        "evidence": evidence,
        "context_truncated": len(evidence) < len(files) or any(item["truncated"] for item in evidence),
    }


def config_digest(config: RunConfig) -> str:
    return hashlib.sha256(config.model_dump_json().encode()).hexdigest()


def read_analysis(root: Path) -> dict[str, Any]:
    path = inside(root, ANALYSIS_FILE)
    try:
        if not path.is_file():
            return {}
        record = AnalysisRecord.model_validate(_read_json(path)).model_dump(exclude_none=True)
        secrets = project_secrets(root)
        record["summary"] = safe_text(record["summary"], secrets)
        for key in ("languages", "blockers"):
            record[key] = [safe_text(str(item)[:400], secrets) for item in record[key]]
        return record
    except (ValueError, OSError):
        return {}


def cached_config(root: Path, evidence: dict[str, Any], *, reanalyze: bool = False):
    if reanalyze:
        return None
    record = read_analysis(root)
    if record.get("blockers") and record.get("fingerprint") == evidence["fingerprint"]:
        raise LocalRunError("；".join(record["blockers"]))
    path = inside(root, CONFIG_FILE)
    if not path.is_file():
        return None
    config = RunConfig.model_validate(_read_json(path))
    validate_paths(root, config)
    if record.get("source") == "manual":
        return config, {**record, "fingerprint": evidence["fingerprint"]}
    if record.get("config_digest") == config_digest(config):
        if record.get("blockers") and record.get("fingerprint") == evidence["fingerprint"]:
            raise LocalRunError("；".join(record["blockers"]))
        return (config, record) if record.get("fingerprint") == evidence["fingerprint"] else None
    # An explicit, validated user configuration is an override, not an AI result.
    return config, {
        "source": "manual", "languages": sorted({s.runtime for s in config.services}),
        "summary": "使用手动运行配置", "blockers": [], "fingerprint": evidence["fingerprint"],
    }


def public_plan(root: Path) -> dict[str, Any]:
    from app.workspace.local_run import plan

    current = plan(root)
    try:
        evidence = source_evidence(root, use_cache=True)
        record = read_analysis(root)
        current.update(source_hash=evidence["fingerprint"], analysis=record or None)
        current["analysis_stale"] = bool(record.get("source") == "model" and record.get("fingerprint") != evidence["fingerprint"])
        if record.get("blockers") and record.get("fingerprint") == evidence["fingerprint"]:
            current["available"] = False
            current["reason"] = "；".join(str(value) for value in record["blockers"][:20])
        return current
    except (ValueError, OSError):
        return {**current, "source_hash": "", "analysis": None, "analysis_stale": True, "reason": "无法安全读取项目源码，请检查路径或源码大小"}

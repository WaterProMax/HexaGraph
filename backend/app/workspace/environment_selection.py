"""Evidence and validation for the environment planner's development decisions."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

from app.schemas.project_run import DevelopmentEnvironmentPlan
from app.workspace.local_run import LocalRunError, inside

MANIFEST_NAMES = {
    "package.json", "package-lock.json", "requirements.txt", "requirements-dev.txt", "pyproject.toml",
    "go.mod", "go.sum", "Cargo.toml", "Cargo.lock", "pom.xml", "composer.json", "composer.lock",
}
SCAFFOLD_FILES = {"src/__init__.py", "tests/__init__.py", "tests/test_smoke.py"}
RUNTIME_LANGUAGES = {
    "python": "Python", "node": "JavaScript/TypeScript", "go": "Go", "rust": "Rust",
    "dotnet": "C#", "maven": "Java/Kotlin", "php": "PHP", "static": "HTML/CSS",
}
COMMAND_RUNTIMES = {
    "python": "python", "python3": "python", "pytest": "python", "ruff": "python",
    "node": "node", "npm": "node", "npx": "node", "go": "go", "cargo": "rust",
    "dotnet": "dotnet", "mvn": "maven", "php": "php", "composer": "php",
}
MANIFEST_RUNTIMES = {
    "package.json": "node", "go.mod": "go", "Cargo.toml": "rust", "pom.xml": "maven",
    "composer.json": "php", "requirements.txt": "python", "requirements-dev.txt": "python",
}
SOURCE_RUNTIMES = {
    ".py": "python", ".js": "node", ".jsx": "node", ".ts": "node", ".tsx": "node",
    ".vue": "node", ".svelte": "node", ".go": "go", ".rs": "rust",
    ".cs": "dotnet", ".java": "maven", ".kt": "maven", ".php": "php",
}


def _verification(path: Path):
    return (
        "tests" in path.parts or "test" in path.parts or ".test." in path.name
        or path.name.startswith("test_") or path.name == "requirements-dev.txt"
    )


def target_evidence(root: Path, manifests: list[Path], files: list[str], planned_files: list[str], commands):
    """Hints are evidence, not an executable plan; the agent must select targets."""
    candidates: dict[tuple[str, str], dict] = {}

    def add(runtime, cwd=".", purpose="application", *, evidence):
        key = runtime, cwd
        previous = candidates.get(key)
        if previous is None:
            candidates[key] = {"runtime": runtime, "cwd": cwd, "purpose": purpose, "evidence": [evidence]}
        else:
            previous["evidence"].append(evidence)
            if purpose == "application":
                previous["purpose"] = purpose

    for path in manifests:
        relative = path.relative_to(root).as_posix()
        if relative.startswith("environment/"):
            continue
        runtime = MANIFEST_RUNTIMES.get(path.name)
        if path.name == "pyproject.toml":
            data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
            # A lint-only pyproject is tooling, not an application language declaration.
            if "project" in data or "poetry" in (data.get("tool") or {}):
                runtime = "python"
        elif path.suffix == ".csproj":
            runtime = "dotnet"
        if runtime:
            add(runtime, path.parent.relative_to(root).as_posix(),
                "verification" if _verification(Path(relative)) else "application", evidence=relative)

    all_files = set(files) | set(planned_files)
    for relative in sorted(all_files - SCAFFOLD_FILES):
        path = Path(relative)
        runtime = SOURCE_RUNTIMES.get(path.suffix.lower())
        if path.name == "index.html":
            runtime = "static"
        elif path.name in MANIFEST_RUNTIMES and relative in planned_files:
            runtime = MANIFEST_RUNTIMES[path.name]
        elif path.name == "pyproject.toml" and relative in planned_files:
            if not (root / relative).is_file():
                runtime = "python"
        elif path.suffix == ".csproj":
            runtime = "dotnet"
        if not runtime:
            continue
        is_test = _verification(path)
        owners = [
            cwd for candidate_runtime, cwd in candidates if candidate_runtime == runtime
            and path.is_relative_to(Path(cwd))
        ]
        cwd = max(owners, key=len) if owners else (
            path.parent.as_posix() if runtime == "static" or path.name in MANIFEST_RUNTIMES or path.suffix == ".csproj" else
            path.parts[0] if path.parts[0] in {"backend", "frontend", "web", "api"} and len(path.parts) > 1 else "."
        )
        if runtime == "static" and any(
            candidate_runtime == "node" and path.is_relative_to(Path(candidate_cwd))
            for candidate_runtime, candidate_cwd in candidates
        ):
            continue
        add(runtime, cwd, "verification" if is_test else "application", evidence=relative)
    for cmd in commands:
        runtime = COMMAND_RUNTIMES.get(cmd[0]) if cmd else None
        if runtime:
            add(runtime, purpose="verification", evidence="acceptance:" + " ".join(cmd))
    return [
        hint for (runtime, cwd), hint in candidates.items()
        if runtime != "static" or not any(
            candidate_runtime == "node" and Path(cwd).is_relative_to(Path(candidate_cwd))
            for candidate_runtime, candidate_cwd in candidates
        )
    ]


def validate_selection(environment, payload) -> DevelopmentEnvironmentPlan:
    selection = DevelopmentEnvironmentPlan.model_validate(payload)
    if selection.blockers:
        raise LocalRunError("；".join(selection.blockers))
    hints = environment.target_evidence()
    allowed = {(hint["runtime"], hint["cwd"]): hint for hint in hints}
    selected = {}
    for target in selection.targets:
        path = inside(environment.root, target.cwd)
        target.cwd = path.relative_to(environment.root).as_posix()
        key = target.runtime, target.cwd
        if key not in allowed:
            raise LocalRunError(f"环境方案缺少源码、依赖声明或批准任务的依据：{target.runtime}/{target.cwd}")
        if target.purpose != allowed[key]["purpose"]:
            raise LocalRunError("应用环境与验收工具的用途必须与源码和任务依据一致")
        if key in selected:
            raise LocalRunError("环境方案包含重复的规范化工作目录")
        selected[key] = target
    if set(allowed) - set(selected):
        raise LocalRunError("环境方案遗漏了源码、依赖清单或批准任务所需的环境")
    evidence = environment.evidence()
    meaningful = (set(evidence["files"]) | set(environment.planned_files())) - SCAFFOLD_FILES
    if any(
        Path(path).suffix.lower() in {".cpp", ".c", ".rb", ".swift", ".dart"} or
        Path(path).name in {"Gemfile", "pubspec.yaml", "build.gradle", "CMakeLists.txt"}
        for path in meaningful
    ):
        raise LocalRunError("检测到尚无受支持适配器的应用语言，不能默认配置为 Python")
    unsupported = {target.runtime for target in selection.targets} - {"python", "node", "static"}
    if unsupported:
        raise LocalRunError(f"已识别技术栈 {', '.join(sorted(unsupported))}，但开发环境安装器暂不支持；不能默认使用 Python")
    for path in environment.manifests():
        if path.name == "pyproject.toml":
            data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
            if "poetry" in (data.get("tool") or {}):
                raise LocalRunError("已识别 Poetry 项目，开发安装器暂只支持 requirements 或标准 project.dependencies，不能忽略依赖")
        if path.name == "package.json":
            manager = json.loads(path.read_text(encoding="utf-8-sig")).get("packageManager", "npm")
            if not isinstance(manager, str) or manager.split("@", 1)[0] != "npm":
                raise LocalRunError("开发安装器暂只支持 npm，不能忽略项目指定的包管理器")
    # Published language labels come from evidence-backed application targets, not test scaffolding.
    selection.languages = sorted({RUNTIME_LANGUAGES[target.runtime] for target in selection.targets if target.purpose == "application"})
    return selection

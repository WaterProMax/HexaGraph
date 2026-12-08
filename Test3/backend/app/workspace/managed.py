from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import tomllib
import venv
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any
from urllib.parse import quote

from pypinyin import Style, lazy_pinyin

from app.workspace.projects import checked_git, ensure_project_repository

PROJECT_REMOTE = "https://github.com/WaterProMax/HexaGraph.git"
PROJECT_WEB = "https://github.com/WaterProMax/HexaGraph"
_PUBLISH_LOCK = threading.Lock()
_IGNORES = (
    "/runs/", "/.venv/", "/node_modules/", "/.env", "/.env.*", "!/.env.example",
    "/secrets/", "/.hexagraph/sync.json", "/.hexagraph/environment-local.json",
    "/.hexagraph/local-runtime.json",
    "**/.hexagraph/go/", "**/.hexagraph/go-cache/", "**/.hexagraph/cargo/",
    "**/.hexagraph/dotnet/", "**/.hexagraph/nuget/", "**/.hexagraph/m2/",
    "**/.hexagraph/npm-cache/", "**/.hexagraph/pip-cache/", "**/.hexagraph/uv-cache/",
    "**/node_modules/", "**/.env", "**/.env.*", "!**/.env.example",
    "**/__pycache__/", "**/.pytest_cache/", "*.pem", "*.key",
)


def abbreviation_for(name: str, explicit: str = "") -> str:
    if explicit:
        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9]{1,15}", explicit):
            raise ValueError("abbreviation must be 2-16 ASCII letters or digits, starting with a letter")
        return explicit.lower()
    parts = [
        token if token.isascii() else "".join(lazy_pinyin(token, style=Style.FIRST_LETTER, errors="ignore"))
        for token in re.findall(r"[A-Za-z0-9]+|[\u3400-\u9fff]", name)
    ]
    initials = "".join(part[0] for part in parts if part and part[0].isascii() and part[0].isalnum()).lower()
    if not initials or not initials[0].isalpha():
        return "prj"
    if len(initials) == 1:
        words = re.findall(r"[A-Za-z][A-Za-z0-9]+", name)
        initials = words[0][:3].lower() if words else initials + "p"
    return initials[:16]


def python_in(environment: Path) -> Path:
    return environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _development_dependency(name: str, minimum: str) -> str:
    try:
        return f"{name}=={version(name)}"
    except PackageNotFoundError:
        return f"{name}>={minimum}"


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def copy_repository(source: Path, destination: Path) -> None:
    """Copy tracked and dirty files without retaining another repo's worktree links."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".migrate-", dir=destination.parent) as temp:
        staging = Path(temp) / "repo"
        shutil.copytree(source, staging, ignore=shutil.ignore_patterns(".git", ".venv", "node_modules", "__pycache__", ".pytest_cache"))
        code = subprocess.run(
            ["git", "-c", "core.longpaths=true", "clone", "--mirror", "--no-hardlinks", str(source), str(staging / ".git")],
            capture_output=True, timeout=120,
        ).returncode
        if code:
            raise RuntimeError("could not copy the existing project repository; original files were preserved")
        checked_git(staging, "config", "core.bare", "false")
        checked_git(staging, "config", "core.longpaths", "true")
        checked_git(staging, "config", "user.email", "test3@local")
        checked_git(staging, "config", "user.name", "Test3")
        checked_git(staging, "config", "--remove-section", "remote.origin")
        checked_git(staging, "read-tree", "HEAD")
        os.replace(staging, destination)


def ensure_managed_project(
    data_dir: Path, root: Path, project: dict[str, Any], files: dict[str, str],
) -> Path:
    # Existing managed projects keep their registered location across default changes.
    # Moving live Git worktrees requires a separate, explicitly confirmed operation.
    registered = project.get("repo_path") if project.get("slug") else None
    root = Path(project.get("storage_parent") or (Path(registered).parent if registered else root))
    root = root.resolve()
    abbr = abbreviation_for(project["name"], project.get("abbreviation") or "")
    slug = project.get("slug") or f"{abbr}-{project['id'].replace('-', '')[:8]}"
    if not re.fullmatch(r"[a-z][a-z0-9]{0,15}-[a-z0-9]{8}", slug):
        raise ValueError("invalid project folder name")
    path = (root / slug).resolve()
    if path.parent != root:
        raise ValueError("project directory must stay inside the projects root")
    branch = f"project/{slug}"
    legacy = Path(project.get("repo_path") or data_dir / "projects" / project["id"])
    if not path.exists() and (legacy / ".git").is_dir():
        copy_repository(legacy, path)
    if path.exists():
        marker = path / ".hexagraph/project.json"
        if not marker.is_file() or json.loads(marker.read_text(encoding="utf-8")).get("id") != project["id"]:
            raise ValueError("project folder is already owned by another project")
    initial = dict(files)
    initial[".gitignore"] = initial.get(".gitignore", "") + "\n" + "\n".join(_IGNORES) + "\n"
    initial["environment/requirements-dev.txt"] = "\n".join((
        _development_dependency("pytest", "8.3"), _development_dependency("ruff", "0.8"), "",
    ))
    initial["environment/environment.json"] = json.dumps({
        "language": "unresolved", "strategy": "model-planned", "python_tools_only": True,
        "venv": ".venv", "dependencies": "environment/requirements-dev.txt",
        "node_dependencies": "node_modules",
    }, indent=2) + "\n"
    initial["environment/setup.py"] = (
        "import pathlib, subprocess, sys, venv\n"
        "root = pathlib.Path(__file__).resolve().parents[1]\n"
        "venv.EnvBuilder(with_pip=True).create(root / '.venv')\n"
        "python = root / '.venv' / ('Scripts/python.exe' if sys.platform == 'win32' else 'bin/python')\n"
        "subprocess.run([str(python), '-m', 'pip', 'install', '-r', str(root / 'environment/requirements-dev.txt')], check=True)\n"
    )
    initial[".env.example"] = "# Project-local environment variables. Never commit real secrets.\n"
    ensure_project_repository(data_dir, project, initial, destination=path, branch=branch)
    refs = checked_git(path, "for-each-ref", "--format=%(refname:short)", "refs/heads/").splitlines()
    if branch not in refs:
        checked_git(path, "branch", branch, "HEAD")
    current = checked_git(path, "branch", "--show-current")
    if current != branch:
        checked_git(path, "checkout", branch)
    checked_git(path, "config", "user.email", "test3@local")
    checked_git(path, "config", "user.name", "Test3")
    # Git's local excludes cannot be removed by a generated .gitignore edit.
    excludes = path / ".git/info/exclude"
    existing = excludes.read_text(encoding="utf-8") if excludes.exists() else ""
    excludes.parent.mkdir(parents=True, exist_ok=True)
    missing = [rule for rule in _IGNORES if rule not in existing.splitlines()]
    if missing:
        excludes.write_text(existing + "\n" + "\n".join(missing) + "\n", encoding="utf-8")
    created: list[str] = []
    for relative, content in initial.items():
        if relative.startswith("environment/") or relative == ".env.example":
            target = path / relative
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
                created.append(relative)
    for folder in ("runs", "docs", "audit"):
        (path / folder).mkdir(exist_ok=True)
    environment = path / ".venv"
    metadata = {key: project[key] for key in ("id", "name", "profile")}
    metadata.update(abbreviation=abbr, slug=slug, git_branch=branch)
    metadata_file = path / ".hexagraph/project.json"
    previous = json.loads(metadata_file.read_text(encoding="utf-8")) if metadata_file.exists() else {}
    if previous != metadata:
        _write_json(metadata_file, metadata)
        created.append(".hexagraph/project.json")
    if created:
        checked_git(path, "add", "--", *created)
        checked_git(path, "commit", "--only", "-m", "chore: configure project workspace and environment", "--", *created)
    sync_path = path / ".hexagraph/sync.json"
    sync = json.loads(sync_path.read_text(encoding="utf-8")) if sync_path.exists() else {"status": "pending"}
    project.update(
        abbreviation=abbr, slug=slug, git_branch=branch, directory=str(path), repo_path=str(path),
        storage_parent=str(root),
        remote_url=PROJECT_REMOTE, branch_url=f"{PROJECT_WEB}/tree/{quote(branch, safe='/')}",
        environment_path=str(environment), sync=sync,
    )
    return path


def migrate_run(source: Path, destination: Path) -> None:
    if destination.exists() or not source.is_dir():
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".run-", dir=destination.parent) as temp:
        staging = Path(temp) / "run"
        shutil.copytree(source, staging, ignore=shutil.ignore_patterns(".git", ".venv", "node_modules", "__pycache__"))
        for marker in source.rglob(".git"):
            relative = marker.parent.relative_to(source)
            target = staging / relative
            # Only replace the temporary copy. Source evidence and dirty files remain intact.
            if not target.resolve().is_relative_to(staging.resolve()):
                raise ValueError("invalid legacy workspace")
            shutil.rmtree(target)
            copy_repository(marker.parent, target)
        os.replace(staging, destination)


def environment_dependencies(project: dict[str, Any], dependency_root: Path | None = None) -> tuple[Path, list[Path], list[str], str]:
    root = Path(project["directory"])
    source = (dependency_root or root).resolve()
    if not source.is_relative_to(root.resolve()):
        raise ValueError("dependency source must stay inside the project")
    requirements = [root / "environment/requirements-dev.txt"]
    requirements.extend(path for path in (source / "requirements.txt", source / "requirements-dev.txt") if path.is_file())
    dependencies: list[str] = []
    manifest = source / "pyproject.toml"
    if manifest.is_file():
        if not manifest.resolve().is_relative_to(root.resolve()):
            raise ValueError("dependency manifest escapes the project")
        metadata = tomllib.loads(manifest.read_text(encoding="utf-8"))
        declared = (metadata.get("project") or {}).get("dependencies") or []
        if not isinstance(declared, list) or any(
            not isinstance(item, str) or not item or item.startswith("-") or "\n" in item or "\r" in item
            for item in declared
        ):
            raise ValueError("invalid project dependency declarations")
        dependencies = declared
    digest = hashlib.sha256()
    for path in requirements:
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("dependency manifest escapes the project")
        digest.update(path.read_bytes())
    digest.update(json.dumps(dependencies, sort_keys=True).encode())
    fingerprint = digest.hexdigest()
    return source, requirements, dependencies, fingerprint


def prepare_environment(project: dict[str, Any], dependency_root: Path | None = None) -> dict[str, Any]:
    root = Path(project["directory"])
    source, requirements, dependencies, fingerprint = environment_dependencies(project, dependency_root)
    python = python_in(root / ".venv")
    if not python.is_file():
        venv.EnvBuilder(with_pip=False).create(root / ".venv")
    state_path = root / ".hexagraph/environment-local.json"
    previous = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    result = subprocess.run(
        [str(python), "-c", "import pytest, ruff"],
        capture_output=True, timeout=20,
    )
    if result.returncode or previous.get("dependency_hash") != fingerprint:
        installer = shutil.which("uv")
        argv = (
            [installer, "pip", "install", "--python", str(python)]
            if installer else [str(python), "-m", "pip", "install"]
        )
        for path in requirements:
            argv.extend(["-r", str(path)])
        argv.extend(dependencies)
        if not installer:
            subprocess.run([str(python), "-m", "ensurepip"], check=True, capture_output=True, timeout=120)
        result = subprocess.run(argv, capture_output=True, timeout=180)
        if result.returncode:
            raise RuntimeError("project dependency installation failed; check the package index and retry")
    record = {
        "status": "ready", "python": str(python), "prepared_at": datetime.now(timezone.utc).isoformat(),
        "dependency_hash": fingerprint, "dependency_source": str(source),
    }
    _write_json(state_path, record)
    return record


def export_run_records(root: Path, run: Any) -> None:
    documents = root / "docs" / "runs" / run.id
    for key in ("idea_card", "proposal", "spec", "design", "plan", "acceptance"):
        if key in run.artifacts:
            _write_json(documents / f"{key.upper()}.json", run.artifacts[key])
    # Raw prompts, model output and environment secrets stay in ignored runs/.
    _write_json(root / "audit" / f"{run.id}.json", {
        "run_id": run.id, "project_id": run.project_id, "status": run.status,
        "stage": run.engine.current,
        "tasks": [
            {"code": code, "state": task.get("state"), "revision": task.get("revision")}
            for code, task in run.tasks.items()
        ],
    })


_TRANSIENT_GIT_NETWORK = (
    "ssl_error_syscall",
    "ssl_connect",
    "unable to access",
    "connection reset",
    "connection timed out",
    "timed out",
    "could not resolve host",
    "early eof",
    "http/2 stream",
    "gnutls_handshake",
)


def _transient_git_network(stderr: str) -> bool:
    text = stderr.lower()
    return any(token in text for token in _TRANSIENT_GIT_NETWORK)


def _network_git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    last_error = ""
    for attempt in range(2):
        try:
            completed = subprocess.run(
                ["git", *args], cwd=repo, env=env, capture_output=True, timeout=60, encoding="utf-8", errors="replace",
            )
        except subprocess.TimeoutExpired:
            last_error = "timed out"
            if attempt == 0:
                time.sleep(1.5)
                continue
            break
        if completed.returncode == 0:
            return completed.stdout.strip()
        last_error = completed.stderr or ""
        # Git/credential helper output can contain credentials. Never expose it.
        if attempt == 1 or not _transient_git_network(last_error):
            break
        time.sleep(1.5)
    raise RuntimeError("GitHub synchronization failed: check authentication, network, or branch conflicts")


def record_project_progress(project: dict[str, Any], integrations: list[tuple[Path, str]] | None = None) -> str:
    repo = Path(project["directory"])
    branch = project["git_branch"]
    if not re.fullmatch(r"project/[a-z][a-z0-9]{0,15}-[a-z0-9]{8}", branch):
        raise ValueError("refusing to push a non-project branch")
    with _PUBLISH_LOCK:
        if checked_git(repo, "branch", "--show-current") != branch:
            raise RuntimeError("project root is not on its own branch")
        changed = checked_git(repo, "diff", "--name-only").splitlines()
        if any(not name.startswith(("docs/runs/", "audit/")) for name in changed) or checked_git(repo, "diff", "--cached", "--name-only"):
            raise RuntimeError("project root has uncommitted changes; preserve or commit them before syncing")
        files: list[str] = []
        for folder in (repo / "docs/runs", repo / "audit"):
            files.extend(str(path.relative_to(repo)) for path in folder.rglob("*.json") if path.is_file())
        if files:
            checked_git(repo, "add", "--", *files)
            if checked_git(repo, "diff", "--cached", "--name-only"):
                checked_git(repo, "commit", "-m", "docs: record project progress")
        for source, sha in integrations or []:
            if not re.fullmatch(r"[a-f0-9]{40,64}", sha):
                raise ValueError("invalid accepted commit")
            checked_git(repo, "fetch", "--no-tags", str(source), f"{sha}:refs/heads/published/{source.parent.name}/{sha}")
            try:
                checked_git(repo, "merge", "--no-ff", "-m", f"chore: integrate run {source.parent.name}", sha)
            except RuntimeError as exc:
                subprocess.run(["git", "merge", "--abort"], cwd=repo, capture_output=True)
                raise RuntimeError("project integration has conflicts; local history was preserved") from exc
        return checked_git(repo, "rev-parse", branch)


def publish_project(
    project: dict[str, Any], *, remote: str = PROJECT_REMOTE, run_repo: Path | None = None,
    integrations: list[tuple[Path, str]] | None = None,
) -> dict[str, Any]:
    repo = Path(project["directory"])
    sources = list(integrations or [])
    if run_repo and (run_repo / ".git").exists():
        sources.append((run_repo, checked_git(run_repo, "rev-parse", "HEAD")))
    local_sha = record_project_progress(project, sources)
    # Inspect the entire reachable history, not just HEAD, before publishing.
    for line in checked_git(repo, "rev-list", "--objects", local_sha).splitlines():
        _, _, name = line.partition(" ")
        parts = name.lower().split("/")
        leaf = parts[-1]
        if (
            any(part in {".venv", "node_modules", "secrets"} for part in parts) or parts[0] == "runs"
            or any(part == ".hexagraph" and index + 1 < len(parts) and parts[index + 1] in {
                "local-runtime.json", "environment-local.json", "go", "go-cache", "cargo", "dotnet", "nuget", "m2",
                "npm-cache", "pip-cache", "uv-cache",
            } for index, part in enumerate(parts))
            or leaf in {"master.key", "bot_keys.json"} or leaf.endswith((".pem", ".key"))
            or (leaf.startswith(".env") and leaf not in {".env.example", ".env.sample"})
        ):
            raise RuntimeError("publication blocked: private environment or runtime files exist in Git history")
    code = subprocess.run(["git", "remote", "get-url", "origin"], cwd=repo, capture_output=True, text=True)
    if code.returncode:
        checked_git(repo, "remote", "add", "origin", remote)
    elif code.stdout.strip() != remote:
        raise RuntimeError("project remote does not match the authorized repository")
    ref = f"refs/heads/{project['git_branch']}"
    # Push a pinned commit, so local integration can continue during network I/O.
    _network_git(repo, "push", "--porcelain", "origin", f"{local_sha}:{ref}")
    remote_tip = _network_git(repo, "ls-remote", "--heads", "origin", ref).split()
    if not remote_tip or remote_tip[0] != local_sha:
        raise RuntimeError("remote commit verification failed")
    record = {"status": "synced", "sha": local_sha, "verified_at": datetime.now(timezone.utc).isoformat()}
    _write_json(repo / ".hexagraph/sync.json", record)
    return record

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from app.workspace.gitops import _git_sync


def checked_git(repo: Path, *args: str) -> str:
    code, output = _git_sync(repo, *args)
    if code:
        raise RuntimeError(f"git {args[0]} failed: {output.strip()}")
    return output.strip()


def project_directory(data_dir: Path, project_id: str) -> Path:
    root = (data_dir / "projects").resolve()
    path = (root / project_id).resolve()
    if path.parent != root:
        raise ValueError("invalid project directory")
    return path


def ensure_project_repository(
    data_dir: Path, project: dict[str, Any], files: dict[str, str] | None = None,
    *, destination: Path | None = None, branch: str = "main",
) -> Path:
    path = destination or project_directory(data_dir, project["id"])
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        # Publish only a fully initialized repository, never a partial project.
        with tempfile.TemporaryDirectory(prefix=".init-", dir=path.parent) as temporary:
            staging = Path(temporary) / "repo"
            staging.mkdir()
            checked_git(staging, "init", f"--initial-branch={branch}")
            checked_git(staging, "config", "user.email", "test3@local")
            checked_git(staging, "config", "user.name", "Test3")
            checked_git(staging, "config", "core.longpaths", "true")
            for relative, content in (files or {"README.md": "workspace\n"}).items():
                target = (staging / relative).resolve()
                if not target.is_relative_to(staging.resolve()) or target == staging.resolve() / ".git" or staging.resolve() / ".git" in target.parents:
                    raise ValueError("invalid initial project file")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
            metadata = staging / ".hexagraph" / "project.json"
            metadata.parent.mkdir(parents=True, exist_ok=True)
            metadata.write_text(
                json.dumps({key: project[key] for key in ("id", "name", "profile")}, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            checked_git(staging, "add", "-A")
            checked_git(staging, "commit", "-m", "chore: initialize project")
            os.replace(staging, path)
    if not (path / ".git").is_dir():
        raise RuntimeError(f"project repository is missing: {path}")
    checked_git(path, "rev-parse", "--verify", "HEAD")
    project.update(directory=str(path), repo_path=str(path), git_branch=branch)
    return path


def create_run_worktree(repo: Path, destination: Path, run_id: str, start_point: str = "main") -> None:
    destination = destination.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    branch = f"run/{run_id}/main"
    # Unlike task repair, creating a run must never reset an existing branch.
    code, _ = _git_sync(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}")
    args = ("worktree", "add", str(destination), branch) if code == 0 else (
        "worktree", "add", "-b", branch, str(destination), start_point,
    )
    checked_git(repo, *args)


def import_legacy_history(repo: Path, legacy: Path, run_id: str) -> None:
    if (legacy / ".git").is_dir():
        refs = checked_git(legacy, "for-each-ref", "--format=%(objectname)%00%(refname)", "refs/heads/", "refs/tags/")
        refspecs = []
        for line in refs.splitlines():
            sha, ref = line.split("\0", 1)
            kind, name = ref.removeprefix("refs/").split("/", 1)
            refspecs.append(f"{ref}:refs/{kind}/legacy/{run_id}/{sha}/{name}")
        head = checked_git(legacy, "rev-parse", "HEAD")
        refspecs.append(f"HEAD:refs/heads/legacy/{run_id}/{head}/HEAD")
        # Immutable destinations retain failed attempts even after a legacy task
        # branch is reset for repair. Never force-update the source repository.
        checked_git(repo, "fetch", "--no-tags", str(legacy.resolve()), *refspecs)


def repository_history(repo: Path, limit: int = 50) -> dict[str, Any]:
    branches = []
    for line in checked_git(repo, "for-each-ref", "--format=%(refname:short)%00%(objectname)", "refs/heads/").splitlines():
        name, sha = line.split("\0", 1)
        branches.append({"name": name, "sha": sha})
    raw = checked_git(
        repo, "log", "--all", "--topo-order", f"--max-count={limit}", "-z",
        "--format=%H%x00%P%x00%aI%x00%an%x00%s%x00%D",
    )
    fields = raw.split("\0")
    if fields[-1] == "":
        fields.pop()
    commits = []
    for offset in range(0, len(fields), 6):
        sha, parents, authored_at, author, subject, refs = fields[offset:offset + 6]
        commits.append({
            "sha": sha, "parents": parents.split(), "authored_at": authored_at,
            "author": author, "subject": subject, "refs": refs,
        })
    return {"repo_path": str(repo), "branches": branches, "commits": commits}

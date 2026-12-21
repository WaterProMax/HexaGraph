from __future__ import annotations

import asyncio
import shutil
import threading
from pathlib import Path

_merge_lock = threading.Lock()


def remove_unscoped_added_files(worktree: Path, integration_sha: str, write_set: list[str]) -> list[str]:
    """Drop files added by an older failed attempt outside the current task write_set.

    The task branch keeps in-scope work from previous attempts, but a stray
    generated file committed outside the write_set must not keep poisoning every
    retry.  The old commit remains in git history/evidence; the next attempt
    commit records the deletion so the final merge is clean.
    """
    from app.tools.sandbox import in_write_set

    code, output = _git_sync(
        worktree,
        "diff",
        "--no-renames",
        "--diff-filter=A",
        "--name-only",
        "-z",
        integration_sha,
        "HEAD",
        "--",
    )
    if code != 0:
        return []
    removed: list[str] = []
    for raw in output.split("\0"):
        if not raw:
            continue
        relative = Path(raw)
        if relative.is_absolute() or ".." in relative.parts:
            continue
        target = worktree / relative
        if not target.exists() and not target.is_symlink():
            continue
        if not target.is_symlink() and in_write_set(target.resolve(), worktree, write_set):
            continue
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        else:
            target.unlink(missing_ok=True)
        removed.append(relative.as_posix())
    return sorted(removed)


async def _git(cwd: Path, *args: str) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        "git",
        *args,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    raw, _ = await proc.communicate()
    return proc.returncode or 0, raw.decode("utf-8", errors="replace")


def _git_sync(cwd: Path, *args: str) -> tuple[int, str]:
    import subprocess

    completed = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return completed.returncode, completed.stdout + completed.stderr


async def init_repo(path: Path, files: dict[str, str] | None = None) -> None:
    path.mkdir(parents=True, exist_ok=True)
    await _git(path, "init")
    await _git(path, "config", "user.email", "test3@local")
    await _git(path, "config", "user.name", "Test3")
    for rel, content in (files or {"README.md": "workspace\n"}).items():
        dest = path / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
    await _git(path, "add", "-A")
    await _git(path, "commit", "-m", "init")


def init_repo_sync(path: Path, files: dict[str, str] | None = None) -> None:
    path.mkdir(parents=True, exist_ok=True)
    _git_sync(path, "init")
    _git_sync(path, "config", "user.email", "test3@local")
    _git_sync(path, "config", "user.name", "Test3")
    for rel, content in (files or {"README.md": "workspace\n"}).items():
        dest = path / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
    _git_sync(path, "add", "-A")
    _git_sync(path, "commit", "-m", "init")


def remove_worktree(repo: Path, worktree: Path) -> None:
    _git_sync(repo, "worktree", "remove", "--force", str(worktree))
    _git_sync(repo, "worktree", "prune")
    if worktree.exists():
        shutil.rmtree(worktree, ignore_errors=True)


def _drop_registered_worktree(repo: Path, branch: str) -> None:
    _, listed = _git_sync(repo, "worktree", "list", "--porcelain")
    current_path = ""
    drop: list[str] = []
    expected = f"refs/heads/{branch}"
    for line in listed.splitlines():
        if line.startswith("worktree "):
            current_path = line.split(" ", 1)[1].strip()
        elif line.startswith("branch ") and line.split(" ", 1)[1].strip() == expected and current_path:
            drop.append(current_path)
    for path in drop:
        _git_sync(repo, "worktree", "remove", "--force", path)
    _git_sync(repo, "worktree", "prune")


def create_worktree(repo: Path, worktree: Path, branch: str, start_point: str = "HEAD") -> None:
    worktree.parent.mkdir(parents=True, exist_ok=True)
    code, out = _git_sync(repo, "worktree", "add", "-B", branch, str(worktree), start_point)
    if code == 0:
        return
    remove_worktree(repo, worktree)
    _drop_registered_worktree(repo, branch)
    code, out = _git_sync(repo, "worktree", "add", "-B", branch, str(worktree), start_point)
    if code != 0:
        raise RuntimeError(out)


def sync_approved_plan(repo: Path, run_id: str, plan: dict, expected: str) -> bool:
    """Update only the tracked run record on the managed integration branch."""
    import json

    from app.execution.baseline import hash_artifact
    from app.workspace.atomic import write_text_atomic
    from app.workspace.projects import checked_git

    relative = f"docs/runs/{run_id}/PLAN.json"
    path = repo / relative
    if not (repo / ".git").is_file() or not path.exists():
        return False
    if not path.resolve().is_relative_to(repo.resolve()) or path.resolve() != repo.resolve() / relative:
        raise RuntimeError("计划文件不是运行目录中的普通文件")
    if not checked_git(repo, "ls-files", "--", relative):
        return False
    if (hash_artifact(plan) != expected or checked_git(repo, "branch", "--show-current") != f"run/{run_id}/main"
            or checked_git(repo, "status", "--porcelain", "--", relative)):
        raise RuntimeError("运行分支、计划版本不一致或计划文件有未提交改动，已保留现场")
    previous = path.read_text(encoding="utf-8")
    if json.loads(previous) == plan:
        return False
    write_text_atomic(path, json.dumps(plan, ensure_ascii=False, indent=2))
    try:
        checked_git(repo, "commit", "--only", "-m", "docs: sync approved task plan", "--", relative)
    except RuntimeError:
        write_text_atomic(path, previous)
        raise
    return True


def sync_worktree_with_integration(worktree: Path, integration_sha: str) -> bool:
    """Keep old attempts/dirty files while importing newly completed providers."""
    if _git_sync(worktree, "merge-base", "--is-ancestor", integration_sha, "HEAD")[0] == 0:
        return False
    if _git_sync(worktree, "rev-parse", "--verify", "-q", "MERGE_HEAD")[0] == 0:
        raise RuntimeError("integration_sync_conflict: 工作区已有未解决合并，保留现场等待处理")
    code, output = _git_sync(worktree, "merge", "--no-edit", integration_sha)
    if code:
        # Only abort the merge started here. Never reset a task branch or clean
        # files: dirty/untracked work from previous attempts must survive.
        if _git_sync(worktree, "rev-parse", "--verify", "-q", "MERGE_HEAD")[0] == 0:
            _git_sync(worktree, "merge", "--abort")
        raise RuntimeError("integration_sync_conflict: 上游同步未完成，原产物已保留：" + output[:3000])
    return True


def commit(ws: Path, message: str) -> str:
    _git_sync(ws, "add", "-A")
    # A task can legitimately write content identical to the checked-out file.
    # Never rely on git's localized error text ("nothing to commit" / "无文件要提交").
    code, _ = _git_sync(ws, "diff", "--cached", "--quiet")
    if code == 0:
        return head_sha(ws)
    code, out = _git_sync(ws, "commit", "-m", message)
    if code != 0:
        if _git_sync(ws, "diff", "--cached", "--quiet")[0] == 0:
            return head_sha(ws)
        raise RuntimeError(out)
    return head_sha(ws)


def changed_files(ws: Path, base: str = "HEAD~1") -> list[str]:
    _, out = _git_sync(ws, "diff", "--name-only", base)
    return [line for line in out.splitlines() if line.strip()]


def dirty_files(ws: Path) -> list[str]:
    _, out = _git_sync(ws, "status", "--porcelain")
    names: list[str] = []
    for line in out.splitlines():
        if len(line) >= 4:
            names.append(line[3:].strip())
    return names


def head_sha(ws: Path) -> str:
    _, sha = _git_sync(ws, "rev-parse", "HEAD")
    return sha.strip()


def merge(repo: Path, branch: str) -> dict[str, object]:
    with _merge_lock:
        _, before = _git_sync(repo, "rev-parse", "HEAD")
        code, out = _git_sync(repo, "merge", "--no-ff", "-m", f"merge {branch}", branch)
        if code != 0:
            _git_sync(repo, "merge", "--abort")
            conflicts = []
            for line in out.splitlines():
                if "Merge conflict in " in line:
                    conflicts.append(line.split("Merge conflict in ", 1)[1].strip())
                elif line.endswith("FAILED"):
                    conflicts.append(line)
            return {"ok": False, "conflicts": conflicts or ["conflict"], "before": before.strip(), "output": out}
        return {"ok": True, "conflicts": [], "before": before.strip(), "output": out}


def rollback_merge(repo: Path, before_sha: str) -> None:
    _git_sync(repo, "reset", "--hard", before_sha)


def tag_build(repo: Path, version: str) -> str:
    name = f"build-{version}"
    if (repo / ".git").is_file():
        code, branch = _git_sync(repo, "symbolic-ref", "--short", "HEAD")
        if code == 0 and branch.strip().startswith("run/"):
            name = f"{branch.strip().removesuffix('/main')}/{name}"
    code, out = _git_sync(repo, "tag", "-f", name)
    if code != 0:
        raise RuntimeError(out)
    return name


def is_merged(repo: Path, branch: str, into: str = "HEAD") -> bool:
    code, out = _git_sync(repo, "merge-base", "--is-ancestor", branch, into)
    return code == 0 and "fatal" not in out

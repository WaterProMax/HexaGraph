"""Review a managed project without staging anything in the user's index."""
import hashlib
import os
import re
import subprocess
import tempfile
from pathlib import Path

from app.workspace.managed import _PUBLISH_LOCK


def _git(root, *args, env=None, data=None):
    try:
        result = subprocess.run(["git", "--no-optional-locks", *args], cwd=root, env=env, input=data,
                                capture_output=True, timeout=30)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Git 操作超时，请刷新并核对本地提交状态。") from exc
    if result.returncode:
        raise ValueError("Git 无法读取或提交当前版本，请检查分支、文件权限及 Git 锁。")
    return result.stdout


def _files(root):
    raw = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames")
    return [(row[:2].decode(), row[3:].decode("utf8")) for row in raw.split(b"\0") if row]


def _private(name):
    parts = name.lower().split("/")
    leaf = parts[-1]
    return (any(x in {".git", ".hexagraph", ".venv", "node_modules", "runs", "secrets", ".ssh"} for x in parts)
            or leaf in {"master.key", "bot_keys.json", "project.private.config.json", ".npmrc", ".pypirc"}
            or leaf.startswith(".env") or leaf.endswith((".pem", ".key", ".p12", ".pfx", ".sqlite", ".db")))


def changes_summary(root):
    rows = _files(root)
    # Exported run records are already handled by record_project_progress.
    count = sum(not (name.startswith(("docs/runs/", "audit/")) and name.endswith(".json"))
                or status[0] not in " ?" for status, name in rows)
    return {"count": count, "head": _git(root, "rev-parse", "HEAD").decode().strip()}


def review_changes(project, approved=None):
    root = Path(project["directory"]).resolve()
    branch = project["git_branch"]
    if not re.fullmatch(r"project/[a-z][a-z0-9]{0,15}-[a-z0-9]{8}", branch):
        raise ValueError("只能审查独立项目分支")
    with _PUBLISH_LOCK, tempfile.TemporaryDirectory() as tmp:
        if _git(root, "branch", "--show-current").decode().strip() != branch:
            raise ValueError("当前分支与项目分支不一致")
        rows = _files(root)
        if any(status[0] not in " ?" for status, name in rows):
            raise ValueError("已有暂存内容或冲突，请先在 Git 中处理，工作台不会覆盖。")
        # Leave generated run reports to the standard sync path. Never infer authorship.
        names = [n for _, n in rows if not (n.startswith(("docs/runs/", "audit/")) and n.endswith(".json"))]
        if not names:
            raise ValueError("当前没有待审查的代码改动，请刷新后同步。")
        size = 0
        for name in names:
            file = root / name
            if (_private(name) or file.is_symlink() or not file.resolve().is_relative_to(root)
                    or (file.exists() and not file.is_file())):
                raise ValueError("涉及本地配置、链接或特殊文件，请在 Git 中单独处理：" + name)
            if file.exists():
                size += file.stat().st_size
        if size > 2_000_000 or len(names) > 200:
            raise ValueError("改动较大，请在 Git 中分批审查并提交。")
        head = _git(root, "rev-parse", "HEAD").decode().strip()
        index = Path(tmp) / "index"
        env = {**os.environ, "GIT_INDEX_FILE": str(index), "GIT_LITERAL_PATHSPECS": "1"}
        _git(root, "read-tree", head, env=env)
        _git(root, "add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul",
             data=b"\0".join(n.encode() for n in names), env=env)
        patch = _git(root, "-c", "core.quotePath=false", "diff", "--cached", "--no-ext-diff",
                     "--no-textconv", "--no-color", "--no-renames", head, env=env)
        if not patch or len(patch) > 2_000_000 or b"Binary files " in patch:
            raise ValueError("无法完整展示改动，或包含二进制文件，请在 Git 中单独审查。")
        tree = _git(root, "write-tree", env=env).decode().strip()
        token = hashlib.sha256(f"{project['id']}:{branch}:{head}:{tree}".encode()).hexdigest()
        if approved is None:
            return {"revision": token, "head": head, "branch": branch, "files": names, "diff": patch.decode("utf8")}
        if approved != token:
            raise ValueError("审查后文件或分支已有变化，请重新核对差异。")
        # Install exactly the reviewed tree. Lock the real index before rechecking
        # staged changes. Later working-copy edits remain unstaged.
        gitdir = root / ".git"
        if not gitdir.is_dir() or gitdir.is_symlink() or gitdir.resolve().parent != root:
            raise ValueError("需要独立的项目仓库")
        lock = gitdir / "index.lock"
        try:
            stream = lock.open("xb")
        except FileExistsError as exc:
            raise ValueError("Git 正在更新，请稍后重试。") from exc
        try:
            with stream:
                if (_git(root, "diff", "--cached", "--name-only", head)
                        or _git(root, "branch", "--show-current").decode().strip() != branch
                        or any((gitdir / marker).exists() for marker in
                               ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply"))):
                    raise ValueError("Git 暂存区或分支已变化，请刷新后重试。")
                stream.write(index.read_bytes())
            commit = _git(root, "commit-tree", tree, "-p", head, "-m",
                          "fix: apply reviewed project changes").decode().strip()
            _git(root, "update-ref", "-m", "commit: reviewed project changes", "refs/heads/" + branch, commit, head)
            os.replace(lock, gitdir / "index")
            return {"commit": commit}
        except BaseException:
            lock.unlink(missing_ok=True)
            raise

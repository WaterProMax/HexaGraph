from pathlib import Path

import pytest

from app.workspace.gitops import (
    commit,
    create_worktree,
    head_sha,
    init_repo_sync,
    remove_unscoped_added_files,
    sync_worktree_with_integration,
)
from app.workspace.projects import checked_git


def test_old_attempt_receives_real_business_source_and_keeps_own_history(tmp_path):
    repo, wt = tmp_path / "repo", tmp_path / "old-attempt"
    init_repo_sync(repo, {"README.md": "base"})
    create_worktree(repo, wt, "task/test")
    (wt / "flow.test.js").write_text("old test to repair", encoding="utf-8")
    previous = commit(wt, "old verification attempt")
    (repo / "business.js").write_text("exports.add = (a,b) => a+b;", encoding="utf-8")
    upstream = commit(repo, "real business provider completed")
    assert sync_worktree_with_integration(wt, upstream)
    assert (wt / "business.js").read_text() == "exports.add = (a,b) => a+b;"
    assert (wt / "flow.test.js").read_text() == "old test to repair"
    checked_git(wt, "merge-base", "--is-ancestor", previous, "HEAD")
    checked_git(wt, "merge-base", "--is-ancestor", upstream, "HEAD")
    assert not sync_worktree_with_integration(wt, upstream)


@pytest.mark.parametrize("untracked", [True, False])
def test_conflicting_old_files_are_preserved_instead_of_reset(tmp_path: Path, untracked):
    repo, wt = tmp_path / "repo", tmp_path / "old-attempt"
    init_repo_sync(repo, {"README.md": "base", **({} if untracked else {"business.js": "base\n"})})
    create_worktree(repo, wt, "task/test")
    (wt / "business.js").write_text("old attempt\n", encoding="utf-8")
    if not untracked:
        commit(wt, "old unmerged changes")
    old_head = head_sha(wt)
    (repo / "business.js").write_text("new provider\n", encoding="utf-8")
    upstream = commit(repo, "new business source")
    with pytest.raises(RuntimeError, match="integration_sync_conflict"):
        sync_worktree_with_integration(wt, upstream)
    assert head_sha(wt) == old_head
    assert (wt / "business.js").read_text() == "old attempt\n"


def test_retry_removes_previous_unscoped_added_files(tmp_path: Path) -> None:
    repo, wt = tmp_path / "repo", tmp_path / "old-attempt"
    init_repo_sync(repo, {"README.md": "base"})
    create_worktree(repo, wt, "task/test")
    (wt / "src").mkdir()
    (wt / "src" / "api.js").write_text("in scope\n")
    (wt / "data").mkdir()
    (wt / "data" / "todos.json").write_text("[]\n")
    commit(wt, "old attempt")

    removed = remove_unscoped_added_files(wt, head_sha(repo), ["src/api.js"])

    assert removed == ["data/todos.json"]
    assert (wt / "src" / "api.js").read_text() == "in scope\n"
    assert not (wt / "data" / "todos.json").exists()

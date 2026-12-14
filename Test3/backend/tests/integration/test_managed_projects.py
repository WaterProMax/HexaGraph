from __future__ import annotations

import json
import re
import subprocess
import venv
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.agents.runtime import RoleRegistry
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.main import create_app
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.tools.sandbox import _project_environment, run_command
from app.workspace.gitops import commit, head_sha, init_repo_sync
from app.workspace.managed import abbreviation_for, copy_repository, publish_project, python_in
from app.workspace.projects import checked_git


def _bench(data: Path, root: Path | None = None, auto_push: bool = False) -> Workbench:
    return Workbench(
        Gateway(load_models(), ScriptedProvider()), RoleRegistry(load_roles()), data,
        projects_root=root, project_auto_push=auto_push,
    )


@pytest.fixture
async def managed(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    bench = _bench(data, tmp_path / "frontend/projects")
    try:
        yield bench
    finally:
        await bench.close()


def test_abbreviations_are_ascii_stable_and_validated():
    assert abbreviation_for("Community Activity") == "ca"
    assert abbreviation_for("社区活动") == "sqhd"
    assert abbreviation_for("Anything", "CA") == "ca"
    assert abbreviation_for("123") == "prj"
    assert abbreviation_for("Offline") == "off"
    for bad in ("../escape", "main/one", "中文", "a", "1a"):
        with pytest.raises(ValueError):
            abbreviation_for("Example", bad)


async def test_project_owns_code_environment_records_and_stable_acronym_folder(managed):
    first = managed.create_project("Community Activity", abbreviation="CA")
    second = managed.create_project("Community Activity", abbreviation="CA")
    root = Path(first["directory"])
    assert root.parent == managed.projects_root
    assert re.fullmatch(r"ca-[a-z0-9]{8}", root.name)
    assert root != Path(second["directory"])
    assert checked_git(root, "branch", "--show-current") == first["git_branch"] == f"project/{root.name}"
    assert not python_in(root / ".venv").exists()
    assert json.loads((root / "environment/environment.json").read_text())["language"] == "unresolved"
    assert (root / "environment/setup.py").is_file()
    assert checked_git(root, "status", "--porcelain") == ""
    run = managed.create_run(first["id"], "example")
    run.artifacts["spec"] = {"features": []}
    managed._persist_snapshot(run)
    directory = managed.run_directory(run)
    assert directory == root / "runs" / run.id
    assert (directory / "snapshot.json").is_file()
    assert (directory / "events.jsonl").is_file()
    assert (root / "docs/runs" / run.id / "SPEC.json").is_file()
    assert (root / "audit" / f"{run.id}.json").is_file()
    assert not (managed.data_dir / "runs" / run.id).exists()
    repo = managed._ensure_run_repo(run)
    assert (repo / ".git").is_file()
    assert _project_environment(repo) is None
    assert _project_environment(managed.data_dir) is None
    assert checked_git(root, "check-ignore", ".venv/pyvenv.cfg", f"runs/{run.id}/snapshot.json")
    restored = _bench(managed.data_dir, managed.projects_root)
    try:
        assert restored.projects[first["id"]]["directory"] == str(root)
        assert run.id in restored.runs
        assert restored.run_directory(restored.runs[run.id]) == directory
        assert restored.project_repository(first["id"])["git_branch"] == first["git_branch"]
    finally:
        await restored.close()


async def test_migration_preserves_dirty_files_history_and_original_backup(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    original = _bench(data)
    project = original.create_project("Legacy Project")
    old_project = Path(project["directory"])
    (old_project / "dirty.txt").write_text("keep this", encoding="utf-8")
    run = original.create_run(project["id"], "old")
    old_run = original.run_directory(run)
    init_repo_sync(old_run / "repo", {"example.txt": "original"})
    (old_run / "repo/example.txt").write_text("modified", encoding="utf-8")
    sha = commit(old_run / "repo", "legacy result")
    (old_run / "repo/uncommitted.txt").write_text("keep this too", encoding="utf-8")
    await original.close()
    migrated = _bench(data, tmp_path / "frontend/projects")
    try:
        new_project = Path(migrated.projects[project["id"]]["directory"])
        new_run = migrated.run_directory(migrated.runs[run.id])
        assert (new_project / "dirty.txt").read_text(encoding="utf-8") == "keep this"
        assert (new_run / "repo/uncommitted.txt").read_text(encoding="utf-8") == "keep this too"
        assert head_sha(new_run / "repo") == sha
        assert sha in {item["sha"] for item in migrated.project_repository(project["id"])["commits"]}
        assert old_run.exists() and old_project.exists()
        assert (new_run / "repo/.git").is_dir()
        assert checked_git(new_run / "repo", "rev-parse", "--show-toplevel").replace("\\", "/").endswith("/repo")
    finally:
        await migrated.close()


async def test_linked_worktree_copy_does_not_depend_on_original_gitdir(managed, tmp_path):
    project = managed.create_project("Linked")
    run = managed.create_run(project["id"], "linked")
    source = managed._ensure_run_repo(run)
    (source / "dirty.txt").write_text("preserved", encoding="utf-8")
    dest = tmp_path / "independent"
    copy_repository(source, dest)
    assert (dest / ".git").is_dir()
    assert head_sha(dest) == head_sha(source)
    assert (dest / "dirty.txt").read_text(encoding="utf-8") == "preserved"
    assert not (dest / ".git/worktrees").exists()


async def test_local_bare_remote_gets_only_project_branch_and_exact_sha(managed, tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    project = managed.create_project("Publish", abbreviation="PB")
    root = Path(project["directory"])
    run = managed.create_run(project["id"], "publish")
    run.artifacts["spec"] = {"features": []}
    managed._persist_snapshot(run)
    repo = managed._ensure_run_repo(run)
    (repo / "result.py").write_text("print('done')\n", encoding="utf-8")
    sha = commit(repo, "feat: project result")
    result = publish_project(project, remote=str(remote), run_repo=repo)
    assert result["status"] == "synced"
    assert (root / "result.py").is_file()
    assert sha in checked_git(root, "rev-list", project["git_branch"]).splitlines()
    assert checked_git(remote, "for-each-ref", "--format=%(refname)") == f"refs/heads/{project['git_branch']}"
    assert checked_git(remote, "rev-parse", project["git_branch"]) == result["sha"]
    tracked = checked_git(remote, "ls-tree", "-r", "--name-only", project["git_branch"])
    assert ".venv" not in tracked
    assert f"docs/runs/{run.id}/SPEC.json" in tracked
    again = publish_project(project, remote=str(remote), run_repo=repo)
    assert again["sha"] == result["sha"]


async def test_local_accepted_code_is_updated_even_when_remote_has_failed(managed):
    project = managed.create_project("Offline")
    run = managed.create_run(project["id"], "offline")
    repo = managed._ensure_run_repo(run)
    (repo / "offline.py").write_text("print('local')\n", encoding="utf-8")
    sha = commit(repo, "feat: offline accepted code")
    project["sync"] = {"status": "failed", "error": "offline"}
    managed._sync_project_history(run, accepted=True)
    assert (Path(project["directory"]) / "offline.py").is_file()
    assert sha in checked_git(Path(project["directory"]), "rev-list", project["git_branch"]).splitlines()
    assert project["sync"]["status"] == "failed"


async def test_reviewed_sync_is_exact_and_rejects_stale_or_staged_content(managed, tmp_path, monkeypatch):
    remote = tmp_path / "local.git"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    monkeypatch.setattr("app.services.runtime.publish_project",
                        lambda project, **kw: publish_project(project, remote=str(remote), **kw))
    project = managed.create_project("Review")
    root = Path(project["directory"])
    url = "/api/projects/" + project["id"] + "/repository"
    app = create_app()
    app.state.workbench = managed
    (root / "app.js").write_text("App({})")
    (root / "README.md").unlink()
    (root / ".env").write_text("local")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        before = head_sha(root)
        assert (await client.post(url+"/sync", json={})).json()["status"] == "failed"
        first = (await client.post(url+"/review")).json()
        assert set(first["files"]) == {"app.js", "README.md"} and "App({})" in first["diff"]
        assert checked_git(root, "diff", "--cached", "--name-only") == ""
        (root / "app.js").write_text("App({data:{}})")
        body = {"revision": first["revision"], "confirm_commit": True}
        assert (await client.post(url+"/sync", json=body)).status_code == 409
        assert head_sha(root) == before
        body["revision"] = (await client.post(url+"/review")).json()["revision"]
        assert (await client.post(url+"/sync", json=body, headers={"origin":"https://example.com"})).status_code == 403
        result = (await client.post(url+"/sync", json=body)).json()
        assert result["status"] == "synced", result
        assert checked_git(remote, "rev-parse", project["git_branch"]) == result["sha"] == head_sha(root)
        assert checked_git(root, "status", "--porcelain") == ""
        assert (root / ".env").read_text() == "local"
        (root / "app.js").write_text("changed")
        checked_git(root, "add", "app.js")
        assert (await client.post(url+"/review")).status_code == 409
        assert checked_git(root, "diff", "--cached", "--name-only") == "app.js"


async def test_wechat_requires_local_confirmation_and_registered_path(managed, monkeypatch):
    project = managed.create_project("Mini")
    root = Path(project["directory"])
    (root / "project.config.json").write_text('{"compileType":"miniprogram"}')
    (root / "app.json").write_text('{"pages":["home"]}')
    (root / "app.js").write_text("App({})")
    (root / "home.js").write_text("Page({})")
    (root / "home.wxml").write_text("<view>hello</view>")
    (root / ".hexagraph/environment-local.json").write_text('{"status":"failed"}')
    assert managed.project_repository(project["id"])["environment"]["status"] == "external_preview"
    url = "/api/projects/" + project["id"] + "/local-run/wechat"
    app = create_app()
    app.state.workbench = managed
    paths = []
    monkeypatch.setattr("app.workspace.wechat_preview.open_wechat", lambda path: paths.append(path) or {"message":"ok"})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post(url, json={})).status_code == 403
        assert (await client.post(url, json={"confirm_open": True, "path": "../"})).status_code == 403
        assert (await client.post(url, json={"confirm_open": True})).status_code == 200
        assert paths == [root]


async def test_restart_does_not_commit_existing_user_staged_changes(managed):
    project = managed.create_project("Staged")
    root = Path(project["directory"])
    before = head_sha(root)
    (root / "manual.txt").write_text("user-owned staged content", encoding="utf-8")
    checked_git(root, "add", "manual.txt")
    restored = _bench(managed.data_dir, managed.projects_root)
    try:
        assert head_sha(root) == before
        assert checked_git(root, "diff", "--cached", "--name-only") == "manual.txt"
    finally:
        await restored.close()


async def test_commands_use_project_python_not_the_backend_environment(managed):
    project = managed.create_project("Interpreter")
    run = managed.create_run(project["id"], "python")
    repo = managed._ensure_run_repo(run)
    venv.EnvBuilder(with_pip=False).create(Path(project["directory"]) / ".venv")
    result = await run_command(
        ["python", "-c", "print(__import__('sys').prefix)"], cwd=repo,
        whitelist=["python -c"], timeout=20, env_allow=["PATH", "SYSTEMROOT", "WINDIR"],
    )
    assert result["exit_code"] == 0
    assert Path(result["output"].strip()) == Path(project["directory"]) / ".venv"


async def test_publication_refuses_protected_branch_remote_changes_and_private_history(managed, tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    project = managed.create_project("Secrets")
    root = Path(project["directory"])
    saved = project["git_branch"]
    project["git_branch"] = "main"
    with pytest.raises(ValueError, match="non-project"):
        publish_project(project, remote=str(remote))
    project["git_branch"] = saved
    checked_git(root, "remote", "add", "origin", "https://github.com/other/repo.git")
    with pytest.raises(RuntimeError, match="authorized"):
        publish_project(project, remote=str(remote))
    checked_git(root, "remote", "remove", "origin")
    (root / ".env").write_text("SECRET=private", encoding="utf-8")
    checked_git(root, "add", "-f", ".env")
    checked_git(root, "commit", "-m", "private config")
    with pytest.raises(RuntimeError, match="private environment"):
        publish_project(project, remote=str(remote))
    assert checked_git(remote, "for-each-ref", "--format=%(refname)") == ""


async def test_sync_failure_is_visible_retryable_and_never_claims_upload(managed, monkeypatch):
    project = managed.create_project("Failed Sync")

    def fail(*args, **kwargs):
        raise RuntimeError("GitHub synchronization failed: check authentication")

    monkeypatch.setattr("app.services.runtime.publish_project", fail)
    app = create_app()
    app.state.workbench = managed
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(f"/api/projects/{project['id']}/repository/sync")
        assert response.status_code == 200
        assert response.json()["status"] == "failed"
        response = await client.get(f"/api/projects/{project['id']}/repository")
        assert response.json()["sync"]["status"] == "failed"
        assert not response.json()["sync"].get("sha")
        assert (await client.post("/api/projects/missing/repository/sync")).status_code == 404
        assert (await client.post("/api/projects/missing/environment/prepare")).status_code == 404
    state = json.loads((Path(project["directory"]) / ".hexagraph/sync.json").read_text(encoding="utf-8"))
    assert state["status"] == "failed"


async def test_http_abbreviation_validation_and_history_read_has_no_writes(managed):
    app = create_app()
    app.state.workbench = managed
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        bad = await client.post("/api/projects", json={"name": "Bad", "abbreviation": "../escape"})
        assert bad.status_code == 422
        response = await client.post("/api/projects", json={"name": "Community", "abbreviation": "CA"})
        project = response.json()
        assert response.status_code == 200
        assert Path(project["directory"]).name.startswith("ca-")
        before = head_sha(Path(project["directory"]))
        assert (await client.get(f"/api/projects/{project['id']}/repository")).status_code == 200
        assert head_sha(Path(project["directory"])) == before

from __future__ import annotations

import json
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.agents.runtime import RoleRegistry
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.main import create_app
from app.services.runtime import Workbench
from app.settings import Settings, load_models, load_roles
from app.workspace.gitops import head_sha
from app.workspace.projects import checked_git
from app.workspace.storage import browse_storage, storage_parent


def bench_at(data, root):
    return Workbench(
        Gateway(load_models(), ScriptedProvider()), RoleRegistry(load_roles()), data,
        projects_root=root, project_auto_push=False,
    )


def test_default_is_in_user_home_and_can_be_overridden(tmp_path):
    default = Settings(_env_file=None, test3_projects_dir="").projects_dir()
    assert default == Path.home() / "HexaGraphProjects"
    assert storage_parent(default) == default
    assert Settings(_env_file=None, test3_projects_dir=str(tmp_path)).projects_dir() == tmp_path


def test_default_does_not_change_when_home_is_a_repository(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".git").mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    assert Settings(_env_file=None, test3_projects_dir="").projects_dir() == home / "HexaGraphProjects"


@pytest.mark.parametrize("kind", ["directory", "worktree", "bare"])
async def test_allows_selected_folders_inside_repositories(tmp_path, kind):
    repo = tmp_path / "repo"
    repo.mkdir()
    if kind == "directory":
        (repo / ".git").mkdir()
    elif kind == "worktree":
        (repo / ".git").write_text("gitdir: ../other/.git/worktrees/example")
    else:
        (repo / "HEAD").write_text("ref: refs/heads/main")
        (repo / "objects").mkdir()
    target = repo / "not-created" / "projects"
    assert storage_parent(target) == target
    assert not target.exists()
    before = sorted(path.relative_to(repo).as_posix() for path in repo.rglob("*"))
    bench = bench_at(tmp_path / "data", tmp_path / "default")
    try:
        project = bench.create_project("Chosen Project", storage_directory=str(target))
        root = Path(project["directory"])
        assert root.parent == target
        assert (root / ".git").is_dir()
        assert checked_git(root, "rev-parse", "--show-toplevel") == root.as_posix()
        assert checked_git(root, "branch", "--show-current") == project["git_branch"]
        assert checked_git(root, "log", "--oneline")
        after = sorted(
            path.relative_to(repo).as_posix() for path in repo.rglob("*")
            if not path.is_relative_to(repo / "not-created")
        )
        assert after == before
    finally:
        await bench.close()


def test_relative_paths_and_file_parents_are_rejected(tmp_path):
    with pytest.raises(ValueError, match="绝对"):
        storage_parent("relative/projects")
    file = tmp_path / "file"
    file.touch()
    with pytest.raises(ValueError, match="文件夹"):
        storage_parent(file / "projects")


def test_directory_symlinks_into_repositories_are_allowed(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    link = tmp_path / "alias"
    try:
        link.symlink_to(repo, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows requires symlink privilege")
        raise
    assert storage_parent(link / "projects") == repo / "projects"


def test_browsing_is_read_only_and_only_lists_directories(tmp_path):
    (tmp_path / "alpha").mkdir()
    (tmp_path / "zeta").mkdir()
    (tmp_path / ".hidden").mkdir()
    (tmp_path / "private.env").write_text("not returned")
    default = tmp_path / "missing-default"
    view = browse_storage(default)
    assert view["path"] == str(tmp_path)
    assert view["default_root"] == str(default)
    assert view["directories"] == [
        {"name": name, "path": str(tmp_path / name)} for name in ("alpha", "zeta")
    ]
    assert view["selectable"]
    assert not default.exists()
    (tmp_path / ".git").mkdir()
    assert browse_storage(default)["selectable"]
    assert browse_storage(default)["reason"] == ""


async def test_selected_roots_survive_restart_default_changes_and_keep_run_history(tmp_path):
    data = tmp_path / "data"
    bench = bench_at(data, tmp_path / "default")
    selected = tmp_path / "chosen" / "Projects"
    project = bench.create_project("Community Activity", abbreviation="CA", storage_directory=str(selected))
    second = bench.create_project("Another", storage_directory=str(tmp_path / "other"))
    root = Path(project["directory"])
    assert root.parent == selected
    assert Path(second["directory"]).parent == tmp_path / "other"
    assert checked_git(root, "branch", "--show-current") == project["git_branch"]
    assert checked_git(root, "rev-parse", "--show-toplevel") == root.as_posix()
    assert project["remote_url"] == "https://github.com/WaterProMax/HexaGraph.git"
    assert not bench.projects_root.exists()
    run = bench.create_run(project["id"], "idea")
    worktree = bench._ensure_run_repo(run)
    before = head_sha(root)
    (root / "manual.txt").write_text("preserved")
    checked_git(root, "add", "manual.txt")
    await bench.close()
    restored = bench_at(data, tmp_path / "different-default")
    try:
        assert restored.projects[project["id"]]["repo_path"] == str(root)
        assert restored.run_directory(restored.runs[run.id]) == root / "runs" / run.id
        assert (worktree / ".git").is_file()
        assert checked_git(worktree, "rev-parse", "--show-toplevel") == worktree.as_posix()
        assert head_sha(root) == before
        assert checked_git(root, "diff", "--cached", "--name-only") == "manual.txt"
        assert restored._local_project(project["id"])["id"] == project["id"]
    finally:
        await restored.close()


async def test_legacy_managed_path_is_pinned_not_automatically_moved(tmp_path):
    data = tmp_path / "data"
    original = bench_at(data, tmp_path / "frontend" / "projects")
    project = original.create_project("Existing")
    root = Path(project["directory"])
    await original.close()
    registry_file = data / "projects.json"
    registry = json.loads(registry_file.read_text(encoding="utf-8"))
    registry[project["id"]].pop("storage_parent")
    registry_file.write_text(json.dumps(registry), encoding="utf-8")
    restored = bench_at(data, tmp_path / "external")
    try:
        assert restored.projects[project["id"]]["directory"] == str(root)
        assert restored.projects[project["id"]]["storage_parent"] == str(root.parent)
        assert not (tmp_path / "external").exists()
    finally:
        await restored.close()


async def test_storage_api_and_create_rejection_have_no_unintended_writes(tmp_path):
    bench = bench_at(tmp_path / "data", tmp_path / "default")
    app = create_app()
    app.state.workbench = bench
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/project-storage")
            assert response.status_code == 200
            assert response.json()["default_root"] == str(bench.projects_root)
            assert not bench.projects_root.exists()
            response = await client.get("/api/project-storage", params={"path": str(repo)})
            assert response.json()["selectable"]
            file = tmp_path / "file"
            file.touch()
            for invalid in ("relative", str(file), str(file / "new")):
                response = await client.post("/api/projects", json={"name": "Bad", "storage_directory": invalid})
                assert response.status_code == 400, response.text
            assert not bench.projects
            assert not (repo / "new").exists()
            assert not (bench.data_dir / "projects.json").exists()
            assert (await client.get("/api/project-storage", params={"path": "relative"})).status_code == 400
            selected = repo / "new"
            response = await client.post("/api/projects", json={
                "name": "Good", "abbreviation": "GD", "storage_directory": str(selected),
            })
            assert response.status_code == 200, response.text
            assert Path(response.json()["directory"]).parent == selected
    finally:
        await bench.close()

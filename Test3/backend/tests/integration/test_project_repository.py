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
from app.settings import load_models, load_roles
from app.workspace.gitops import commit, create_worktree, head_sha, init_repo_sync, merge, tag_build
from app.workspace.projects import checked_git, import_legacy_history, project_directory


def _bench(data_dir: Path) -> Workbench:
    return Workbench(Gateway(load_models(), ScriptedProvider()), RoleRegistry(load_roles()), data_dir)


@pytest.fixture
async def bench(tmp_path):
    instance = _bench(tmp_path)
    try:
        yield instance
    finally:
        await instance.close()


async def test_create_projects_have_separate_repositories_and_persist(bench):
    first = bench.create_project("Project One")
    second = bench.create_project("Project One")
    first_repo = Path(first["directory"])
    second_repo = Path(second["directory"])
    assert first_repo != second_repo
    assert first_repo.parent == (bench.data_dir / "projects").resolve()
    for project in (first, second):
        repo = Path(project["repo_path"])
        assert (repo / ".git").is_dir()
        assert checked_git(repo, "branch", "--show-current") == "main"
        assert checked_git(repo, "status", "--porcelain") == ""
        metadata = json.loads((repo / ".hexagraph/project.json").read_text(encoding="utf-8"))
        assert metadata["id"] == project["id"]
    (first_repo / "one.txt").write_text("only one\n", encoding="utf-8")
    sha = commit(first_repo, "feat: first project only")
    assert not (second_repo / "one.txt").exists()
    assert sha not in {row["sha"] for row in bench.project_repository(second["id"])["commits"]}
    restored = _bench(bench.data_dir)
    try:
        assert restored.projects[first["id"]] == first
        assert head_sha(first_repo) == sha
        assert sha in {row["sha"] for row in restored.project_repository(first["id"])["commits"]}
    finally:
        await restored.close()


async def test_run_worktrees_share_history_without_same_task_branch_collisions(bench):
    project = bench.create_project("Shared history")
    project_repo = Path(project["repo_path"])
    runs = [bench.create_run(project["id"], f"idea {number}") for number in range(2)]
    shas = []
    for number, run in enumerate(runs):
        repo = bench._ensure_run_repo(run)
        assert (repo / ".git").is_file()
        common_dir = checked_git(repo, "rev-parse", "--git-common-dir")
        assert (repo / common_dir).resolve() == project_repo / ".git"
        wt = bench.data_dir / "runs" / run.id / "wt" / "T-01"
        branch = bench._task_branch(run, "T-01")
        create_worktree(repo, wt.resolve(), branch)
        (wt / "result.txt").write_text(f"run {number}\n", encoding="utf-8")
        sha = commit(wt, f"T-01 run {number}")
        assert merge(repo, branch)["ok"]
        shas.append(sha)
        tag = tag_build(repo, "1.0")
        assert tag == f"run/{run.id}/build-1.0"
        assert checked_git(project_repo, "rev-parse", tag) == head_sha(repo)
    assert bench._task_branch(runs[0], "T-01") != bench._task_branch(runs[1], "T-01")
    assert bench._task_branch(runs[0], "T-01", "feat/pgh") != bench._task_branch(runs[1], "T-01", "feat/pgh")
    assert not (project_repo / "result.txt").exists()
    for number, run in enumerate(runs):
        repo = bench._ensure_run_repo(run)
        assert (repo / "result.txt").read_text(encoding="utf-8") == f"run {number}\n"
    history = bench.project_repository(project["id"])
    assert set(shas).issubset({row["sha"] for row in history["commits"]})
    assert {f"run/{run.id}/main" for run in runs}.issubset({row["name"] for row in history["branches"]})
    restored = _bench(bench.data_dir)
    try:
        assert set(shas).issubset({row["sha"] for row in restored.project_repository(project["id"])["commits"]})
    finally:
        await restored.close()


async def test_existing_project_and_legacy_run_are_preserved_on_restore(tmp_path):
    project = {"id": "legacy-project", "name": "Legacy", "profile": "python-pytest", "archived": True}
    (tmp_path / "projects.json").write_text(json.dumps({project["id"]: project}), encoding="utf-8")
    original = _bench(tmp_path)
    run = original.create_run(project["id"], "legacy idea")
    repo = tmp_path / "runs" / run.id / "repo"
    init_repo_sync(repo, {"old.txt": "original\n"})
    (repo / "old.txt").write_text("legacy edit\n", encoding="utf-8")
    sha = commit(repo, "legacy change")
    (repo / "uncommitted.txt").write_text("keep me\n", encoding="utf-8")
    await original.close()
    restored = _bench(tmp_path)
    try:
        assert restored.projects[project["id"]]["archived"] is True
        assert (repo / ".git").is_dir()
        assert head_sha(repo) == sha
        assert (repo / "uncommitted.txt").read_text(encoding="utf-8") == "keep me\n"
        history = restored.project_repository(project["id"])
        assert sha in {row["sha"] for row in history["commits"]}
        assert any(row["name"].startswith(f"legacy/{run.id}/") for row in history["branches"])
        assert restored._task_branch(restored.runs[run.id], "T-01") == "task/T-01"
    finally:
        await restored.close()


async def test_project_repository_api_is_read_only_bounded_and_survives_archive(bench):
    app = create_app()
    app.state.workbench = bench
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post("/api/projects", json={"name": "History"})
        assert created.status_code == 200
        project = created.json()
        repo = Path(project["repo_path"])
        before = head_sha(repo)
        response = await client.get(f"/api/projects/{project['id']}/repository?limit=1")
        assert response.status_code == 200
        result = response.json()
        assert result["project_id"] == project["id"]
        assert len(result["commits"]) == 1
        assert result["commits"][0]["sha"] == before
        assert result["commits"][0]["subject"] == "chore: initialize project"
        assert result["commits"][0]["authored_at"]
        assert result["branches"] == [{"name": "main", "sha": before}]
        assert head_sha(repo) == before
        assert checked_git(repo, "status", "--porcelain") == ""
        await client.post(f"/api/projects/{project['id']}/archive")
        assert (await client.get(f"/api/projects/{project['id']}/repository")).status_code == 200
        assert (await client.get("/api/projects/missing/repository")).status_code == 404
        for limit in (0, -1, 201):
            assert (await client.get(f"/api/projects/{project['id']}/repository?limit={limit}")).status_code == 422


async def test_development_environment_requires_real_verification_and_is_separate_from_preview(bench):
    project = bench.create_project("Environment states")
    other = bench.create_project("Other project")
    assert bench.project_repository(project["id"])["development_environment"] == {
        "status": "not_configured", "languages": [], "automation_active": False,
    }
    run = bench.create_run(project["id"], "Node application")
    workspace = f"runs/{run.id}/repo"
    run.artifacts["automation"] = {"status": "preparing", "approved_at": 1}
    run.artifacts["environment_configurations"] = {workspace: {"languages": ["JavaScript/TypeScript"]}}
    # A model-selected configuration alone never implies a prepared environment.
    assert bench.project_repository(project["id"])["development_environment"]["status"] == "not_configured"
    bench.emit(run, "automation.environment_agent", run.id, {"workspace": workspace})
    assert bench.project_repository(project["id"])["development_environment"]["status"] == "preparing"
    bench.emit(run, "automation.environment_ready", run.id, {"workspace": workspace, "initial": True})
    bench.emit(run, "automation.environment_agent", run.id, {"workspace": workspace})
    bench.emit(run, "automation.environment_ready", run.id, {"workspace": workspace, "initial": False})
    verified_at = run.events[-1]["ts"]
    # Later execution failure does not invalidate the earlier environment verification.
    run.artifacts["automation"]["status"] = "blocked"
    bench.emit(run, "automation.environment_agent", run.id, {"workspace": f"runs/{run.id}/wt/W1-01"})
    result = bench.project_repository(project["id"])
    assert result["development_environment"] == {
        "status": "verified", "languages": ["JavaScript/TypeScript"], "run_id": run.id,
        "workspace": workspace, "verified_at": verified_at, "automation_active": False,
    }
    assert result["environment"]["status"] != "ready"
    assert bench.project_repository(other["id"])["development_environment"]["status"] == "not_configured"
    bench._persist_snapshot(run)
    restored = _bench(bench.data_dir)
    try:
        assert restored.project_repository(project["id"])["development_environment"] == result["development_environment"]
        app = create_app()
        app.state.workbench = restored
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(f"/api/projects/{project['id']}/repository")
        assert response.status_code == 200
        assert response.json()["development_environment"] == result["development_environment"]
    finally:
        await restored.close()


async def test_development_environment_uses_latest_approval_not_run_id_order(bench):
    project = bench.create_project("Latest environment")
    runs = [bench.create_run(project["id"], f"idea {number}") for number in range(2)]
    older, newer = sorted(runs, key=lambda run: run.id, reverse=True)
    for number, run in enumerate((older, newer), start=1):
        run.artifacts["automation"] = {"status": "blocked", "approved_at": number}
        bench.emit(run, "automation.environment_agent", run.id, {"workspace": f"runs/{run.id}/repo"})
        if run is older:
            bench.emit(run, "automation.environment_ready", run.id, {"initial": True})
    state = bench.project_repository(project["id"])["development_environment"]
    assert state["run_id"] == newer.id
    assert state["status"] == "incomplete"
    assert state["verified_at"] is None
    bench.emit(newer, "automation.environment_ready", newer.id, {"initial": True})
    assert bench.project_repository(project["id"])["development_environment"]["status"] == "verified"
    # A fresh configuration attempt must not continue displaying an old success.
    bench.emit(newer, "automation.environment_agent", newer.id, {"workspace": f"runs/{newer.id}/repo"})
    assert bench.project_repository(project["id"])["development_environment"]["status"] == "incomplete"


async def test_legacy_rewritten_branches_and_tags_keep_previous_audit_records(bench):
    project = bench.create_project("Legacy retries")
    project_repo = Path(project["repo_path"])
    run = bench.create_run(project["id"], "retry")
    repo = bench.data_dir / "runs" / run.id / "repo"
    init_repo_sync(repo, {"old.txt": "original\n"})
    base = head_sha(repo)
    checked_git(repo, "checkout", "-b", "task/T-01")
    (repo / "old.txt").write_text("first attempt\n", encoding="utf-8")
    first = commit(repo, "first attempt")
    checked_git(repo, "tag", "-a", "v1", "-m", "legacy tag")
    import_legacy_history(project_repo, repo, run.id)
    checked_git(repo, "checkout", "-B", "task/T-01", base)
    (repo / "old.txt").write_text("second attempt\n", encoding="utf-8")
    second = commit(repo, "second attempt")
    import_legacy_history(project_repo, repo, run.id)
    import_legacy_history(project_repo, repo, run.id)
    history = bench.project_repository(project["id"])
    assert {first, second}.issubset({row["sha"] for row in history["commits"]})
    assert checked_git(project_repo, "tag", "--list", "legacy/*").endswith("/v1")
    assert head_sha(repo) == second


async def test_failed_initialization_does_not_register_project(bench, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("git unavailable")

    monkeypatch.setattr("app.workspace.projects.checked_git", fail)
    with pytest.raises(RuntimeError, match="git unavailable"):
        bench.create_project("Broken")
    assert bench.projects == {}
    assert not (bench.data_dir / "projects.json").exists()
    assert list((bench.data_dir / "projects").iterdir()) == []


def test_project_directory_rejects_traversal(tmp_path):
    for project_id in ("../escape", "..", ".", "nested/child", str(tmp_path / "outside")):
        with pytest.raises(ValueError):
            project_directory(tmp_path, project_id)

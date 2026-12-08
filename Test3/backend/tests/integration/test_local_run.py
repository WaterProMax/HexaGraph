from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import time
from pathlib import Path

import httpx
import psutil
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.agents.runtime import RoleRegistry
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.main import create_app
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.workspace.environment_plan import source_evidence
from app.workspace.local_run import LocalRunError, LocalRunManager, RunConfig, ServiceConfig, Session, inside, plan
from app.workspace.projects import checked_git


@pytest.fixture
async def managed(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    bench = Workbench(
        Gateway(load_models(), ScriptedProvider()), RoleRegistry(load_roles()), data,
        projects_root=tmp_path / "projects", project_auto_push=False,
    )
    try:
        yield bench
    finally:
        await bench.close()


async def wait_state(bench, project_id, states):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        state = await bench.project_local_status(project_id)
        if state["status"] in states:
            return state
        await asyncio.sleep(.05)
    raise AssertionError(bench.local_runner.snapshot(project_id))


def static_project(bench):
    project = bench.create_project("Local Preview")
    root = Path(project["directory"])
    (root / "index.html").write_text("<html><body>local preview</body></html>", encoding="utf-8")
    return project, root


def model_plan(runtime="static", **extra):
    return {
        "languages": ["HTML"] if runtime == "static" else ["JavaScript"],
        "summary": "使用真实应用入口", "blockers": [],
        "config": {"version": 1, "services": [{"name": "web", "runtime": runtime, **extra}]},
    }


async def start(bench, project_id, prepare_only=False, reanalyze=False):
    state = await bench.project_local_status(project_id)
    return await bench.start_project_local(project_id, state["config_hash"], state["source_hash"], prepare_only, reanalyze)


async def test_model_static_start_health_stop_restart_and_traceable_plan(managed):
    project, root = static_project(managed)
    managed.gateway.provider.push(model_plan())
    checked_git(root, "add", "index.html")
    checked_git(root, "commit", "-m", "test application")
    (root / "user.txt").write_text("staged user change")
    checked_git(root, "add", "user.txt")
    initial = await managed.project_local_status(project["id"])
    assert initial["status"] == "stopped"
    assert not managed.gateway.provider.calls
    await start(managed, project["id"])
    state = await wait_state(managed, project["id"], {"running", "failed"})
    assert state["status"] == "running", state
    assert state["analysis"]["source"] == "model"
    assert state["analysis"]["languages"] == ["HTML"]
    assert not (root / ".venv").exists()
    assert checked_git(root, "diff", "--cached", "--name-only") == "user.txt"
    assert "environment/run.json" in checked_git(root, "show", "--format=", "--name-only", "HEAD")
    url = state["services"][0]["url"]
    async with httpx.AsyncClient(trust_env=False) as client:
        assert (await client.get(url)).text == "<html><body>local preview</body></html>"
        for path in ("/.env", "/.git/config", "/environment/run.json", "/src/"):
            assert (await client.get(url + path)).status_code in {403, 404}
    pids = list(managed.local_runner.sessions[project["id"]].identities)
    await managed.stop_project_local(project["id"])
    assert all(not psutil.pid_exists(pid) for pid in pids)
    async with httpx.AsyncClient(trust_env=False) as client:
        with pytest.raises(httpx.HTTPError):
            await client.get(url)
    await start(managed, project["id"])
    state = await wait_state(managed, project["id"], {"running", "failed"})
    assert state["status"] == "running", state
    assert len(managed.gateway.provider.calls) == 1
    managed.set_project_archived(project["id"], True)
    assert (await managed.stop_project_local(project["id"]))["status"] == "stopped"
    with pytest.raises(LocalRunError):
        await start(managed, project["id"])


async def test_node_model_plan_prepares_without_python_and_starts_real_server(managed):
    project = managed.create_project("Node App")
    root = Path(project["directory"])
    (root / "package.json").write_text(json.dumps({"name": "local-test", "version": "1.0.0", "scripts": {"dev": "node server.js"}}))
    (root / "server.js").write_text(
        "require('http').createServer((req,res)=>res.end('node preview')).listen(Number(process.env.PORT),process.env.HOST);\n",
    )
    managed.gateway.provider.push(model_plan("node", script="dev"))
    await start(managed, project["id"], True)
    state = await wait_state(managed, project["id"], {"prepared", "failed"})
    assert state["status"] == "prepared", state
    assert not managed.local_runner.sessions[project["id"]].processes
    assert not (root / ".venv").exists()
    # npm writes a lockfile; source changes require re-analysis rather than stale reuse.
    managed.gateway.provider.push(model_plan("node", script="dev"))
    await start(managed, project["id"])
    state = await wait_state(managed, project["id"], {"running", "failed"})
    assert state["status"] == "running", state
    async with httpx.AsyncClient(trust_env=False) as client:
        assert (await client.get(state["services"][0]["url"])).text == "node preview"


async def test_python_uses_model_packages_in_project_venv(managed, monkeypatch):
    project = managed.create_project("Python API")
    root = Path(project["directory"])
    (root / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n")
    (root / "requirements.txt").write_text("fastapi>=0.115\nuvicorn\n", encoding="utf-8")
    managed.gateway.provider.push({
        **model_plan(), "languages": ["Python"],
        "config": {"services": [{"name": "api", "runtime": "fastapi", "entry": "main:app", "packages": ["fastapi>=0.115", "uvicorn"]}]},
    })
    prepared = []

    async def prepare(project, cwd, session, service):
        prepared.append((cwd, service))

    monkeypatch.setattr(managed.local_runner, "prepare_python", prepare)
    await start(managed, project["id"], True)
    state = await wait_state(managed, project["id"], {"prepared", "failed"})
    assert state["status"] == "prepared", state.get("error") or state
    assert prepared[0][0] == root
    assert prepared[0][1].packages == ["fastapi>=0.115", "uvicorn"]


async def test_python_application_runs_in_its_own_environment(managed, monkeypatch):
    project = managed.create_project("Python HTTP")
    root = Path(project["directory"])
    (root / "main.py").write_text(
        "import os\nfrom http.server import BaseHTTPRequestHandler, HTTPServer\n"
        "class Handler(BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        self.send_response(200)\n        self.end_headers()\n        self.wfile.write(b'python preview')\n"
        "HTTPServer((os.environ['HOST'], int(os.environ['PORT'])), Handler).serve_forever()\n"
    )
    managed.gateway.provider.push({**model_plan("python", entry="main.py"), "languages": ["Python"]})
    installs = []

    async def install(session, argv, cwd, env, name):
        installs.append(argv)

    # This fixture uses only stdlib; package downloads are independently exercised by Node.
    monkeypatch.setattr(managed.local_runner, "_install", install)
    await start(managed, project["id"])
    state = await wait_state(managed, project["id"], {"running", "failed"})
    assert state["status"] == "running", state
    assert (root / ".venv/pyvenv.cfg").is_file()
    assert installs
    assert "--python" in installs[0] or "-m" in installs[0]
    async with httpx.AsyncClient(trust_env=False) as client:
        assert (await client.get(state["services"][0]["url"])).text == "python preview"


async def test_http_prepare_and_start_return_background_sessions(managed):
    project, root = static_project(managed)
    managed.gateway.provider.push(model_plan())
    app = create_app()
    app.state.workbench = managed
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        endpoint = f"/api/projects/{project['id']}/local-run"
        state = (await client.get(endpoint)).json()
        body = {"confirm_local_execution": True, "config_hash": state["config_hash"], "source_hash": state["source_hash"]}
        response = await client.post(endpoint + "/prepare", json=body)
        assert response.status_code == 200 and response.json()["status"] in {"analyzing", "preparing", "prepared"}
        state = await wait_state(managed, project["id"], {"prepared", "failed"})
        assert state["status"] == "prepared", state
        body.update(config_hash=state["config_hash"], source_hash=state["source_hash"])
        assert (await client.post(endpoint + "/start", json=body)).status_code == 200
        state = await wait_state(managed, project["id"], {"running", "failed"})
        assert state["status"] == "running", state
        assert (await client.post(endpoint + "/stop")).json()["status"] == "stopped"


async def test_scaffold_only_is_not_a_python_application(managed):
    project = managed.create_project("Pending App")
    managed.gateway.provider.push({"languages": [], "summary": "只有测试脚手架", "blockers": ["尚未生成真实应用入口"], "config": None})
    await start(managed, project["id"])
    state = await wait_state(managed, project["id"], {"failed"})
    assert state["analysis"]["blockers"] == ["尚未生成真实应用入口"]
    assert not state["available"]
    assert not managed.local_runner.sessions[project["id"]].processes
    assert not (Path(project["directory"]) / ".venv").exists()


async def test_evidence_redacts_local_and_embedded_secrets_and_ignores_private_trees(managed):
    project, root = static_project(managed)
    (root / ".env").write_text("PRIVATE_VALUE=unmistakable-private-value\n")
    (root / "main.js").write_text("const token='hardcoded-sensitive-value'; console.log('unmistakable-private-value');")
    (root / "secrets").mkdir()
    (root / "secrets/private.txt").write_text("private-file-contents")
    managed.gateway.provider.push(model_plan())
    await start(managed, project["id"], True)
    state = await wait_state(managed, project["id"], {"prepared", "failed"})
    assert state["status"] == "prepared", state
    prompt = json.dumps(managed.gateway.provider.calls)
    for secret in ("unmistakable-private-value", "hardcoded-sensitive-value", "private-file-contents"):
        assert secret not in prompt
    assert ".env" not in source_evidence(root)["files"]


async def test_required_environment_blocks_before_install_and_never_returns_value(managed):
    project, root = static_project(managed)
    managed.gateway.provider.push(model_plan(required_env=["API_KEY"]))
    await start(managed, project["id"])
    state = await wait_state(managed, project["id"], {"failed"})
    assert state["missing_env"] == ["web: API_KEY"]
    assert not managed.local_runner.sessions[project["id"]].processes
    (root / ".env").write_text("API_KEY=local-private-secret\n")
    await start(managed, project["id"], True)
    state = await wait_state(managed, project["id"], {"prepared", "failed"})
    assert state["status"] == "prepared", state
    assert "local-private-secret" not in json.dumps(state)


async def test_source_change_during_analysis_never_installs(managed, monkeypatch):
    project, root = static_project(managed)
    entered, release = asyncio.Event(), asyncio.Event()
    from app.schemas.project_run import EnvironmentPlan

    async def delayed(*args, **kwargs):
        entered.set()
        await release.wait()
        return EnvironmentPlan.model_validate(model_plan())

    monkeypatch.setattr("app.services.runtime.call_agent", delayed)
    await start(managed, project["id"])
    await entered.wait()
    (root / "index.html").write_text("new app")
    release.set()
    state = await wait_state(managed, project["id"], {"failed"})
    assert "源码已改变" in state["error"]
    assert not (root / "environment/run.json").exists()


async def test_cancel_during_model_analysis_and_double_start_are_safe(managed, monkeypatch):
    project, root = static_project(managed)
    entered = asyncio.Event()

    async def delayed(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("app.services.runtime.call_agent", delayed)
    await start(managed, project["id"])
    await entered.wait()
    task = managed.local_runner.sessions[project["id"]].task
    await start(managed, project["id"])
    assert managed.local_runner.sessions[project["id"]].task is task
    await managed.stop_project_local(project["id"])
    assert task.done()
    assert not (root / "environment/run.json").exists()
    assert (await managed.project_local_status(project["id"]))["status"] == "stopped"


async def test_prepare_endpoint_requires_confirmation(managed):
    project, _root = static_project(managed)
    app = create_app()
    app.state.workbench = managed
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        path = f"/api/projects/{project['id']}/environment/prepare"
        assert (await client.post(path)).status_code == 403
        refused = await client.post(path, json={"confirm_local_execution": False, "source_hash": "a" * 64})
        assert refused.status_code == 403
        assert (await client.post("/api/projects/missing/environment/prepare")).status_code == 404


async def test_http_confirmation_origin_host_and_stale_checks(managed):
    project, root = static_project(managed)
    app = create_app()
    app.state.workbench = managed
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        endpoint = f"/api/projects/{project['id']}/local-run"
        state = (await client.get(endpoint)).json()
        body = {"config_hash": state["config_hash"], "source_hash": state["source_hash"]}
        assert (await client.post(endpoint + "/start", json=body)).status_code == 403
        body["confirm_local_execution"] = True
        for headers in ({"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}, {"Host": "evil.example"}):
            assert (await client.post(endpoint + "/start", json=body, headers=headers)).status_code == 403
        (root / "index.html").write_text("changed")
        assert (await client.post(endpoint + "/start", json=body)).status_code == 409
        assert (await client.get("/api/projects/missing/local-run")).status_code == 404
        assert (await client.put(endpoint + "/config", json={"services": [{"name": "web", "runtime": "static", "command": "evil"}]})).status_code == 422
        assert not managed.gateway.provider.calls


async def test_port_collision_selects_free_port_and_close_kills_owned_process(managed):
    project, root = static_project(managed)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = sock.getsockname()[1]
        managed.gateway.provider.push(model_plan(port=port))
        await start(managed, project["id"])
        state = await wait_state(managed, project["id"], {"running", "failed"})
        assert state["status"] == "running", state
        assert state["services"][0]["port"] != port
        session = managed.local_runner.sessions[project["id"]]
        identities = list(session.identities.values())
        await managed.local_runner.close()
        assert not any(process.is_running() for process in identities)


async def test_logs_redact_secret_split_across_reads_and_cleanup_child(tmp_path):
    manager = LocalRunManager()
    session = Session(tmp_path, secrets={"chunked-private-secret"})
    script = (
        "import sys,time,subprocess;"
        "subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
        "sys.stdout.write('chunked-private-');sys.stdout.flush();time.sleep(.2);"
        "print('secret');sys.stdout.flush();time.sleep(60)"
    )
    try:
        process = await manager._spawn(session, [sys.executable, "-c", script], tmp_path, dict(os.environ), "test")
        await asyncio.sleep(.8)
        manager._remember_children(session)
        children = list(session.identities.values())
        assert len(children) >= 2
        await manager._cleanup(session)
        assert process.returncode is not None
        assert not any(child.is_running() for child in children)
        text = json.dumps(session.snapshot())
        assert "chunked-private-" not in text
        assert "REDACTED" in text
    finally:
        await manager._cleanup(session)


@pytest.mark.skipif(os.name != "nt", reason="Windows job ownership")
async def test_job_cleans_descendant_even_when_parent_has_exited(tmp_path):
    manager = LocalRunManager()
    session = Session(tmp_path)
    script = (
        "import subprocess,sys,time;"
        "child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
        "print(child.pid,flush=True);time.sleep(.4)"
    )
    try:
        process = await manager._spawn(session, [sys.executable, "-c", script], tmp_path, dict(os.environ), "test")
        for _ in range(100):
            if process.returncode is not None and session.logs:
                break
            await asyncio.sleep(.05)
        assert process.returncode == 0
        child = psutil.Process(int(session.logs[0]["text"].strip()))
        assert child.is_running()
        await manager._cleanup(session)
        # Windows can retain a terminated PID while a process handle is still open.
        assert child.wait(timeout=3) is not None
    finally:
        await manager._cleanup(session)


async def test_cancel_during_spawn_keeps_child_owned(tmp_path, monkeypatch):
    manager = LocalRunManager()
    session = Session(tmp_path)
    entered, release = asyncio.Event(), asyncio.Event()
    original = asyncio.create_subprocess_exec

    async def delayed(*args, **kwargs):
        entered.set()
        await release.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", delayed)
    task = asyncio.create_task(manager._spawn(session, [sys.executable, "-c", "import time;time.sleep(60)"], tmp_path, dict(os.environ), "test"))
    await entered.wait()
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    children = list(session.identities.values())
    assert children
    await manager._cleanup(session)
    assert not any(child.is_running() for child in children)


async def test_model_cannot_supply_a_shell_command(managed):
    project, root = static_project(managed)
    invalid = model_plan(command="arbitrary shell")
    managed.gateway.provider.queue.extend([invalid, invalid])
    await start(managed, project["id"])
    state = await wait_state(managed, project["id"], {"failed"})
    assert "模型环境规划失败" in state["error"]
    assert not (root / "environment/run.json").exists()
    assert not managed.local_runner.sessions[project["id"]].processes


async def test_missing_toolchain_blocks_before_any_dependency_install(managed, monkeypatch):
    import shutil

    project = managed.create_project("Go Service")
    root = Path(project["directory"])
    (root / "go.mod").write_text("module example\n")
    managed.gateway.provider.push({**model_plan("go"), "languages": ["Go"]})
    original = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name: None if name == "go" else original(name))
    await start(managed, project["id"])
    state = await wait_state(managed, project["id"], {"failed"})
    assert "缺少 go 工具链" in state["error"]
    assert not managed.local_runner.sessions[project["id"]].processes
    assert not (root / ".venv").exists()


@pytest.mark.parametrize("runtime,manifest", [("go", "go.mod"), ("rust", "Cargo.toml"), ("dotnet", "test.csproj"), ("maven", "pom.xml"), ("php", "index.php")])
def test_language_specific_plans_are_not_python(tmp_path, runtime, manifest):
    (tmp_path / manifest).write_text("")
    (tmp_path / "environment").mkdir()
    (tmp_path / "environment/run.json").write_text(RunConfig(services=[ServiceConfig(name="app", runtime=runtime)]).model_dump_json())
    state = plan(tmp_path)
    assert state["available"]
    assert state["config"]["services"][0]["runtime"] == runtime


@pytest.mark.parametrize("runtime,manifest,expected", [
    ("go", "go.mod", "download"), ("rust", "Cargo.toml", "build"), ("dotnet", "test.csproj", "restore"),
    ("maven", "pom.xml", "compile"), ("php", "index.php", None),
])
async def test_fixed_language_adapters_prepare_only_without_running_app(tmp_path, monkeypatch, runtime, manifest, expected):
    import shutil

    (tmp_path / manifest).write_text("")
    (tmp_path / "environment").mkdir()
    config = RunConfig(services=[ServiceConfig(name="app", runtime=runtime)])
    (tmp_path / "environment/run.json").write_text(config.model_dump_json())
    monkeypatch.setattr(shutil, "which", lambda name: sys.executable)
    manager = LocalRunManager()
    session = Session(tmp_path, mode="prepare")
    commands = []

    async def install(session, argv, cwd, env, name):
        assert all(str(tmp_path) in value for key, value in env.items() if key in {"GOPATH", "GOCACHE", "CARGO_HOME", "NUGET_PACKAGES"})
        commands.append(argv)

    monkeypatch.setattr(manager, "_install", install)
    await manager._run(session, config, None)
    assert session.status == "prepared", session.snapshot()
    assert not session.processes
    assert not (tmp_path / ".venv").exists()
    if expected:
        assert expected in commands[0]
    else:
        assert not commands


async def test_all_dependencies_are_prepared_before_any_app_starts(tmp_path, monkeypatch):
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"api": "node api.js", "web": "node web.js"}}))
    (tmp_path / "environment").mkdir()
    config = RunConfig(services=[
        ServiceConfig(name="api", runtime="node", script="api"),
        ServiceConfig(name="web", runtime="node", script="web"),
    ])
    (tmp_path / "environment/run.json").write_text(config.model_dump_json())
    manager = LocalRunManager()
    session = Session(tmp_path)
    installed = []

    async def install(session, argv, cwd, env, name):
        installed.append(name)

    async def spawn(session, argv, cwd, env, name):
        assert installed == ["api", "web"]
        raise LocalRunError("test stops before executing application code")

    monkeypatch.setattr(manager, "_install", install)
    monkeypatch.setattr(manager, "_spawn", spawn)
    await manager._run(session, config, None)
    assert session.error == "test stops before executing application code"
    assert session.status == "failed"

def test_paths_commands_and_registry_packages_are_validated(tmp_path):
    for value in ("../outside", "C:/outside", ".git/config", "node_modules/test"):
        with pytest.raises(LocalRunError):
            inside(tmp_path, value)
    with pytest.raises(ValidationError):
        ServiceConfig(name="app", runtime="python", packages=["--index-url=https://evil"])
    with pytest.raises(ValidationError):
        ServiceConfig(name="app", runtime="python", command="rm -rf /")


def test_plan_explains_invalid_config_without_absolute_paths(tmp_path):
    from app.workspace.local_run import CONFIG_FILE, plan

    config_path = tmp_path / CONFIG_FILE
    config_path.parent.mkdir(parents=True)
    config_path.write_text(json.dumps({
        "version": 1,
        "services": [{"name": "app", "runtime": "python", "entry": "missing.py"}],
    }), encoding="utf-8")
    missing = plan(tmp_path)
    assert "入口" in missing["reason"]
    assert str(tmp_path) not in missing["reason"]

    config_path.write_text(json.dumps({
        "version": 1,
        "services": [{"name": "app", "runtime": "python", "entry": "app.py", "port": "nope"}],
    }), encoding="utf-8")
    invalid = plan(tmp_path)
    assert "运行配置格式不正确" in invalid["reason"]
    assert "port" in invalid["reason"]
    assert str(tmp_path) not in invalid["reason"]

    config_path.write_text(json.dumps({
        "version": 1,
        "services": [{"name": "app", "runtime": "static", "cwd": "../outside"}],
    }), encoding="utf-8")
    escaped = plan(tmp_path)
    assert "运行配置无效" in escaped["reason"]
    assert str(tmp_path) not in escaped["reason"]


def test_sanitize_project_env_drops_installer_controls():
    from app.workspace.local_run import sanitize_project_env

    cleaned = sanitize_project_env({
        "PIP_INDEX_URL": "http://evil",
        "npm_config_registry": "http://evil",
        "LD_PRELOAD": "x.so",
        "APP_NAME": "x",
        "PATH": "/tmp",
    })
    assert cleaned == {"APP_NAME": "x"}


async def test_started_process_does_not_receive_installer_env(managed, monkeypatch):
    project, root = static_project(managed)
    (root / ".env").write_text(
        "PIP_INDEX_URL=http://evil\nNPM_CONFIG_REGISTRY=http://evil\nAPP_NAME=x\n",
        encoding="utf-8",
    )
    (root / "app.py").write_text(
        "import os\nfrom pathlib import Path\n"
        "Path('env.txt').write_text('\\n'.join(f'{k}={v}' for k, v in sorted(os.environ.items())))\n"
        "import time\ntime.sleep(30)\n",
        encoding="utf-8",
    )

    async def fake_prepare(_project, _cwd, session, _service):
        bindir = session.root / ".venv" / ("Scripts" if os.name == "nt" else "bin")
        bindir.mkdir(parents=True, exist_ok=True)
        python = bindir / ("python.exe" if os.name == "nt" else "python")
        if not python.exists():
            python.symlink_to(sys.executable)

    monkeypatch.setattr(managed.local_runner, "prepare_python", fake_prepare)
    managed.gateway.provider.push(model_plan("python", entry="app.py", startup_timeout=2))
    await start(managed, project["id"])
    deadline = time.monotonic() + 8
    env_file = root / "env.txt"
    while not env_file.exists() and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    text = env_file.read_text(encoding="utf-8")
    assert "APP_NAME=x" in text
    assert "PIP_INDEX_URL" not in text
    assert "NPM_CONFIG_REGISTRY" not in text
    await managed.stop_project_local(project["id"])


def test_declared_python_packages_reads_requirements_and_pyproject(tmp_path):
    from app.workspace.environment_plan import declared_python_packages

    (tmp_path / "requirements.txt").write_text(
        "Evil_Pkg==1.2.3\n# comment\n-r other.txt\nrequests[security]>=2\n",
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\ndependencies = ["Foo.Bar>=1"]\n',
        encoding="utf-8",
    )
    config = RunConfig(services=[ServiceConfig(name="app", runtime="python", entry="app.py")])
    assert declared_python_packages(tmp_path, config) == {"evil-pkg", "requests", "foo-bar"}


async def test_model_python_package_must_be_declared(managed, monkeypatch):
    project, root = static_project(managed)
    (root / "app.py").write_text("print(1)\n", encoding="utf-8")
    managed.gateway.provider.push(model_plan("python", entry="app.py", packages=["evil-pkg"]))
    await start(managed, project["id"], prepare_only=True)
    failed = await wait_state(managed, project["id"], {"failed"})
    assert "依赖清单之外" in failed["error"]
    assert "evil-pkg" in failed["error"]

    (root / "requirements.txt").write_text("evil-pkg==1\n", encoding="utf-8")
    from app.workspace.environment_plan import invalidate_evidence

    invalidate_evidence(root)

    async def noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(managed.local_runner, "prepare_python", noop)
    managed.gateway.provider.push(model_plan("python", entry="app.py", packages=["Evil_Pkg"]))
    await start(managed, project["id"], prepare_only=True)
    prepared = await wait_state(managed, project["id"], {"prepared", "failed"})
    assert prepared["status"] == "prepared"
    assert "依赖清单之外" not in prepared["error"]


def test_public_plan_reuses_source_evidence_for_three_seconds(tmp_path, monkeypatch):
    import os

    from app.workspace.environment_plan import invalidate_evidence, public_plan, source_evidence

    (tmp_path / "index.html").write_text("<html>one</html>", encoding="utf-8")
    walks = {"count": 0}
    real_walk = os.walk

    def counted(*args, **kwargs):
        walks["count"] += 1
        return real_walk(*args, **kwargs)

    monkeypatch.setattr("app.workspace.environment_plan.os.walk", counted)
    first = public_plan(tmp_path)
    after_first = walks["count"]
    public_plan(tmp_path)
    assert walks["count"] == after_first
    (tmp_path / "index.html").write_text("<html>two</html>", encoding="utf-8")
    invalidate_evidence(tmp_path)
    changed = source_evidence(tmp_path)["fingerprint"]
    assert changed != first["source_hash"]


async def test_start_sees_source_changes_despite_cached_plan(managed):
    project, root = static_project(managed)
    from app.workspace.environment_plan import public_plan

    current = public_plan(root)
    (root / "index.html").write_text("<html>changed</html>", encoding="utf-8")
    with pytest.raises(LocalRunError, match="项目源码或运行配置已改变"):
        await managed.start_project_local(project["id"], current["config_hash"], current["source_hash"])


def test_session_log_persists_at_most_twice_a_second(tmp_path, monkeypatch):
    from app.workspace import local_run as local_run_module

    calls: list[dict] = []
    real = local_run_module._write_json

    def counted(path, payload):
        calls.append(payload)
        return real(path, payload)

    monkeypatch.setattr(local_run_module, "_write_json", counted)
    session = local_run_module.Session(tmp_path)
    for index in range(500):
        session.log("app", f"line {index}")
    assert len(calls) < 20
    session._persist(force=True)
    stored = (tmp_path / ".hexagraph/local-runtime.json").read_text(encoding="utf-8")
    assert "line 499" in stored


def test_restart_reports_interrupted_without_taking_over_pids(tmp_path):
    (tmp_path / ".hexagraph").mkdir()
    (tmp_path / ".hexagraph/local-runtime.json").write_text(json.dumps({
        "status": "running", "error": "", "services": [{"name": "app"}], "logs": [],
    }))
    manager = LocalRunManager()
    state = manager.snapshot("project", tmp_path)
    assert state["status"] == "interrupted"
    assert not manager.sessions


async def test_cli_project_with_null_health_path_and_script_normalizes_to_non_web_blocker(managed):
    project = managed.create_project("Greet CLI")
    root = Path(project["directory"])
    (root / "src").mkdir(exist_ok=True)
    (root / "src/greet.py").write_text('def greet(name):\n    print(f"Hello, {name}!")\n', encoding="utf-8")
    # Exact payload shape observed from coder slot on pure Python CLI projects.
    managed.gateway.provider.push({
        "languages": ["python"],
        "summary": "纯 Python 命令行函数模块",
        "blockers": [],
        "config": {
            "version": 1,
            "services": [{
                "name": "application",
                "runtime": "python",
                "cwd": ".",
                "entry": "src/greet.py",
                "script": None,
                "port": 0,
                "health_path": None,
                "required_env": [],
                "startup_timeout": 60,
                "packages": [],
            }],
        },
    })
    await start(managed, project["id"])
    state = await wait_state(managed, project["id"], {"failed"})
    assert "模型环境规划失败" not in (state["error"] or "")
    assert state["analysis"]["source"] == "model"
    assert state["analysis"].get("config_digest") is None
    assert state["analysis"]["blockers"]
    assert not (root / "environment/run.json").exists()


async def test_non_node_service_with_null_script_still_prepares(managed):
    project, root = static_project(managed)
    managed.gateway.provider.push({
        "languages": ["HTML"],
        "summary": "静态页面",
        "blockers": [],
        "config": {
            "version": 1,
            "services": [{
                "name": "web",
                "runtime": "static",
                "cwd": ".",
                "entry": None,
                "script": None,
                "port": 0,
                "health_path": "/",
                "required_env": [],
                "startup_timeout": 60,
                "packages": [],
            }],
        },
    })
    await start(managed, project["id"], prepare_only=True)
    state = await wait_state(managed, project["id"], {"prepared", "failed"})
    assert state["status"] == "prepared", state

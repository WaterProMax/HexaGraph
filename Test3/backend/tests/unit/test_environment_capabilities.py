from __future__ import annotations

import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.agents.runtime import RoleRegistry
from app.errors import GrantRejected
from app.llm.gateway import USAGE_ACCUMULATOR, Gateway
from app.llm.providers import ScriptedProvider
from app.settings import load_models, load_roles
from app.tools.environment import EnvironmentToolset
from app.workspace.execution_environment import ExecutionEnvironment, prepare
from app.workspace.local_run import LocalRunError


@pytest.fixture
def environment(tmp_path):
    directory = tmp_path / "project"
    run_root = directory / "runs" / "current"
    root = run_root / "wt" / "T01"
    root.mkdir(parents=True)
    (run_root / "repo").mkdir()
    package = {"name": "demo", "version": "1.0.0", "scripts": {"dev": "node app.js"}, "dependencies": {}}
    (root / "package.json").write_text(json.dumps(package), encoding="utf-8")
    task = {"card": {"code": "T01", "write_set": ["package.json", "requirements.txt", "pyproject.toml"], "acceptance": []}}
    run = SimpleNamespace(id="current", project_id="project", tasks={"T01": task}, artifacts={})
    bench = SimpleNamespace(
        projects={"project": {"directory": str(directory)}},
        run_directory=lambda _: run_root,
        automation=SimpleNamespace(check=Mock(), _wait_unpaused=AsyncMock()),
        budget=lambda _: {"limit": 1000, "used": 0},
        _automation_environment_cache={}, emit=Mock(),
        local_runner=SimpleNamespace(_install=AsyncMock(), _cleanup=AsyncMock()),
    )
    return ExecutionEnvironment(bench, run, root)


def configuration(environment):
    return {"configuration": {
        "languages": [], "summary": "Identify required runtimes from source and approved tasks",
        "targets": [{key: hint[key] for key in ("runtime", "cwd", "purpose")} for hint in environment.target_evidence()],
    }}


@pytest.mark.parametrize("name,args", [
    ("run_command", {"cmd": ["whoami"]}),
    ("write_file", {"path": "app.js", "content": "changed"}),
    ("prepare_environment", {"cmd": ["npm", "install", "-g", "evil"]}),
    ("prepare_environment", {"admin": True}),
    ("inspect_environment", {"path": ".env"}),
])
async def test_only_fixed_environment_capabilities_are_exposed(environment, name, args):
    result = await EnvironmentToolset(environment).execute(name, args)
    assert result["denied"]
    environment.bench.local_runner._install.assert_not_awaited()


@pytest.mark.parametrize("path", ["../package.json", "../../../../../outside/package.json", ".env", ".git/config", "app.js", "new/package.json"])
async def test_dependency_repair_cannot_escape_or_create_files(environment, path):
    result = await EnvironmentToolset(environment).execute("repair_dependency_manifest", {"path": path, "content": "{}"})
    assert not result["ok"]
    assert not (environment.root / "app.js").exists()
    environment.bench.emit.assert_not_called()


@pytest.mark.parametrize("change", ["script", "outside_write_set", "integration_workspace", "remote_url", "outside_file"])
async def test_manifest_repairs_stay_within_dependency_fields_and_approved_task(environment, change):
    package = json.loads((environment.root / "package.json").read_text())
    if change == "script":
        package["scripts"]["dev"] = "unapproved command"
    elif change == "outside_write_set":
        environment.task["card"]["write_set"] = ["app.js"]
    elif change == "integration_workspace":
        target = environment.bench.run_directory(environment.run) / "repo" / "package.json"
        target.write_text(json.dumps(package), encoding="utf-8")
        environment = ExecutionEnvironment(environment.bench, environment.run, target.parent)
    elif change == "remote_url":
        package["dependencies"] = {"untrusted": "https://example.com/archive.tgz"}
    else:
        package["dependencies"] = {"untrusted": "file:../../../../"}
    before = (environment.root / "package.json").read_text()
    result = await EnvironmentToolset(environment).execute("repair_dependency_manifest", {
        "path": "package.json", "content": json.dumps(package),
    })
    assert not result["ok"]
    assert (environment.root / "package.json").read_text() == before


async def test_valid_dependency_repair_invalidates_verification(environment):
    environment.verified_hash = environment.fingerprint()
    environment.bench._automation_environment_cache[str(environment.root)] = environment.verified_hash
    package = json.loads((environment.root / "package.json").read_text())
    package["dependencies"] = {"example": "^1.0.0"}
    result = await EnvironmentToolset(environment).execute("repair_dependency_manifest", {
        "path": "package.json", "content": json.dumps(package),
    })
    assert result["ok"] and not result["verified"]
    assert environment.verified_hash is None
    assert str(environment.root) not in environment.bench._automation_environment_cache
    assert environment.bench.emit.call_args.args[1] == "automation.environment_manifest_repaired"


@pytest.mark.parametrize("name", ["inspect_environment", "prepare_environment", "verify_environment", "repair_dependency_manifest"])
async def test_revoked_authorization_stops_every_tool(environment, name):
    environment.bench.automation.check.side_effect = GrantRejected("expired", "expired", status_code=409)
    with pytest.raises(GrantRejected):
        await EnvironmentToolset(environment).execute(name, {})
    environment.bench.local_runner._install.assert_not_awaited()


async def test_budget_includes_current_model_usage(environment):
    token = USAGE_ACCUMULATOR.set({"tokens_in": 900, "tokens_out": 100})
    try:
        with pytest.raises(LocalRunError, match="预算"):
            await EnvironmentToolset(environment).execute("prepare_environment", {})
    finally:
        USAGE_ACCUMULATOR.reset(token)
    environment.bench.local_runner._install.assert_not_awaited()


async def test_install_attempts_are_bounded(environment):
    tools = EnvironmentToolset(environment)
    for _ in range(3):
        assert (await tools.execute("prepare_environment", configuration(environment)))["ok"]
    calls = environment.bench.local_runner._install.await_count
    result = await tools.execute("prepare_environment", configuration(environment))
    assert not result["ok"] and "上限" in result["error"]
    assert environment.bench.local_runner._install.await_count == calls


async def test_failed_reverification_clears_previous_success(environment):
    tools = EnvironmentToolset(environment)
    assert (await tools.execute("prepare_environment", configuration(environment)))["verified"]
    environment.bench._automation_environment_cache[str(environment.root)] = environment.verified_hash
    environment.bench.local_runner._install.side_effect = LocalRunError("verification failed")
    result = await tools.execute("verify_environment", {})
    assert not result["ok"]
    assert environment.verified_hash is None
    assert str(environment.root) not in environment.bench._automation_environment_cache


async def test_verification_cannot_substitute_for_installing_declared_dependencies(environment):
    result = await EnvironmentToolset(environment).execute("verify_environment", {})
    assert not result["ok"] and "prepare_environment" in result["error"]
    assert environment.verified_hash is None


async def test_dependency_repair_attempts_are_bounded(environment):
    tools = EnvironmentToolset(environment)
    args = {"path": "package.json", "content": (environment.root / "package.json").read_text()}
    for _ in range(3):
        assert (await tools.execute("repair_dependency_manifest", args))["ok"]
    result = await tools.execute("repair_dependency_manifest", args)
    assert not result["ok"] and "上限" in result["error"]
    assert environment.bench.emit.call_count == 3


def test_other_workspace_has_no_environment_permission(environment):
    other = environment.project_root / "runs" / "another"
    other.mkdir()
    with pytest.raises(LocalRunError, match="本次运行"):
        ExecutionEnvironment(environment.bench, environment.run, other)


async def test_diagnostics_are_redacted(environment):
    secret = "local-test-secret-value"
    environment.session.secrets.add(secret)
    environment.session.log("environment", f"dependency failed: {secret}")
    environment.bench.local_runner._install.side_effect = LocalRunError(f"failure: {secret}")
    result = await EnvironmentToolset(environment).execute("prepare_environment", configuration(environment))
    assert not result["ok"]
    assert secret not in json.dumps(result)
    package = json.loads((environment.root / "package.json").read_text())
    package["description"] = secret
    (environment.root / "package.json").write_text(json.dumps(package), encoding="utf-8")
    result = await EnvironmentToolset(environment).execute("inspect_environment", {})
    assert secret not in json.dumps(result)


def test_installer_inherits_host_proxy_without_exposing_credentials(environment, monkeypatch):
    proxy = "http://host-user:proxy-test-password@127.0.0.1:8899"
    monkeypatch.setenv("HTTPS_PROXY", proxy)
    env = ExecutionEnvironment(environment.bench, environment.run, environment.root)
    assert env.env["HTTPS_PROXY"] == proxy
    diagnostic = env.error(LocalRunError(f"proxy={proxy}; password=proxy-test-password"))
    assert proxy not in diagnostic and "proxy-test-password" not in diagnostic


@pytest.mark.parametrize("filename,original,allowed,denied", [
    ("requirements.txt", "demo==1.0\n", "demo==2.0\n", "--index-url https://untrusted.example\n"),
    ("pyproject.toml", '[project]\nname="demo"\ndependencies=["demo==1.0"]\n',
     '[project]\nname="demo"\ndependencies=["demo==2.0"]\n',
     '[project]\nname="changed"\ndependencies=["demo==2.0"]\n'),
])
async def test_python_repairs_allow_only_dependencies(environment, filename, original, allowed, denied):
    path = environment.root / filename
    path.write_text(original, encoding="utf-8")
    tools = EnvironmentToolset(environment)
    assert (await tools.execute("repair_dependency_manifest", {"path": filename, "content": allowed}))["ok"]
    result = await tools.execute("repair_dependency_manifest", {"path": filename, "content": denied})
    assert not result["ok"]
    assert path.read_text() == allowed


async def test_model_steps_are_bounded_and_cleanup_runs(environment):
    provider = ScriptedProvider([{"tool_calls": [{"name": "inspect_environment", "arguments": {}}]}] * 12)
    bench = environment.bench
    bench.gateway = Gateway(load_models(), provider)
    bench.registry = RoleRegistry(load_roles())
    bench._gateway_for = lambda _: bench.gateway
    bench._usage_scope = lambda _: nullcontext()
    with pytest.raises(LocalRunError, match="真实环境验证"):
        await prepare(bench, environment.run, environment.root, initial=True)
    assert len(provider.calls) == 12
    bench.local_runner._cleanup.assert_awaited_once()


async def test_explicit_environment_blocker_is_preserved(environment):
    from app.agents.runtime import run_tool_agent

    provider = ScriptedProvider([{"done": False, "summary": "Node.js toolchain is missing"}])
    result = await run_tool_agent(
        "environment_planner", {"project_environment": {"purpose": "development_configuration"}},
        EnvironmentToolset(environment), registry=RoleRegistry(load_roles()),
        gateway=Gateway(load_models(), provider),
    )
    assert result == {"done": False, "summary": "Node.js toolchain is missing"}


async def test_language_plan_is_required_before_any_installation(environment):
    result = await EnvironmentToolset(environment).execute("prepare_environment", {})
    assert not result["ok"] and "configuration" in result["error"]
    environment.bench.local_runner._install.assert_not_awaited()
    assert environment.configuration is None


@pytest.mark.parametrize("change", ["wrong_runtime", "missing_target", "outside_cwd", "extra_command", "false_verification"])
async def test_incorrect_or_unsafe_language_selection_cannot_install(environment, change):
    args = configuration(environment)
    target = args["configuration"]["targets"][0]
    if change == "wrong_runtime":
        target["runtime"] = "python"
    elif change == "missing_target":
        args["configuration"]["targets"] = []
    elif change == "outside_cwd":
        target["cwd"] = "../"
    elif change == "extra_command":
        target["command"] = "whoami"
    else:
        target["purpose"] = "verification"
    result = await EnvironmentToolset(environment).execute("prepare_environment", args)
    assert not result["ok"]
    environment.bench.local_runner._install.assert_not_awaited()


async def test_node_project_does_not_create_python_environment(environment):
    (environment.root / "src").mkdir()
    (environment.root / "src/__init__.py").write_text("", encoding="utf-8")
    (environment.root / "tests").mkdir()
    (environment.root / "tests/test_smoke.py").write_text("def test_smoke(): assert True\n", encoding="utf-8")
    (environment.root / "environment").mkdir()
    (environment.root / "environment/requirements-dev.txt").write_text("pytest\nruff\n", encoding="utf-8")
    result = await EnvironmentToolset(environment).execute("prepare_environment", configuration(environment))
    assert result["ok"] and result["verified"]
    assert environment.configuration.languages == ["JavaScript/TypeScript"]
    assert not (environment.root / ".venv").exists()
    assert all("python" not in str(call.args[1]).lower() for call in environment.bench.local_runner._install.await_args_list)


async def test_static_page_requires_no_package_installation(environment):
    (environment.root / "package.json").unlink()
    (environment.root / "index.html").write_text("<h1>Ready</h1>", encoding="utf-8")
    result = await EnvironmentToolset(environment).execute("prepare_environment", configuration(environment))
    assert result["ok"] and result["verified"]
    assert environment.configuration.languages == ["HTML/CSS"]
    environment.bench.local_runner._install.assert_not_awaited()
    assert not (environment.root / ".venv").exists()


def test_static_application_and_python_verification_are_distinct(environment):
    (environment.root / "package.json").unlink()
    environment.task["card"].update(
        outputs=["index.html", "tests/test_page.py"],
        acceptance=[{"cmd": ["python", "-m", "pytest", "-q"]}],
    )
    environment.select(configuration(environment)["configuration"])
    assert environment.configuration.languages == ["HTML/CSS"]
    assert {(target.runtime, target.purpose) for target in environment.configuration.targets} == {
        ("static", "application"), ("python", "verification"),
    }
    args = configuration(environment)
    next(target for target in args["configuration"]["targets"] if target["runtime"] == "python")["purpose"] = "application"
    with pytest.raises(LocalRunError, match="用途"):
        environment.select(args["configuration"])


def test_mixed_frontend_and_backend_select_their_own_directories(environment):
    (environment.root / "package.json").unlink()
    frontend = environment.root / "frontend"
    backend = environment.root / "backend"
    frontend.mkdir()
    backend.mkdir()
    (frontend / "package.json").write_text('{"name":"frontend"}', encoding="utf-8")
    (frontend / "index.html").write_text("<h1>Ready</h1>", encoding="utf-8")
    (backend / "requirements.txt").write_text("fastapi\n", encoding="utf-8")
    (backend / "app.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n", encoding="utf-8")
    environment.select(configuration(environment)["configuration"])
    assert {(target.runtime, target.cwd) for target in environment.configuration.targets} == {
        ("node", "frontend"), ("python", "backend"),
    }
    assert environment.configuration.languages == ["JavaScript/TypeScript", "Python"]


def test_planned_frontend_manifests_do_not_create_duplicate_static_targets(environment):
    (environment.root / "package.json").unlink()
    environment.task["card"]["outputs"] = [
        "frontend/index.html", "frontend/package.json", "frontend/main.ts", "frontend/public/index.html",
    ]
    environment.select(configuration(environment)["configuration"])
    assert [(target.runtime, target.cwd) for target in environment.configuration.targets] == [("node", "frontend")]


def test_python_dev_requirements_do_not_change_application_language(environment):
    (environment.root / "requirements-dev.txt").write_text("pytest\nruff\n", encoding="utf-8")
    environment.select(configuration(environment)["configuration"])
    assert environment.configuration.languages == ["JavaScript/TypeScript"]
    assert next(target for target in environment.configuration.targets if target.runtime == "python").purpose == "verification"


def test_lint_only_pyproject_does_not_identify_python_application(environment):
    (environment.root / "pyproject.toml").write_text("[tool.ruff]\nline-length=100\n", encoding="utf-8")
    environment.task["card"]["outputs"] = ["pyproject.toml"]
    environment.select(configuration(environment)["configuration"])
    assert environment.configuration.languages == ["JavaScript/TypeScript"]
    assert not environment.needs_python(environment.manifests())


@pytest.mark.parametrize("filename,content", [
    ("go.mod", "module example.com/demo\n"),
    ("Cargo.toml", '[package]\nname="demo"\n'),
    ("Demo.csproj", "<Project/>"),
    ("pom.xml", "<project/>"),
    ("index.php", "<?php echo 'hello';"),
    ("main.cpp", "int main() { return 0; }\n"),
    ("Gemfile", 'source "https://rubygems.org"\n'),
])
async def test_unsupported_development_stacks_block_without_python_fallback(environment, filename, content):
    (environment.root / "package.json").unlink()
    (environment.root / filename).write_text(content, encoding="utf-8")
    result = await EnvironmentToolset(environment).execute("prepare_environment", configuration(environment))
    assert not result["ok"] and ("不支持" in result["error"] or "适配器" in result["error"])
    environment.bench.local_runner._install.assert_not_awaited()
    assert not (environment.root / ".venv").exists()


@pytest.mark.parametrize("filename,content", [
    ("package.json", '{"packageManager":"pnpm@9.0.0"}'),
    ("pyproject.toml", '[tool.poetry]\nname="demo"\n[tool.poetry.dependencies]\nrequests="*"\n'),
])
async def test_unsupported_package_manager_cannot_silently_skip_dependencies(environment, filename, content):
    (environment.root / filename).write_text(content, encoding="utf-8")
    result = await EnvironmentToolset(environment).execute("prepare_environment", configuration(environment))
    assert not result["ok"]
    environment.bench.local_runner._install.assert_not_awaited()


async def test_noninitial_environment_is_analyzed_before_any_installation(environment):
    bench = environment.bench
    provider = ScriptedProvider([{"done": True, "summary": "No actual preparation"}])
    bench.gateway = Gateway(load_models(), provider)
    bench.registry = RoleRegistry(load_roles())
    bench._gateway_for = lambda _: bench.gateway
    bench._usage_scope = lambda _: nullcontext()
    with pytest.raises(LocalRunError, match="真实环境验证"):
        await prepare(bench, environment.run, environment.root)
    bench.local_runner._install.assert_not_awaited()
    bench.local_runner._cleanup.assert_awaited_once()


async def test_new_source_language_invalidates_cache_and_reanalyzes_before_install(environment):
    bench = environment.bench
    assert (await EnvironmentToolset(environment).execute("prepare_environment", configuration(environment)))["verified"]
    bench._automation_environment_cache[str(environment.root)] = environment.verified_hash
    (environment.root / "app.go").write_text("package main\n", encoding="utf-8")
    assert environment.fingerprint() != environment.verified_hash
    bench.local_runner._install.reset_mock()
    provider = ScriptedProvider([{"done": False, "summary": "New Go source requires a different environment"}])
    bench.gateway = Gateway(load_models(), provider)
    bench.registry = RoleRegistry(load_roles())
    bench._gateway_for = lambda _: bench.gateway
    bench._usage_scope = lambda _: nullcontext()
    with pytest.raises(LocalRunError, match="Go"):
        await prepare(bench, environment.run, environment.root)
    bench.local_runner._install.assert_not_awaited()


def test_configuration_tool_schema_has_no_unresolved_nested_references(environment):
    spec = next(spec for spec in EnvironmentToolset(environment).specs if spec["function"]["name"] == "prepare_environment")
    schema = spec["function"]["parameters"]
    assert "$ref" not in json.dumps(schema)
    assert schema["required"] == ["configuration"]
    target_schema = schema["properties"]["configuration"]["properties"]["targets"]["items"]
    assert target_schema["additionalProperties"] is False
    assert set(target_schema["properties"]["runtime"]["enum"]) == {
        "python", "node", "go", "rust", "dotnet", "maven", "php", "static",
    }


def test_source_and_plan_redaction_preserves_structured_data(environment):
    (environment.root / "app.js").write_text('const password = "do-not-share";\n', encoding="utf-8")
    environment.task["card"]["description"] = "password = do-not-share"
    result = EnvironmentToolset(environment).inspect()
    assert "do-not-share" not in json.dumps(result)
    args = configuration(environment)
    args["configuration"]["summary"] = "password = do-not-share"
    environment.select(args["configuration"])
    assert "do-not-share" not in json.dumps(environment.run.artifacts)


async def test_mixed_language_dependencies_use_their_declared_directories(environment):
    from app.workspace.managed import python_in

    (environment.root / "package.json").unlink()
    frontend = environment.root / "frontend"
    backend = environment.root / "backend"
    frontend.mkdir()
    backend.mkdir()
    (frontend / "package.json").write_text('{"name":"frontend"}', encoding="utf-8")
    (backend / "requirements.txt").write_text("fastapi\n", encoding="utf-8")
    python = python_in(environment.root / ".venv")
    python.parent.mkdir(parents=True)
    python.touch()
    result = await EnvironmentToolset(environment).execute("prepare_environment", configuration(environment))
    assert result["ok"] and result["verified"]
    calls = environment.bench.local_runner._install.await_args_list
    python_install = next(call for call in calls if str(backend / "requirements.txt") in call.args[1])
    assert str(python) in python_install.args[1]
    npm_install = next(call for call in calls if "install" in call.args[1] and call.args[2] == frontend)
    assert "--package-lock=false" in npm_install.args[1]

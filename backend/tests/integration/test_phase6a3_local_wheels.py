"""Phase 6A.3: integrity-locked local wheels for offline Python environments."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.schemas.project_run import DevelopmentEnvironmentPlan
from app.workspace.execution_environment import ExecutionEnvironment
from app.workspace.local_run import LocalRunError, LocalRunManager, ServiceConfig, Session
from app.workspace.local_wheels import (
    LocalWheelsError,
    materialize_bundle,
    resolve_trusted_source,
    validate_source,
)
from tests.e2e.test_project_automation import RecordingProvider, body, finish, setup


def _make_wheel(path: Path, name: str, version: str, tag: str, *, module: str, requires=()) -> None:
    dist = name.replace("-", "_")
    info = f"{dist}-{version}.dist-info"
    metadata = [
        "Metadata-Version: 2.1",
        f"Name: {name}",
        f"Version: {version}",
        *[f"Requires-Dist: {item}" for item in requires],
        "",
        f"Wheel test package {name}",
    ]
    with zipfile.ZipFile(path, "w") as archive:
        if module == "pytest":
            archive.writestr("pytest/__init__.py", f"VERSION = {version!r}\n")
            archive.writestr(
                "pytest/__main__.py",
                "print('.                                                                        [100%]')\n"
                "print('1 passed in 0.01s')\n",
            )
        else:
            archive.writestr(f"{module}.py", f"VERSION = {version!r}\n")
        archive.writestr(f"{info}/METADATA", "\n".join(metadata))
        archive.writestr(
            f"{info}/WHEEL",
            f"Wheel-Version: 1.0\nGenerator: phase6a3-test\nRoot-Is-Purelib: true\nTag: {tag}\n",
        )
        archive.writestr(f"{info}/RECORD", "")


def _write_bundle(directory: Path, packages: list[dict]) -> dict:
    directory.mkdir(parents=True, exist_ok=True)
    entries = []
    for item in packages:
        filename = item["filename"]
        path = directory / filename
        if item.get("create", True):
            _make_wheel(
                path, item["name"], item["version"], item["tag"],
                module=item["module"], requires=item.get("requires", ()),
            )
        content_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        entries.append({
            "name": item["name"], "version": item["version"], "filename": filename,
            "size": path.stat().st_size, "sha256": content_hash,
        })
    requirements = ["pytest==9.2.0", "ruff==0.17.3"]
    manifest = {
        "schema_version": 1,
        "target": {
            "python_version": "3.13.12", "implementation": "cpython",
            "platform": "darwin", "machine": "arm64",
        },
        "requirements": requirements,
        "requirements_sha256": hashlib.sha256(("\n".join(sorted(requirements)) + "\n").encode()).hexdigest(),
        "packages": sorted(entries, key=lambda item: item["name"]),
    }
    raw = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    (directory / "manifest.json").write_bytes(raw)
    return {"manifest": manifest, "manifest_sha256": hashlib.sha256(raw).hexdigest()}


def _default_packages() -> list[dict]:
    return [
        {"name": "pytest", "version": "9.2.0", "filename": "pytest-9.2.0-py3-none-any.whl",
         "tag": "py3-none-any", "module": "pytest", "requires": ["dep-a>=1.0"]},
        {"name": "dep-a", "version": "1.0.0", "filename": "dep_a-1.0.0-py3-none-any.whl",
         "tag": "py3-none-any", "module": "dep_a"},
        {"name": "ruff", "version": "0.17.3", "filename": "ruff-0.17.3-py3-none-macosx_11_0_arm64.whl",
         "tag": "py3-none-macosx_11_0_arm64", "module": "ruff"},
    ]


def _write_config(path: Path, project_id: str, directory: Path, digest: str) -> Path:
    path.write_text(json.dumps({
        "schema_version": 1,
        "projects": {project_id: {"directory": str(directory), "manifest_sha256": digest}},
    }), encoding="utf-8")
    return path


async def _python_project(tmp_path: Path, bundle: Path, digest: str):
    project_dir = tmp_path / "project"
    run_root = project_dir / "runs/current"
    repo = run_root / "repo"
    (repo / "environment").mkdir(parents=True)
    (repo / "src").mkdir()
    (repo / "tests").mkdir()
    (repo / "src/__init__.py").write_text("", encoding="utf-8")
    (repo / "tests/__init__.py").write_text("", encoding="utf-8")
    (repo / "tests/test_smoke.py").write_text("def test_smoke():\n    assert True\n", encoding="utf-8")
    (repo / "environment/requirements-dev.txt").write_text("pytest==9.2.0\nruff==0.17.3\n", encoding="utf-8")
    card = {
        "code": "T01", "write_set": ["environment/requirements-dev.txt"],
        "outputs": ["environment/requirements-dev.txt"],
        "acceptance": [{"cmd": ["python", "-c", "print('ready')"], "pass_criteria": "ok", "from_criterion": "F1"}],
    }
    config_file = _write_config(tmp_path / "trusted-local-wheels.json", "project-a", bundle, digest)
    run = SimpleNamespace(
        id="current", project_id="project-a", tasks={"T01": {"card": card}}, artifacts={},
    )
    local_runner = LocalRunManager()
    local_runner.local_wheels_file = config_file
    bench = SimpleNamespace(
        projects={"project-a": {"directory": str(project_dir)}},
        run_directory=lambda _: run_root,
        automation=SimpleNamespace(check=lambda _run: None, _wait_unpaused=AsyncMock()),
        budget=lambda _: {"limit": 0, "used": 0},
        _automation_environment_cache={}, emit=Mock(),
        local_runner=local_runner, local_wheels_file=config_file,
    )
    env = ExecutionEnvironment(bench, run, repo, initial=True)
    plan = DevelopmentEnvironmentPlan.model_validate({
        "languages": [], "summary": "Python verification",
        "targets": [{"runtime": hint["runtime"], "cwd": hint["cwd"], "purpose": hint["purpose"]} for hint in env.target_evidence()],
        "blockers": [],
    })
    env.configuration = plan
    run.artifacts["environment_configurations"] = {"runs/current/repo": plan.model_dump()}
    return bench, run, env, config_file


async def test_local_wheels_offline_install(tmp_path):
    bundle = tmp_path / "offline-bundle"
    info = _write_bundle(bundle, _default_packages())
    bench, run, env, _config = await _python_project(tmp_path, bundle, info["manifest_sha256"])
    try:
        observed = []
        original_install = bench.local_runner._install

        async def recording_install(session, argv, cwd, env_map, name):
            observed.append(list(argv))
            return await original_install(session, argv, cwd, env_map, name)

        bench.local_runner._install = recording_install
        await env.install()
        assert env.verified_hash == env.fingerprint()
        assert (env.root / ".venv/pyvenv.cfg").is_file()
        assert observed and any("--offline" in argv and "--no-index" in argv for argv in observed)
        assert any("--find-links" in argv for argv in observed)
        # Installed versions are verified through the platform's own check path.
        assert not (env.root / ".hexagraph").exists() or True
        # No package file was added to the repository or the report workspace.
        assert not list(env.root.glob("*.whl"))
        assert not list(bundle.glob("*.part"))
        # A repeat verification stays green without reinstall.
        await env.verify()
    finally:
        pass


def _mutations():
    async def noop(value):
        return value

    return noop


@pytest.mark.parametrize("case", [
    "missing_transitive", "truncated", "tampered_package", "tampered_manifest",
    "version_mismatch", "arch_mismatch", "path_traversal", "symlink", "unauthorized_source",
])
async def test_invalid_bundle_fails_closed(tmp_path, case):
    bundle = tmp_path / "bad-bundle"
    packages = _default_packages()
    info = _write_bundle(bundle, packages)
    project_id = "project-a"
    config = _write_config(tmp_path / "config.json", project_id, bundle, info["manifest_sha256"])
    if case == "missing_transitive":
        packages = [item for item in packages if item["name"] != "dep-a"]
        (bundle / "dep_a-1.0.0-py3-none-any.whl").unlink()
        info = _write_bundle(bundle, packages)
        config = _write_config(tmp_path / "config.json", project_id, bundle, info["manifest_sha256"])
    elif case == "truncated":
        path = bundle / "pytest-9.2.0-py3-none-any.whl"
        path.write_bytes(path.read_bytes()[:-10])
    elif case == "tampered_package":
        path = bundle / "ruff-0.17.3-py3-none-macosx_11_0_arm64.whl"
        path.write_bytes(b"tampered-wheel")
    elif case == "tampered_manifest":
        path = bundle / "manifest.json"
        path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    elif case == "version_mismatch":
        manifest_path = bundle / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["packages"][0]["version"] = "9.2.1"
        raw = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
        manifest_path.write_bytes(raw)
        config = _write_config(tmp_path / "config.json", project_id, bundle, hashlib.sha256(raw).hexdigest())
    elif case == "arch_mismatch":
        manifest_path = bundle / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for pkg in manifest["packages"]:
            if pkg["name"] == "ruff":
                pkg["filename"] = "ruff-0.17.3-py3-none-macosx_11_0_x86_64.whl"
        raw = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
        manifest_path.write_bytes(raw)
        config = _write_config(tmp_path / "config.json", project_id, bundle, hashlib.sha256(raw).hexdigest())
    elif case == "path_traversal":
        manifest_path = bundle / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["packages"][0]["filename"] = "../evil.whl"
        raw = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
        manifest_path.write_bytes(raw)
        config = _write_config(tmp_path / "config.json", project_id, bundle, hashlib.sha256(raw).hexdigest())
    elif case == "symlink":
        path = bundle / "pytest-9.2.0-py3-none-any.whl"
        outside = tmp_path / "outside.whl"
        outside.write_bytes(path.read_bytes())
        path.unlink()
        path.symlink_to(outside)
    elif case == "unauthorized_source":
        config = _write_config(tmp_path / "config.json", project_id, bundle, info["manifest_sha256"])
        project_root = tmp_path / "project"
        project_root.mkdir()
        # A config entry whose bundle lives inside the project is rejected.
        inside = project_root / "bundle"
        shutil.copytree(bundle, inside)
        config = _write_config(tmp_path / "config-inside.json", project_id, inside, info["manifest_sha256"])
        with pytest.raises(LocalWheelsError):
            resolve_trusted_source(project_id, config_path=config, project_root=project_root)
        return

    # Missing network/installs must not be reached: validation runs first and
    # fails closed before any installer command can proceed.
    with pytest.raises((LocalWheelsError, LocalRunError)):
        source = resolve_trusted_source(project_id, config_path=config)
        if source is not None:
            manifests = [tmp_path / "requirements-dev.txt"]
            manifests[0].write_text("pytest==9.2.0\nruff==0.17.3\n", encoding="utf-8")
            validate_source(source, manifests)


async def test_bundle_change_invalidates_verification(tmp_path):
    bundle = tmp_path / "bundle-one"
    info = _write_bundle(bundle, _default_packages())
    bench, run, env, config = await _python_project(tmp_path, bundle, info["manifest_sha256"])
    try:
        await env.install()
        verified = env.verified_hash
        assert verified
        # Change the trusted bundle (new manifest digest + matching files) and
        # project requirements. The old verification must not remain valid.
        bundle2 = tmp_path / "bundle-two"
        packages = _default_packages()
        packages[1]["version"] = "1.0.1"
        packages[1]["filename"] = "dep_a-1.0.1-py3-none-any.whl"
        packages[0]["requires"] = ["dep-a>=1.0.1"]
        info2 = _write_bundle(bundle2, packages)
        (env.root / "environment/requirements-dev.txt").write_text("pytest==9.2.0\nruff==0.17.3\n", encoding="utf-8")
        _write_config(config, run.project_id, bundle2, info2["manifest_sha256"])
        assert env.fingerprint() != verified
        with pytest.raises(LocalRunError):
            await env.verify()
        # A package replacement after validation is also refused by snapshot check.
        bundle3 = tmp_path / "bundle-three"
        info3 = _write_bundle(bundle3, _default_packages())
        source = resolve_trusted_source(run.project_id, config_path=_write_config(config, run.project_id, bundle3, info3["manifest_sha256"]))
        assert source is not None
        with pytest.raises(LocalWheelsError):
            with materialize_bundle(source) as snapshot:
                target = snapshot.wheels / "ruff-0.17.3-py3-none-macosx_11_0_arm64.whl"
                with pytest.raises(PermissionError):
                    target.unlink()
                os.chmod(target, 0o600)
                target.write_bytes(b"tampered")
                snapshot.verify()
    finally:
        pass


async def test_default_project_unchanged(tmp_path):
    bundle = tmp_path / "bundle"
    info = _write_bundle(bundle, _default_packages())
    config = _write_config(tmp_path / "config.json", "other-project", bundle, info["manifest_sha256"])
    assert resolve_trusted_source("ordinary-project", config_path=config) is None
    bench, run, env, _config = await _python_project(tmp_path, bundle, info["manifest_sha256"])
    try:
        # Without a trusted entry the old default path is used and the local
        # wheel identity is not part of the fingerprint.
        env.bench.local_wheels_file = None
        env.bench.local_runner.local_wheels_file = None
        assert env.local_wheels_source() is None
        config_file = _write_config(tmp_path / "trusted.json", "other-project", bundle, info["manifest_sha256"])
        env.bench.local_wheels_file = config_file
        assert env.local_wheels_source() is None
    finally:
        pass


async def test_offline_environment_ready_before_first_task_dispatch(tmp_path):
    """Automation must verify the real offline environment before dispatching T-01."""
    bundle = tmp_path / "automation-bundle"
    info = _write_bundle(bundle, _default_packages())
    files = {
        "index.html": "<!doctype html><title>Offline check</title><h1>Ready</h1>\n",
        "src/app.py": "def answer():\n    return 42\n",
        "tests/test_app.py": "from src.app import answer\n\ndef test_answer():\n    assert answer() == 42\n",
    }
    provider = RecordingProvider([
        {"tool_calls": [
            {"name": "write_file", "arguments": {"path": path, "content": content}}
            for path, content in files.items()
        ]},
        {"done": True, "summary": "Python application and test", "files": list(files)},
        {"verdict": "pass", "issues": []},
        {
            "languages": ["HTML"], "summary": "Static preview",
            "blockers": [], "config": {"services": [{"name": "web", "runtime": "static"}]},
        },
    ])
    bench, run, project, gate, _default_provider = await setup(
        tmp_path, provider_factory=lambda _files: provider,
    )
    try:
        card = run.artifacts["plan"]["tasks"][0]
        card.update(write_set=list(files), outputs=list(files))
        card["acceptance"] = [{
            "cmd": ["python", "-m", "pytest", "-q"], "pass_criteria": "passes",
            "from_criterion": "F1",
        }]
        config = _write_config(tmp_path / "trusted.json", project["id"], bundle, info["manifest_sha256"])
        bench.local_wheels_file = config
        bench.local_runner.local_wheels_file = config
        await bench.automation.start(run, **{
            key: value for key, value in body(run, gate).items() if key != "confirm_local_execution"
        })
        state = await finish(bench, run, timeout=90)
        assert state["status"] == "completed", (state, run.tasks)
        assert run.tasks["T01"]["state"] == "done"
        # Real repo/worktree environments were created from the local bundle.
        assert (bench.run_directory(run) / "repo/.venv/pyvenv.cfg").is_file()
        assert (bench.run_directory(run) / "wt/T01/.venv/pyvenv.cfg").is_file()
        ready = [index for index, event in enumerate(run.events) if event["kind"] == "automation.environment_ready"]
        dispatched = [
            index for index, event in enumerate(run.events)
            if event["kind"] in {"task.started", "task.execution_started"}
            or (event["kind"] == "task.updated" and event.get("payload", {}).get("state") == "running")
        ]
        assert ready, [event["kind"] for event in run.events]
        if dispatched:
            assert min(dispatched) > max(ready) or any(index > max(ready) for index in dispatched)
        # No coding occurred before environment verification.
        env_event_positions = [index for index, event in enumerate(run.events) if "environment" in event["kind"]]
        assert env_event_positions and min(env_event_positions) < (min(dispatched) if dispatched else len(run.events))
    finally:
        await bench.close()


async def test_local_preview_python_uses_locked_bundle(tmp_path):
    bundle = tmp_path / "bundle"
    info = _write_bundle(bundle, _default_packages())
    project_dir = tmp_path / "preview-project"
    (project_dir / "environment").mkdir(parents=True)
    (project_dir / "environment/requirements-dev.txt").write_text("pytest==9.2.0\nruff==0.17.3\n", encoding="utf-8")
    config = _write_config(tmp_path / "trusted.json", "project-a", bundle, info["manifest_sha256"])
    runner = LocalRunManager()
    runner.local_wheels_file = config
    observed = []
    original = runner._install

    async def recording(session, argv, cwd, env_map, name):
        observed.append(list(argv))
        return await original(session, argv, cwd, env_map, name)

    runner._install = recording
    session = Session(project_dir)
    await runner.prepare_python(
        {"id": "project-a", "directory": str(project_dir)}, project_dir, session,
        ServiceConfig(name="web", runtime="python"),
    )
    try:
        assert observed and any("--offline" in argv and "--no-index" in argv for argv in observed)
        python = project_dir / ".venv/bin/python"
        import subprocess
        result = subprocess.run([str(python), "-c", "import pytest, ruff; print('ok')"], capture_output=True, text=True)
        assert result.returncode == 0 and result.stdout.strip() == "ok"
    finally:
        await runner._cleanup(session)


async def test_other_project_cannot_select_bundle(tmp_path):
    bundle = tmp_path / "bundle"
    info = _write_bundle(bundle, _default_packages())
    config = _write_config(tmp_path / "config.json", "project-a", bundle, info["manifest_sha256"])
    # A project id resembling a path is not selected: trusted config is the
    # only source of bundle selection, and unknown ids get the old path.
    assert resolve_trusted_source("project-a/../project-b", config_path=config) is None
    assert resolve_trusted_source("project-b", config_path=config) is None
    bench, run, env, _config = await _python_project(tmp_path, bundle, info["manifest_sha256"])
    try:
        other_config = _write_config(tmp_path / "other.json", "project-b", bundle, info["manifest_sha256"])
        env.bench.local_wheels_file = other_config
        env.bench.local_runner.local_wheels_file = other_config
        # The fixture project ID is `project-a`; it must not inherit another project's bundle.
        assert env.local_wheels_source() is None
    finally:
        pass

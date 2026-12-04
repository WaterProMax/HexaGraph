from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.tools.command_policy import classify


def _workspace(tmp_path: Path) -> Path:
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"build": "echo ok", "test": "echo t"}}),
        encoding="utf-8",
    )
    (tmp_path / "server.js").write_text("", encoding="utf-8")
    (tmp_path / "src").mkdir()
    return tmp_path


@pytest.mark.parametrize(
    ("argv", "tier"),
    [
        (["pytest", "-q"], "A"),
        (["python", "-m", "pytest"], "A"),
        (["ruff", "check", "app"], "A"),
        (["npm", "test"], "A"),
        (["npm", "run", "build"], "A"),
        (["npm", "run", "nope"], "C"),
        (["npm", "install"], "B"),
        (["npm", "ci"], "B"),
        (["npm", "install", "left-pad"], "B"),
        (["npm", "install", "github:evil/pkg"], "B"),
        (["npm", "exec", "--", "sh", "-c", "id"], "C"),
        (["npm", "config", "set", "script-shell", "/bin/sh"], "C"),
        (["npx", "some-remote-package"], "B"),
        (["npx", "--no-install", "jest"], "B"),
        (["node", "--test"], "A"),
        (["node", "--check", "server.js"], "A"),
        (["node", "server.js"], "B"),
        (["node", "-e", "require('child_process').execSync('id')"], "C"),
        (["node", "--eval=1"], "C"),
        (["node", "-p", "1"], "C"),
        (["grep", "-rn", "TODO", "src"], "A"),
        (["test", "-f", "server.js"], "A"),
        (["grep", "-r", "KEY", "/Users"], "C"),
        (["grep", "-r", "x", ".."], "C"),
        (["test", "-f", "/etc/passwd"], "C"),
        (["python", "-c", "print(1)"], "C"),
        (["pip", "install", "x"], "C"),
        (["bash", "-c", "ls"], "C"),
        (["curl", "x"], "C"),
        (["npm run build && curl x"], "C"),
        ([], "C"),
    ],
)
def test_classify_tiers(tmp_path: Path, argv: list[str], tier: str) -> None:
    result = classify(argv, workspace=_workspace(tmp_path))
    assert result.tier == tier


def test_npx_no_install_local_bin_is_a(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    binary = root / "node_modules" / ".bin"
    binary.mkdir(parents=True)
    (binary / "jest").write_text("", encoding="utf-8")
    assert classify(["npx", "--no-install", "jest"], workspace=root).tier == "A"


def test_npm_install_summary_asks_for_confirmation(tmp_path: Path) -> None:
    result = classify(["npm", "install"], workspace=_workspace(tmp_path))
    assert result.tier == "B"
    assert result.summary == "安装项目依赖(可能联网并执行安装脚本)"


def test_node_script_summary(tmp_path: Path) -> None:
    result = classify(["node", "server.js"], workspace=_workspace(tmp_path))
    assert result.summary == "运行项目脚本"


def test_pytest_and_ruff_paths_stay_inside_workspace(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    outside = tmp_path.parent / "outside-tree"
    assert classify(["pytest", "src"], workspace=root).tier == "A"
    assert classify(["pytest", str(outside)], workspace=root).tier == "C"
    assert classify(["pytest", ".."], workspace=root).tier == "C"
    assert classify(["pytest", "--rootdir=/tmp"], workspace=root).tier == "C"
    assert classify(["python", "-m", "pytest", str(outside)], workspace=root).tier == "C"
    assert classify(["ruff", "check", "--fix"], workspace=root).tier == "A"
    assert classify(["ruff", "check", "--fix", "src"], workspace=root).tier == "A"
    assert classify(["ruff", "check", "--fix", str(outside)], workspace=root).tier == "C"
    assert classify(["python", "-m", "ruff", "check", "--fix", "/tmp"], workspace=root).tier == "C"
    assert classify(["python", "-m", "ruff"], workspace=root).tier == "C"
    assert classify(["python", "-m", "ruff", "format", "/tmp"], workspace=root).tier == "C"


def test_pytest_nonpath_values_are_not_drive_letters(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    cases = [
        ["pytest", "-p", "no:cacheprovider", "src"],
        ["pytest", "-pno:cacheprovider", "src"],
        ["pytest", "--cov-report=term:skip-covered", "src"],
        ["pytest", "-W", "error::DeprecationWarning", "src"],
        ["pytest", "-Werror::DeprecationWarning", "src"],
        ["python", "-m", "pytest", "-p", "no:cacheprovider", "src"],
        ["pytest", "-c", "src/pytest.ini", "src"],
        ["pytest", "-csrc/pytest.ini", "src"],
    ]
    for argv in cases:
        assert classify(argv, workspace=root).tier == "A", argv


def test_attached_pytest_config_outside_workspace_is_denied(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    assert classify(["pytest", "-c/tmp/cfgtest/outside/pytest.ini", "src"], workspace=root).tier == "C"
    assert classify(["pytest", "-c", "/tmp/cfgtest/outside/pytest.ini", "src"], workspace=root).tier == "C"
    assert classify(["pytest", "-c=/tmp/cfgtest/outside/pytest.ini", "/tmp/cfgtest/proj"], workspace=root).tier == "C"
    assert classify(["ruff", "check", "--config=/tmp/ruff.toml", "src"], workspace=root).tier == "C"
    assert classify(["ruff", "check", "--config", "ruff.toml"], workspace=root).tier == "A"


def test_node_test_files_stay_inside_workspace(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    assert classify(["node", "--test", "server.js"], workspace=root).tier == "A"
    assert classify(["node", "--test", "../evil.js"], workspace=root).tier == "C"
    assert classify(["node", "--test", "/tmp/evil.js"], workspace=root).tier == "C"
    assert classify(["node", "--test", "--test-reporter-destination=/tmp/out"], workspace=root).tier == "C"


def test_policy_module_does_not_import_services_or_api() -> None:
    source = Path(__import__("app.tools.command_policy", fromlist=["classify"]).__file__).read_text(encoding="utf-8")
    assert "app.services" not in source
    assert "app.api" not in source

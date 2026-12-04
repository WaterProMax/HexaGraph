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


def test_policy_module_does_not_import_services_or_api() -> None:
    source = Path(__import__("app.tools.command_policy", fromlist=["classify"]).__file__).read_text(encoding="utf-8")
    assert "app.services" not in source
    assert "app.api" not in source

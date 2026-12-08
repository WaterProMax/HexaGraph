"""Mechanical stand-ins for rules that used to live only in AGENTS.md / specs.

Numeric limits, banned frameworks, SQLite PRAGMAs, and task-state writes are
checked here so those facts do not need to occupy the agent context window.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from sqlalchemy import text

from app.settings import ROOT, load_limits
from app.storage.db import make_engine, sqlite_url

APP_ROOT = Path(__file__).resolve().parents[2] / "app"
BACKEND_ROOT = Path(__file__).resolve().parents[2]
TEST3_ROOT = ROOT
REPO_ROOT = TEST3_ROOT.parent

BANNED_FRAMEWORKS = ("langgraph", "autogen", "pyautogen", "crewai")
STATE_ASSIGN = re.compile(r"""task\s*\[\s*['\"]state['\"]\s*\]\s*=(?!=)""")
TASK_ROW_STATE_ASSIGN = re.compile(r"""\btask\.state\s*=(?!=)""")
CREATE_ENGINE = re.compile(r"\bcreate_async_engine\s*\(")


def _iter_py(root: Path) -> list[Path]:
    return [path for path in root.rglob("*.py") if path.is_file()]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_limits_yaml_is_the_default_source() -> None:
    limits = load_limits()
    assert limits["orchestrator"]["concurrency"] == 6
    assert limits["orchestrator"]["max_repair_rounds"] == 6
    assert limits["orchestrator"]["tokens_per_point"] == 1_500_000
    assert limits["acceptance"]["p1_pass_ratio"] == 0.9


def test_banned_agent_frameworks_are_not_dependencies() -> None:
    blobs = [
        _read(BACKEND_ROOT / "pyproject.toml"),
        _read(TEST3_ROOT / "frontend" / "package.json"),
    ]
    lock = BACKEND_ROOT / "uv.lock"
    if lock.exists():
        blobs.append(_read(lock))
    npm_lock = TEST3_ROOT / "frontend" / "package-lock.json"
    if npm_lock.exists():
        blobs.append(_read(npm_lock))
    haystack = "\n".join(blobs).lower()
    for name in BANNED_FRAMEWORKS:
        assert name not in haystack, f"{name} must not appear in installable dependencies"


def test_root_readme_does_not_claim_langgraph_implementation() -> None:
    text = _read(REPO_ROOT / "README.md").lower()
    assert "powered by langgraph" not in text
    assert "powered by autogen" not in text


def test_create_async_engine_only_lives_in_make_engine() -> None:
    offenders: list[str] = []
    for path in _iter_py(APP_ROOT):
        tree = ast.parse(_read(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = ""
            if isinstance(func, ast.Name):
                name = func.id
            elif isinstance(func, ast.Attribute):
                name = func.attr
            if name == "create_async_engine" and path.name != "db.py":
                offenders.append(str(path.relative_to(APP_ROOT)))
    assert offenders == []


def test_make_engine_source_sets_sqlite_pragmas() -> None:
    src = _read(APP_ROOT / "storage" / "db.py")
    assert "PRAGMA foreign_keys=ON" in src
    assert "PRAGMA journal_mode=WAL" in src


@pytest.mark.asyncio
async def test_sqlite_connections_enable_foreign_keys_and_wal(tmp_path: Path) -> None:
    engine = make_engine(sqlite_url(tmp_path / "invariants.db"))
    try:
        async with engine.connect() as conn:
            foreign_keys = await conn.scalar(text("PRAGMA foreign_keys"))
            journal = await conn.scalar(text("PRAGMA journal_mode"))
        assert int(foreign_keys or 0) == 1
        assert str(journal).lower() == "wal"
    finally:
        await engine.dispose()


def test_app_code_does_not_assign_task_state_outside_transition() -> None:
    allowed = {Path("orchestrator/transition.py")}
    offenders: list[str] = []
    for path in _iter_py(APP_ROOT):
        rel = path.relative_to(APP_ROOT)
        if rel in allowed:
            continue
        src = _read(path)
        if STATE_ASSIGN.search(src) or TASK_ROW_STATE_ASSIGN.search(src):
            offenders.append(str(rel))
    assert offenders == []


def test_tracked_instruction_files_are_the_known_set() -> None:
    """Fail if a new always-on agent instruction file appears without a test update."""
    names = ("AGENTS.md", "CLAUDE.md", "GEMINI.md", "CURSOR.md", ".cursorrules", "SKILL.md")
    search_roots = (
        REPO_ROOT,
        TEST3_ROOT,
        TEST3_ROOT / "frontend",
        TEST3_ROOT / "backend",
        TEST3_ROOT / "docs",
    )
    found = {
        path.relative_to(REPO_ROOT).as_posix()
        for root in search_roots
        if root.exists()
        for name in names
        for path in [root / name]
        if path.is_file()
    }
    assert found == {"Test3/AGENTS.md"}


def test_command_prompts_forbid_install_and_eval() -> None:
    sentence = "不要使用 npx、npm install、node -e；只用 npm test、npm run <package.json 里已有脚本>、node --test"
    paths = [
        TEST3_ROOT / "prompts" / "execute" / "coder.md",
        TEST3_ROOT / "prompts" / "execute" / "tester.md",
        TEST3_ROOT / "prompts" / "tasks" / "decomposer.md",
        TEST3_ROOT / "prompts" / "discussion_p4" / "leader_tasks.md",
        TEST3_ROOT / "prompts" / "discussion_p4" / "leader_package_tasks.md",
    ]
    for path in paths:
        assert sentence in _read(path), path.name


def test_execute_prompts_warn_when_upstream_was_skipped() -> None:
    sentence = "dependency_outputs 里 note 字段说明上游被跳过时，不要假设其产出存在"
    for name in ("coder.md", "tester.md"):
        assert sentence in _read(TEST3_ROOT / "prompts" / "execute" / name)


def test_agents_md_stays_minimal_and_does_not_restate_enforced_rules() -> None:
    text = _read(TEST3_ROOT / "AGENTS.md")
    assert len(text.encode("utf-8")) <= 400
    lowered = text.lower()
    for banned in (
        "design.md",
        "architecture.md",
        "implementationplan.md",
        "langgraph",
        "150 万",
        "1_500_000",
        "concurrency 6",
        "ui-design-system",
    ):
        assert banned not in lowered, banned
    assert "force-push" in lowered or "force-push" in text
    for cursor_dir in (REPO_ROOT / ".cursor", TEST3_ROOT / ".cursor"):
        if cursor_dir.exists():
            assert list(cursor_dir.glob("**/*.mdc")) == []
            assert list(cursor_dir.glob("**/SKILL.md")) == []

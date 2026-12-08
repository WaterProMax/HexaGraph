from pathlib import Path

from app.agents.repo_map import build_repo_map


def test_python_and_typescript_symbols(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "app.py").write_text(
        "class Service:\n    pass\n\ndef run():\n    return 1\n\nasync def load():\n    return 2\n",
        encoding="utf-8",
    )
    web = tmp_path / "web"
    web.mkdir()
    (web / "routes.ts").write_text(
        "export function ping() { return 1 }\n"
        "export default class App {}\n"
        "export const siteName = 'x'\n"
        "app.get('/health', () => {})\n",
        encoding="utf-8",
    )
    (tmp_path / "broken.py").write_text("def (\n", encoding="utf-8")
    text = build_repo_map(tmp_path)
    assert "class Service" in text
    assert "def run" in text
    assert "async def load" in text
    assert "export ping" in text
    assert "export App" in text
    assert "export siteName" in text
    assert "route /health" in text
    assert "- broken.py" in text
    broken_line = next(line for line in text.splitlines() if "broken.py" in line)
    assert "def" not in broken_line


def test_ignores_vendor_and_cache_dirs(tmp_path: Path) -> None:
    hidden = tmp_path / "node_modules" / "leftpad"
    hidden.mkdir(parents=True)
    (hidden / "index.js").write_text("export function hidden() {}\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("secret", encoding="utf-8")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "app.pyc").write_bytes(b"nope")
    (tmp_path / ".venv" / "lib").mkdir(parents=True)
    (tmp_path / ".venv" / "lib" / "skip.py").write_text("def skip():\n    return 0\n", encoding="utf-8")
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist" / "bundle.js").write_text("export function bundled() {}\n", encoding="utf-8")
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "out.js").write_text("export function built() {}\n", encoding="utf-8")
    src = tmp_path / "src"
    src.mkdir()
    (src / "ok.py").write_text("def visible():\n    return 1\n", encoding="utf-8")
    text = build_repo_map(tmp_path)
    assert "def visible" in text
    assert "hidden" not in text
    assert "skip" not in text
    assert "bundled" not in text
    assert "built" not in text
    assert "node_modules" not in text
    assert ".git" not in text
    assert "__pycache__" not in text
    assert ".venv" not in text
    assert "dist/" not in text
    assert "build/" not in text


def test_char_budget_truncates(tmp_path: Path) -> None:
    for index in range(40):
        (tmp_path / f"mod_{index}.py").write_text(
            f"def function_{index}():\n    return {index}\n",
            encoding="utf-8",
        )
    text = build_repo_map(tmp_path, max_chars=180, max_files=120)
    assert text
    assert len(text) <= 180
    assert "function_0" in text
    assert "function_39" not in text

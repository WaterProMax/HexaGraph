import re
from pathlib import Path

INDEX = Path(__file__).resolve().parent.parent / "index.html"


def _read():
    assert INDEX.is_file(), "index.html 必须存在于项目根目录"
    return INDEX.read_text(encoding="utf-8")


def test_index_exists_and_utf8():
    text = _read()
    assert text.strip(), "index.html 不能为空"


def test_title_is_hello():
    text = _read()
    match = re.search(r"<title>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
    assert match, "index.html 必须包含 <title> 标签"
    assert "Hello" in match.group(1)


def test_body_contains_keyword():
    text = _read()
    assert "桌面复测通过" in text


def test_no_script_or_external_resources():
    text = _read().lower()
    assert "<script" not in text
    assert "http://" not in text
    assert "https://" not in text
    assert "fetch(" not in text
    assert "xmlhttprequest" not in text
    assert "src=" not in text
    assert "href=" not in text


def test_only_one_html_page():
    root = INDEX.parent
    html_files = [
        p for p in root.rglob("*.html")
        if ".git" not in p.parts and "node_modules" not in p.parts
    ]
    assert html_files == [INDEX], f"根目录只允许 index.html，实际: {html_files}"
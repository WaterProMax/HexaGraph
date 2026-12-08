import re
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "index.html"


class _Collector(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.headings = []
        self.body_text = ""
        self._in_title = False
        self._in_heading = False
        self._in_body = False
        self._heading_buf = []

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._in_heading = True
            self._heading_buf = []
        elif tag == "body":
            self._in_body = True

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._in_heading = False
            self.headings.append("".join(self._heading_buf).strip())
        elif tag == "body":
            self._in_body = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._in_heading:
            self._heading_buf.append(data)
        if self._in_body:
            self.body_text += data


def _read_content():
    assert INDEX.is_file(), "缺少文件: index.html"
    return INDEX.read_text(encoding="utf-8")


def _parse():
    parser = _Collector()
    parser.feed(_read_content())
    parser.close()
    return parser


def test_index_exists():
    assert INDEX.is_file(), "缺少文件: index.html"


def test_title_is_hello():
    title = _parse().title.strip()
    assert "Hello" in title, "缺少文本: Hello"
    assert title == "Hello", "title 文本应为 Hello，实际为: " + title


def test_heading_is_hello():
    headings = _parse().headings
    assert headings, "缺少语义化标题元素"
    assert "Hello" in headings[0], "缺少文本: Hello"
    assert headings[0] == "Hello", "标题元素文本应为 Hello，实际为: " + headings[0]


def test_body_contains_target_text():
    content = _read_content()
    assert "桌面测试通过" in content, "缺少文本: 桌面测试通过"
    assert "桌面测试通过" in _parse().body_text, "缺少文本: 桌面测试通过"


def test_no_external_resources():
    html = _read_content()
    assert not re.search(r"<script\b", html, re.IGNORECASE), "不应包含 script 标签"
    assert not re.search(r"<link\b", html, re.IGNORECASE), "不应包含 link 标签"
    assert not re.search(r"https?://", html, re.IGNORECASE), "不应引用外部资源"
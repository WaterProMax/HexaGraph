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


def _parse():
    assert INDEX.is_file(), "index.html 不存在"
    parser = _Collector()
    parser.feed(INDEX.read_text(encoding="utf-8"))
    parser.close()
    return parser


def test_index_exists():
    assert INDEX.is_file()


def test_title_is_hello():
    assert _parse().title.strip() == "Hello"


def test_heading_is_hello():
    headings = _parse().headings
    assert headings, "缺少语义化标题元素"
    assert headings[0] == "Hello"


def test_body_contains_target_text():
    assert "桌面测试通过" in _parse().body_text


def test_no_external_resources():
    html = INDEX.read_text(encoding="utf-8")
    assert not re.search(r"<script\b", html, re.IGNORECASE)
    assert not re.search(r"<link\b", html, re.IGNORECASE)
    assert not re.search(r"https?://", html, re.IGNORECASE)
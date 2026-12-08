from pathlib import Path

INDEX = Path(__file__).resolve().parent.parent / "index.html"


def test_index_contains_required_strings():
    assert INDEX.is_file(), f"index.html not found at {INDEX}"
    text = INDEX.read_text(encoding="utf-8")
    missing = [s for s in ("Hello", "桌面测试通过") if s not in text]
    assert not missing, f"index.html missing required string(s): {missing}"
import pytest

from app.orchestrator import validator


@pytest.mark.parametrize("cmd,code,text,passed", [
    (["pytest"], 0, "", False),
    (["pytest -q"], 0, "", False),
    (["python -m pytest -q"], 0, "", False),
    (["node --test"], 0, "", False),
    (["python", "-m", "pytest"], 0, "0 passed, 3 skipped", False),
    (["pytest"], 0, "1 passed, 1 failed", False),
    (["pytest"], 0, "1 passed, 2 errors", False),
    (["pytest"], 0, "1 passed, 1 skipped in 0.42s", True),
    (["python", "-m", "pytest", "-q", "tests/test_api.py"], 0, "............... [100%]\n15 passed, 4 subtests passed in 1.09s", True),
    (["pytest"], 1, "1 passed", False),
    (["pytest"], 0, "log: 1 passed\nno summary", False),
    (["node", "--test"], 0, "# tests 2\n# pass 0\n# fail 0", False),
    (["node", "--test"], 0, "# tests 2\n# pass 1\n# fail 1", False),
    (["node", "--test"], 0, "ℹ tests 1\nℹ pass 1\nℹ fail 0\nℹ skipped 0", True),
    (["node", "--check", "a.js"], 0, "", True),
])
def test_test_verdict(cmd, code, text, passed):
    result = validator.judge_command(cmd, code, text)
    assert result["passed"] is passed
    assert result["exit_code"] == code

import pytest

from app.orchestrator.validator import acceptance_exit_code, expects_no_grep_match
from app.tools.sandbox import command_executable, run_command


@pytest.mark.parametrize("pattern", ["prefers-color-scheme", "onclick"])
async def test_existing_negative_grep_check_distinguishes_no_match_from_errors(tmp_path, pattern):
    if not command_executable("grep"):
        pytest.skip("grep is unavailable")
    cmd = ["grep", "-c", pattern, "index.html"]
    criteria = "命令退出码非 0（无匹配），确认未引入禁止项"
    expects_no_match = expects_no_grep_match(cmd, criteria)
    assert expects_no_match
    assert not expects_no_grep_match(cmd, "命令退出码 0，计数至少为 1")
    assert not expects_no_grep_match(["node", "test.js"], criteria)

    async def check():
        return await run_command(cmd, cwd=tmp_path, whitelist=["grep"], timeout=10, env_allow=["PATH"])

    assert acceptance_exit_code(await check(), expects_no_match=expects_no_match) != 0
    page = tmp_path / "index.html"
    page.write_text("<p>counter</p>", encoding="utf8")
    no_match = await check()
    assert no_match["exit_code"] == 1
    assert acceptance_exit_code(no_match, expects_no_match=expects_no_match) == 0
    assert acceptance_exit_code(no_match) != 0
    page.write_text(pattern, encoding="utf8")
    match = await check()
    assert match["exit_code"] == 0
    assert acceptance_exit_code(match, expects_no_match=expects_no_match) != 0

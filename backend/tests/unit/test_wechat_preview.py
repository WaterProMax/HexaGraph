from types import SimpleNamespace

import pytest

from app.workspace import wechat_preview as preview
from app.workspace.local_run import LocalRunError


def test_launch_uses_fixed_cli_and_path_after_check_only(tmp_path, monkeypatch):
    root = tmp_path / "账本 小程序"
    root.mkdir()
    cli = tmp_path / "cli.bat"
    cli.touch()
    monkeypatch.setenv("TEST3_WECHAT_CLI", str(cli))
    calls = []
    monkeypatch.setattr(preview, "subprocess", SimpleNamespace(run=lambda argv, **kwargs:
                        calls.append(argv) or SimpleNamespace(returncode=0)))
    with pytest.raises(LocalRunError):
        preview.open_wechat(root)
    assert not calls
    monkeypatch.setattr(preview, "inspect_delivery", lambda path, compile_assets: {
        "kind":"wechat","issues":[],"compiled":compile_assets})
    preview.open_wechat(root)
    assert calls == [[str(cli.resolve()), "open", "--project", str(root.resolve())]]
    with pytest.raises(LocalRunError):
        preview.open_wechat(tmp_path / "other&file")
    assert len(calls) == 1

import json
import shutil
from pathlib import Path

import pytest

from app.workflow.delivery import inspect_delivery


def test_unregistered_and_missing_routes_and_nonportable_imports_are_actionable(tmp_path):
    (tmp_path / "app.json").write_text('{"pages":["pages/a","pages/b"]}')
    (tmp_path / "app.js").write_text("App({})")
    pages = tmp_path / "pages"
    pages.mkdir()
    (pages / "a.js").write_text("const model = require('../store'); Page({})")
    (pages / "a.wxml").write_text('<navigator url="/unknown"/>')
    (pages / "extra.wxml").write_text("<view/>")
    (pages / "extra.js").write_text("Page({})")
    (tmp_path / "store.js").write_text("require('node:crypto')")
    report = inspect_delivery(tmp_path)
    assert report["kind"] == "wechat"
    assert set(report["paths"]) == {"project.config.json", "pages/b.js", "pages/b.wxml", "store.js",
                                    "app.json", "pages/extra.js", "pages/a.wxml"}
    assert "index.html" not in str(report)


def test_planned_mini_missing_or_broken_manifests_is_repairable(tmp_path):
    for name in ["project.config.json", "app.json"]:
        (tmp_path / name).write_text("{")
    result = inspect_delivery(tmp_path, expected_mini=True)
    assert result["kind"] == "wechat"
    assert set(result["paths"]) == {"project.config.json", "app.json", "app.js"}


def test_outside_paths_never_become_a_repair_scope(tmp_path):
    (tmp_path / "app.json").write_text('{"pages":["../outside"]}')
    (tmp_path / "app.js").write_text("App({})")
    result = inspect_delivery(tmp_path)
    assert result["issues"] and "../outside" not in str(result["paths"])


@pytest.mark.parametrize(("package","missing"), [
    ({"scripts":{"dev":"vite"}}, "index.html"),
    ({"dependencies":{"electron":"1"}, "main":"desktop.js"}, "desktop.js"),
    ({"scripts":{"dev":"node server.js"}}, None),
])
def test_no_universal_html_requirement(tmp_path, package, missing):
    (tmp_path / "package.json").write_text(json.dumps(package))
    report = inspect_delivery(tmp_path)
    assert report["paths"] == ([missing] if missing else [])


@pytest.mark.skipif(not shutil.which("node") or not (
    Path(__file__).resolve().parents[3] / "frontend/node_modules/miniprogram-compiler"
).is_dir(), reason="requires frontend deps")
def test_nested_root_compiles_template_and_script_and_rejects_bad_code(tmp_path):
    (tmp_path / "project.config.json").write_text('{"miniprogramRoot":"mini/"}')
    mini = tmp_path / "mini"
    mini.mkdir()
    (mini / "app.json").write_text('{"pages":["main"]}')
    (mini / "app.js").write_text("App({})")
    (mini / "main.ts").write_text("const n:number = 1; Page({data:{n}})")
    (mini / "main.wxml").write_text("<view>{{n}}</view>")
    assert inspect_delivery(tmp_path, compile_assets=True)["compiled"]
    (mini / "main.ts").write_text("Page({")
    report = inspect_delivery(tmp_path, compile_assets=True)
    assert not report["compiled"] and "mini/main.ts" in report["paths"]

"""Delivery checks use the integrated tree, not the agent's task summaries."""
from __future__ import annotations

import json
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from app.workspace.local_run import _read_json, inside, load_config, validate_paths

_SAFE = re.compile(r"[\w./-]+\Z")
_FRONTEND = Path(__file__).resolve().parents[3] / "frontend"


def _safe(name: str) -> bool:
    return bool(_SAFE.fullmatch(name) and not name.startswith("/") and not any(
        part.startswith(".") or part.lower() in {"runs", "secrets", "node_modules", "audit"}
        for part in name.split("/")
    ))


def _manifest(root: Path, name: str) -> dict:
    file = inside(root, name)
    return _read_json(file) if file.is_file() else {}


def inspect_delivery(root: Path, *, compile_assets: bool = False, expected_mini: bool = False) -> dict:
    report = {"kind": "unknown", "issues": [], "paths": [], "compiled": None}

    def issue(message: str, *paths: str):
        if message not in report["issues"]:
            report["issues"].append(message)
        for name in paths:
            if _safe(name) and name not in report["paths"]:
                report["paths"].append(name)

    try:
        try:
            config = _manifest(root, "project.config.json")
        except (ValueError, OSError) as exc:
            issue(f"微信开发者工具配置无法读取：{exc}", "project.config.json")
            config = {}
        prefix = str(config.get("miniprogramRoot") or ".")
        if prefix == "." and not (root / "app.json").exists() and (root / "miniprogram/app.json").is_file():
            prefix = "miniprogram"
        base = inside(root, prefix)
        try:
            manifest = _manifest(base, "app.json")
        except (ValueError, OSError) as exc:
            if not (expected_mini or config.get("compileType") == "miniprogram" or "miniprogramRoot" in config):
                raise
            issue(f"小程序 app.json 无法读取：{exc}", posixpath.normpath(posixpath.join(prefix, "app.json")))
            manifest = {}
        if (expected_mini or config.get("compileType") == "miniprogram" or "miniprogramRoot" in config
                or ("pages" in manifest and ((base / "app.js").is_file() or (base / "app.ts").is_file()
                                             or (base / "pages").is_dir()))):
            report["kind"] = "wechat"
            if not config or config.get("compileType", "miniprogram") != "miniprogram" or (
                base != root.resolve() and not config.get("miniprogramRoot")
            ):
                issue("请补齐微信开发者工具配置并指向小程序根目录", "project.config.json")
            _mini(root.resolve(), base, manifest, report, issue, compile_assets)
        else:
            package = _manifest(root, "package.json")
            deps = {**(package.get("dependencies") or {}), **(package.get("devDependencies") or {})}
            if "electron" in deps:
                report["kind"] = "electron"
                main = package.get("main", "index.js")
                if not inside(root, main).is_file():
                    issue(f"桌面应用入口不存在：{main}", main)
            else:
                runtime, source = load_config(root)
                if runtime:
                    report["kind"] = "service"
                    if source == "file":
                        for service in runtime.services:
                            if service.runtime == "static":
                                name = posixpath.normpath(service.cwd + "/index.html")
                                if not inside(root, name).is_file():
                                    issue(f"静态站点缺少 {name}", name)
                        if not report["issues"]:
                            validate_paths(root, runtime)
                for folder in ("", "frontend/", "web/"):
                    pkg = _manifest(root, folder + "package.json")
                    scripts = pkg.get("scripts") or {}
                    if scripts.get("dev", "").strip() == "vite" and not any(
                        (root / (folder + "vite.config" + ext)).exists() for ext in (".js", ".ts", ".mjs", ".mts")
                    ) and not inside(root, folder + "index.html").is_file():
                        issue(f"Vite 项目缺少 {folder}index.html", folder + "index.html")
    except (ValueError, TypeError, OSError, AttributeError, KeyError) as exc:
        issue(f"入口配置无法核实：{str(exc)[:180]}")
    return report


def _mini(root, base, manifest, report, issue, compile_assets):
    prefix = base.relative_to(root).as_posix()
    files = {}
    pages = manifest.get("pages") or []
    routes = list(pages) if isinstance(pages, list) else []
    for group in manifest.get("subPackages", manifest.get("subpackages", [])):
        routes.extend(posixpath.join(group["root"], p) for p in group["pages"])
    if not isinstance(pages, list) or not all(isinstance(p, str) and _safe(p) for p in routes):
        issue("小程序页面路径无效", posixpath.normpath(posixpath.join(prefix, "app.json")))
        return
    report["pages"] = routes
    report["root"] = str(root)

    def full(name):
        return posixpath.normpath(posixpath.join(prefix, name))

    def read(name, required=True):
        if not _safe(name):
            issue("无法核实项目内路径：" + name)
            return ""
        file = inside(base, name)
        if not file.is_file():
            if required:
                issue("缺少 " + full(name), full(name))
            return ""
        if file.stat().st_size > 2_000_000 or len(files) > 800:
            raise ValueError("入口文件过大或依赖数量超限")
        text = file.read_text("utf-8-sig")
        files[name] = text
        if required and not text.strip():
            issue("空文件 " + full(name), full(name))
        return text

    if not pages or len(set(routes)) != len(routes):
        issue("app.json 需要非空且不重复的页面列表", full("app.json"))
    for tab in manifest.get("tabBar", {}).get("list", []):
        if tab.get("pagePath") not in pages:
            issue("底部导航引用未注册的页面", full("app.json"))
        for key in ("iconPath", "selectedIconPath"):
            if tab.get(key) and not inside(base, tab[key]).is_file():
                issue("底部导航缺少图标：" + tab[key], full("app.json"))
    # Don't mistake reusable components or shared templates for pages.
    for template in inside(base, "pages").rglob("*.wxml"):
        route = template.relative_to(base).as_posix()[:-5]
        if route in routes or not _safe(route) or _manifest(base, route + ".json").get("component"):
            continue
        js = inside(base, route + ".js")
        if js.is_file() and js.stat().st_size < 2_000_000 and re.search(
            r"(?m)^\s*(?:Page\s*\(|(?:const|let|var)\s+pageConfig\s*=)", js.read_text("utf8")
        ):
            issue(f"页面未注册：{route}", full("app.json"), full(route + ".js"))
    read("app.json")
    read("app.wxss", False)
    for entry in ["app", *routes]:
        ext = ".ts" if inside(base, entry + ".ts").is_file() else ".js"
        code = read(entry + ext)
        if entry != "app":
            read(entry + ".wxml")
            read(entry + ".json", False)
            read(entry + ".wxss", False)
            source = re.sub(r"(?m)^\s*//.*$|/\*[\s\S]*?\*/", "", code)
            if code and not re.search(r"\b(?:Page|Component)\s*\(", source) and (
                "module.exports" in source or not re.search(r"\b(?:import|require)\b", source)
            ):
                issue(f"{entry} 未注册页面", full(entry + ext))

    pending = list(files)
    while pending:
        name = pending.pop()
        text = files[name]
        refs = []
        if name.endswith((".js", ".ts")):
            text = re.sub(r"(?m)^\s*//.*$|/\*[\s\S]*?\*/", "", text)
            for ref in re.findall(r"""(?:\brequire\s*\(\s*|\bfrom\s+|\bimport\s*)['"]([^'"]+)['"]""", text):
                if ref.startswith("node:") or ref in {"fs", "crypto", "child_process", "net"}:
                    issue(f"{name} 引用了微信环境不支持的 {ref}", full(name))
                elif ref.startswith(("./", "../", "/")):
                    refs.append((ref, ["", ".js", ".ts", ".json", "/index.js", "/index.ts"]))
        elif name.endswith(".wxml"):
            text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
            refs.extend((ref, [""]) for ref in re.findall(r"""<(?:include|import)\b[^>]*\bsrc=['"]([^'"]+)""", text))
            for url in re.findall(r"""<navigator\b[^>]*\burl=['"]([^'"]+)""", text):
                if "{{" not in url and url.startswith("/") and url[1:].split("?")[0] not in routes:
                    issue(f"{name} 跳转目标未注册：{url}", full(name), full("app.json"))
        elif name.endswith(".wxss"):
            refs.extend((ref, [""]) for ref in re.findall(r"""@import\s+['"]([^'"]+)""", text))
        elif name.endswith(".json"):
            data = json.loads(text)
            for ref in data.get("usingComponents", {}).values():
                if ref.startswith((".", "/")):
                    refs.extend([(ref, [".json"]), (ref, [".js", ".ts"]), (ref, [".wxml"])])
        for ref, extensions in refs:
            rel = posixpath.normpath(posixpath.join(posixpath.dirname(name), ref)).lstrip("/")
            if not _safe(rel):
                issue(f"{name} 的引用超出小程序目录", full(name))
                continue
            target = next((rel + ext for ext in extensions if inside(base, rel + ext).is_file()), None)
            if not target:
                issue(f"{name} 缺少引用 {ref}", full(name))
            elif target not in files:
                read(target)
                pending.append(target)
    if compile_assets and not report["issues"]:
        report["compiled"] = False
        _compile(files, report, issue, full)


def _compile(files, report, issue, full):
    node = shutil.which("node")
    if not node or not (_FRONTEND / "node_modules/miniprogram-compiler").is_dir():
        issue("缺少 Node 或小程序编译器，请安装工作台前端依赖后重试")
        return
    with tempfile.TemporaryDirectory(prefix="hx-mini-") as folder:
        for name, text in files.items():
            target = Path(folder) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf8")
        try:
            result = subprocess.run([node, str(_FRONTEND / "scripts/check-mini.cjs"), folder], cwd=folder,
                                    capture_output=True, timeout=40, env={k: os.environ[k] for k in
                                    ("PATH", "SystemRoot", "TEMP", "TMP") if k in os.environ})
        except subprocess.TimeoutExpired:
            issue("小程序编译超时，未通过交付检查")
            return
        if result.returncode:
            error = result.stderr.decode("utf8", errors="replace").replace(folder, ".")
            issue("小程序编译失败：" + error[:320], *(full(n) for n in files if n in error))
            return
        report["compiled"] = True

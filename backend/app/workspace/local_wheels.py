"""Operator-managed, integrity-locked local wheel bundles for offline Python installs.

The trusted configuration lives outside the project and is loaded by the backend
from a configured path (or ``TEST3_LOCAL_WHEELS_FILE``).  Projects never choose a
bundle path, index, or package through model/tool input.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import platform
import re
import shutil
import sys
import tempfile
import tomllib
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from packaging.requirements import InvalidRequirement, Requirement
from packaging.tags import sys_tags
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

from app.workspace.local_run import LocalRunError


class LocalWheelsError(LocalRunError):
    """Invalid or unavailable local dependency mode; never falls back online."""


_CONFIG_SCHEMA = 1
_MANIFEST_SCHEMA = 1
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_REQ = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)==([A-Za-z0-9][A-Za-z0-9_.+-]*)$")
_MAX_CONFIG_BYTES = 256 * 1024
_MAX_MANIFEST_BYTES = 256 * 1024


@dataclass(frozen=True)
class TrustedLocalWheels:
    project_id: str
    config_path: Path
    directory: Path
    manifest_sha256: str
    manifest: dict[str, Any]
    requirements: list[str]
    packages: list[dict[str, Any]]

    def identity(self) -> dict[str, str]:
        return {
            "manifest_sha256": self.manifest_sha256,
            "requirements_sha256": str(self.manifest["requirements_sha256"]),
        }


@dataclass(frozen=True)
class WheelSnapshot:
    root: Path
    wheels: Path
    locked_requirements: Path
    manifest_sha256: str
    packages: list[dict[str, Any]]

    def verify(self) -> None:
        root = self.root.lstat()
        if self.root.is_symlink() or not self.root.is_dir():
            raise LocalWheelsError("本地依赖私有快照不可信：目录被替换")
        if self.wheels.is_symlink() or not self.wheels.is_dir():
            raise LocalWheelsError("本地依赖私有快照不可信：包目录被替换")
        expected = {str(pkg["filename"]) for pkg in self.packages}
        actual = {entry.name for entry in self.wheels.iterdir()}
        if actual != expected:
            raise LocalWheelsError("本地依赖私有快照文件集合发生变化")
        if not self.locked_requirements.is_file() or self.locked_requirements.is_symlink():
            raise LocalWheelsError("本地依赖锁定清单不可用")
        for pkg in self.packages:
            path = self.wheels / str(pkg["filename"])
            info = path.lstat()
            if path.is_symlink() or not path.is_file():
                raise LocalWheelsError(f"本地依赖私有快照包不可信：{pkg['filename']}")
            if info.st_size != int(pkg["size"]) or _sha256_file(path) != str(pkg["sha256"]):
                raise LocalWheelsError(f"本地依赖私有快照包校验失败：{pkg['filename']}")
        del root


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _regular_file(path: Path, description: str, max_bytes: int | None = None) -> Path:
    try:
        info = path.lstat()
    except OSError as exc:
        raise LocalWheelsError(f"{description}不可用") from exc
    if path.is_symlink() or not path.is_file():
        raise LocalWheelsError(f"{description}必须是普通文件，不能通过链接提供")
    if max_bytes is not None and info.st_size > max_bytes:
        raise LocalWheelsError(f"{description}过大")
    return path


def configured_source_file(config_path: str | Path | None = None) -> Path | None:
    raw = str(config_path or os.environ.get("TEST3_LOCAL_WHEELS_FILE") or "").strip()
    if not raw:
        return None
    return Path(raw).expanduser()


def _load_config(config_file: Path) -> dict[str, Any]:
    _regular_file(config_file, "本地依赖可信配置", _MAX_CONFIG_BYTES)
    try:
        data = json.loads(config_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LocalWheelsError("本地依赖可信配置无法解析") from exc
    if not isinstance(data, dict) or set(data) != {"schema_version", "projects"}:
        raise LocalWheelsError("本地依赖可信配置字段无效")
    if data.get("schema_version") != _CONFIG_SCHEMA or not isinstance(data.get("projects"), dict):
        raise LocalWheelsError("本地依赖可信配置版本不受支持")
    return data


def resolve_trusted_source(
    project_id: str,
    *,
    config_path: str | Path | None = None,
    project_root: Path | None = None,
) -> TrustedLocalWheels | None:
    """Resolve an explicit per-project bundle; disabled projects return None."""
    config_file = configured_source_file(config_path)
    if config_file is None:
        return None
    config_file = _regular_file(config_file, "本地依赖可信配置", _MAX_CONFIG_BYTES).resolve()
    if not project_id:
        raise LocalWheelsError("项目标识缺失，无法启用本地离线依赖")
    data = _load_config(config_file)
    projects = data["projects"]
    if project_id not in projects:
        return None
    entry = projects[project_id]
    if not isinstance(entry, dict) or set(entry) != {"directory", "manifest_sha256"}:
        raise LocalWheelsError("本地依赖可信配置项目条目无效")
    digest = entry.get("manifest_sha256")
    directory_raw = entry.get("directory")
    if not isinstance(digest, str) or not _HEX64.fullmatch(digest):
        raise LocalWheelsError("本地依赖可信配置缺少有效清单摘要")
    if not isinstance(directory_raw, str) or not directory_raw:
        raise LocalWheelsError("本地依赖可信配置缺少包目录")
    directory = Path(directory_raw).expanduser()
    if not directory.is_absolute() or directory.is_symlink() or not directory.is_dir():
        raise LocalWheelsError("本地依赖包目录不可用或不是受控目录")
    directory = directory.resolve()
    if project_root is not None:
        root = project_root.resolve()
        if directory == root or directory.is_relative_to(root):
            raise LocalWheelsError("本地依赖包目录不能位于项目内")
    source = TrustedLocalWheels(
        project_id=project_id,
        config_path=config_file,
        directory=directory,
        manifest_sha256=digest,
        manifest={},
        requirements=[],
        packages=[],
    )
    return validate_source(source)


def _parse_requirements_manifest(manifests: list[Path]) -> list[str]:
    specs: list[str] = []
    for manifest in manifests:
        name = manifest.name
        if name == "package.json" or manifest.suffix == ".csproj":
            raise LocalWheelsError("本地离线依赖锁仅支持 Python wheels，当前项目包含未锁定的其他语言依赖")
        if name.startswith("requirements"):
            try:
                text = manifest.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise LocalWheelsError("依赖声明无法读取") from exc
            for raw in text.splitlines():
                line = raw.split("#", 1)[0].strip()
                if not line:
                    continue
                if line.startswith("-") or "://" in line or "@" in line:
                    raise LocalWheelsError("本地离线依赖模式不接受额外索引、URL 或选项")
                specs.append(line)
        elif name == "pyproject.toml":
            try:
                data = tomllib.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
                raise LocalWheelsError("pyproject.toml 无法解析") from exc
            declared = (data.get("project") or {}).get("dependencies") or []
            if not isinstance(declared, list):
                raise LocalWheelsError("Python 依赖声明无效")
            for item in declared:
                if not isinstance(item, str) or not item or item.startswith("-") or "\n" in item or "\r" in item:
                    raise LocalWheelsError("Python 依赖声明无效")
                if "://" in item or "@" in item:
                    raise LocalWheelsError("本地离线依赖模式不接受 URL 依赖")
                specs.append(item.strip())
    parsed: list[str] = []
    for spec in specs:
        match = _REQ.fullmatch(spec)
        if not match:
            raise LocalWheelsError("本地离线依赖模式仅接受精确锁定 name==version")
        parsed.append(spec)
    if not parsed:
        raise LocalWheelsError("未发现需要安装的 Python 锁定依赖")
    return parsed


def _wheel_requirements(path: Path, expected_name: str, expected_version: str) -> list[Requirement]:
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if any(name.startswith("/") or ".." in Path(name).parts for name in names):
                raise LocalWheelsError("本地依赖 wheel 包含不安全路径")
            metadata_names = [
                name for name in names
                if name.endswith(".dist-info/METADATA") and name.count("/") == 1
            ]
            if len(metadata_names) != 1:
                raise LocalWheelsError("本地依赖 wheel 元数据无效")
            raw = archive.read(metadata_names[0]).decode("utf-8")
    except (OSError, zipfile.BadZipFile, UnicodeDecodeError) as exc:
        raise LocalWheelsError("本地依赖 wheel 无法读取") from exc
    headers: dict[str, list[str]] = {}
    for line in raw.splitlines():
        if not line.strip():
            break
        if line[:1] in {" ", "\t"}:
            continue
        if ":" in line:
            key, value = line.split(":", 1)
            headers.setdefault(key.strip().lower(), []).append(value.strip())
    names = headers.get("name") or []
    versions = headers.get("version") or []
    if len(names) != 1 or len(versions) != 1:
        raise LocalWheelsError("本地依赖 wheel 元数据缺少名称或版本")
    if canonicalize_name(names[0]) != expected_name or versions[0] != expected_version:
        raise LocalWheelsError("本地依赖 wheel 元数据与清单不一致")
    requirements: list[Requirement] = []
    for raw_req in headers.get("requires-dist", []):
        try:
            req = Requirement(raw_req)
        except InvalidRequirement as exc:
            raise LocalWheelsError("本地依赖 wheel 依赖约束无效") from exc
        if req.marker is not None and not req.marker.evaluate({"extra": ""}):
            continue
        requirements.append(req)
    return requirements


def validate_preview_requirements(
    source: TrustedLocalWheels, requirement_paths: list[Path], dependencies: list[str],
) -> TrustedLocalWheels:
    validated = validate_source(source)
    specs = _parse_requirements_manifest(requirement_paths)
    for item in dependencies:
        match = _REQ.fullmatch(item.strip()) if isinstance(item, str) else None
        if not match:
            raise LocalWheelsError("本地离线依赖模式不支持未锁定的预览附加依赖")
        specs.append(item.strip())
    if set(specs) != set(validated.requirements):
        raise LocalWheelsError("项目依赖声明与本地依赖清单不一致")
    return validated


def _supported_tags() -> set[str]:
    return {str(tag) for tag in sys_tags()}


def _validate_target(target: Any) -> None:
    expected_keys = {"python_version", "implementation", "platform", "machine"}
    if not isinstance(target, dict) or set(target) != expected_keys:
        raise LocalWheelsError("本地依赖包目标环境描述无效")
    actual = {
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "implementation": platform.python_implementation().lower(),
        "platform": sys.platform,
        "machine": platform.machine().lower(),
    }
    if target.get("implementation") != actual["implementation"]:
        raise LocalWheelsError("本地依赖包目标 Python 实现不兼容")
    if target.get("platform") != actual["platform"] or str(target.get("machine")).lower() != actual["machine"]:
        raise LocalWheelsError("本地依赖包目标平台/架构不兼容")
    if target.get("python_version") != actual["python_version"]:
        raise LocalWheelsError(
            f"本地依赖包目标 Python 版本不兼容：需要 {target.get('python_version')}，当前 {actual['python_version']}"
        )


def validate_source(source: TrustedLocalWheels, manifests: list[Path] | None = None) -> TrustedLocalWheels:
    """Validate trusted manifest digest, package files, and target environment."""
    manifest_path = _regular_file(source.directory / "manifest.json", "本地依赖清单", _MAX_MANIFEST_BYTES)
    raw = manifest_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != source.manifest_sha256:
        raise LocalWheelsError("本地依赖清单与可信摘要不匹配，拒绝使用")
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LocalWheelsError("本地依赖清单无法解析") from exc
    if not isinstance(manifest, dict) or set(manifest) != {
        "schema_version", "target", "requirements", "requirements_sha256", "packages",
    }:
        raise LocalWheelsError("本地依赖清单字段无效")
    if manifest.get("schema_version") != _MANIFEST_SCHEMA:
        raise LocalWheelsError("本地依赖清单版本不受支持")
    _validate_target(manifest.get("target"))
    requirements = manifest.get("requirements")
    if (
        not isinstance(requirements, list) or not requirements
        or any(not isinstance(item, str) or not _REQ.fullmatch(item) for item in requirements)
    ):
        raise LocalWheelsError("本地依赖清单锁定依赖无效")
    if len(set(requirements)) != len(requirements):
        raise LocalWheelsError("本地依赖清单包含重复依赖")
    canonical = "\n".join(sorted(requirements)) + "\n"
    if hashlib.sha256(canonical.encode()).hexdigest() != manifest.get("requirements_sha256"):
        raise LocalWheelsError("本地依赖清单需求摘要不匹配")
    packages = manifest.get("packages")
    if not isinstance(packages, list) or not packages:
        raise LocalWheelsError("本地依赖清单缺少包列表")
    # Verify the exact directory contents first so extra/renamed files cannot
    # hide beside the locked wheels.
    entries = {entry.name: entry for entry in source.directory.iterdir()}
    if any(entry.is_symlink() or not entry.is_file() for entry in entries.values()):
        raise LocalWheelsError("本地依赖包目录不能包含链接或子目录")
    expected_files = {"manifest.json"}
    req_map: dict[str, str] = {}
    for spec in requirements:
        match = _REQ.fullmatch(spec)
        assert match is not None
        name, version = canonicalize_name(match.group(1)), match.group(2)
        if name in req_map:
            raise LocalWheelsError("本地依赖清单包含重复包名")
        req_map[name] = version
    seen: dict[str, str] = {}
    normalized_packages: list[dict[str, Any]] = []
    dependencies: dict[str, list[Requirement]] = {}
    supported_tags = _supported_tags()
    for pkg in packages:
        if not isinstance(pkg, dict) or set(pkg) != {"name", "version", "filename", "size", "sha256"}:
            raise LocalWheelsError("本地依赖包条目字段无效")
        name_raw, version = pkg.get("name"), pkg.get("version")
        filename, size, digest = pkg.get("filename"), pkg.get("size"), pkg.get("sha256")
        if not all(isinstance(value, str) and value for value in (name_raw, version, filename, digest)):
            raise LocalWheelsError("本地依赖包条目内容无效")
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            raise LocalWheelsError("本地依赖包大小无效")
        if not _HEX64.fullmatch(digest):
            raise LocalWheelsError("本地依赖包摘要无效")
        name = canonicalize_name(str(name_raw))
        if name in seen:
            raise LocalWheelsError("本地依赖清单包含重复包")
        seen[name] = version
        if Path(filename).name != filename or "/" in filename or "\\" in filename or filename in {".", ".."} or not filename.endswith(".whl"):
            raise LocalWheelsError("本地依赖包文件名不安全或不是 wheel")
        try:
            wheel_name, wheel_version, _build, tags = parse_wheel_filename(filename)
        except Exception as exc:  # packaging raises ValueError/InvalidWheelFilename
            raise LocalWheelsError("本地依赖 wheel 文件名无效") from exc
        if canonicalize_name(str(wheel_name)) != name or str(wheel_version) != version:
            raise LocalWheelsError("本地依赖 wheel 文件名与包元数据不一致")
        if not any(str(tag) in supported_tags for tag in tags):
            raise LocalWheelsError("本地依赖 wheel 与当前 Python/平台/架构不兼容")
        expected_files.add(filename)
        path = _regular_file(source.directory / filename, f"本地依赖包 {filename}")
        if path.stat().st_size != size:
            raise LocalWheelsError(f"本地依赖包大小不匹配：{filename}")
        if _sha256_file(path) != digest:
            raise LocalWheelsError(f"本地依赖包摘要不匹配：{filename}")
        dependencies[name] = _wheel_requirements(path, name, version)
        normalized_packages.append({
            "name": name, "version": version, "filename": filename, "size": size, "sha256": digest,
        })
    if set(entries) != expected_files:
        raise LocalWheelsError("本地依赖包目录包含未锁定文件")
    if not set(req_map).issubset(seen):
        raise LocalWheelsError("本地依赖清单缺少锁定包")
    for name, version in req_map.items():
        if seen.get(name) != version:
            raise LocalWheelsError("本地依赖包版本与锁定需求不一致")
    # Validate the complete applicable dependency closure and reject stray
    # packages not reachable from the direct requirements.
    reachable: set[str] = set()
    stack = list(req_map)
    while stack:
        name = stack.pop()
        if name in reachable:
            continue
        reachable.add(name)
        if name not in seen:
            raise LocalWheelsError("本地依赖清单缺少传递依赖闭包")
        for req in dependencies.get(name, []):
            dep = canonicalize_name(req.name)
            if dep not in seen:
                raise LocalWheelsError(f"本地依赖清单缺少传递依赖：{dep}")
            try:
                if req.specifier and Version(seen[dep]) not in req.specifier:
                    raise LocalWheelsError(f"本地依赖版本不满足约束：{dep}")
            except Exception as exc:
                if isinstance(exc, LocalWheelsError):
                    raise
                raise LocalWheelsError(f"本地依赖版本约束无效：{dep}") from exc
            stack.append(dep)
    if reachable != set(seen):
        raise LocalWheelsError("本地依赖清单包含未锁定的额外包")
    if manifests is not None:
        project_specs = _parse_requirements_manifest(manifests)
        if sorted(project_specs) != sorted(requirements):
            raise LocalWheelsError("项目依赖声明与本地依赖清单不一致")
    validated_manifest = {**manifest, "packages": normalized_packages}
    return TrustedLocalWheels(
        project_id=source.project_id,
        config_path=source.config_path,
        directory=source.directory,
        manifest_sha256=source.manifest_sha256,
        manifest=validated_manifest,
        requirements=list(requirements),
        packages=normalized_packages,
    )


@contextlib.contextmanager
def materialize_bundle(source: TrustedLocalWheels, manifests: list[Path] | None = None) -> Iterator[WheelSnapshot]:
    """Copy validated bytes into a private read-only snapshot before install."""
    validated = validate_source(source)
    if manifests is not None:
        validate_source(validated, manifests)
    base = Path(tempfile.mkdtemp(prefix="hexagraph-local-wheels-"))
    wheels = base / "wheels"
    wheels.mkdir(mode=0o700)
    try:
        for pkg in validated.packages:
            destination = wheels / str(pkg["filename"])
            digest = hashlib.sha256()
            size = 0
            with (validated.directory / str(pkg["filename"])).open("rb") as src, destination.open("xb") as dst:
                while chunk := src.read(1024 * 1024):
                    size += len(chunk)
                    if size > int(pkg["size"]):
                        raise LocalWheelsError("本地依赖包复制期间发生变化，已拒绝")
                    digest.update(chunk)
                    dst.write(chunk)
                dst.flush()
                os.fsync(dst.fileno())
            if size != int(pkg["size"]) or digest.hexdigest() != str(pkg["sha256"]):
                raise LocalWheelsError("本地依赖包复制期间被替换，已拒绝")
            os.chmod(destination, 0o400)
        lock = base / "locked-requirements.txt"
        lock.write_text("".join(
            f"{pkg['name']}=={pkg['version']} --hash=sha256:{pkg['sha256']}\n"
            for pkg in sorted(validated.packages, key=lambda item: str(item["name"]))
        ), encoding="utf-8")
        os.chmod(lock, 0o400)
        os.chmod(wheels, 0o500)
        snapshot = WheelSnapshot(
            root=base, wheels=wheels, locked_requirements=lock,
            manifest_sha256=validated.manifest_sha256, packages=validated.packages,
        )
        snapshot.verify()
        yield snapshot
        snapshot.verify()
    finally:
        try:
            os.chmod(wheels, 0o700)
        except OSError:
            pass
        for path in base.glob("*"):
            if path.is_file():
                try:
                    os.chmod(path, 0o600)
                except OSError:
                    pass
        shutil.rmtree(base, ignore_errors=True)


def offline_install_argv(installer: str | None, python: Path, snapshot: WheelSnapshot) -> list[str]:
    if installer:
        return [
            installer, "--no-config", "pip", "install", "--python", str(python),
            "--no-index", "--find-links", str(snapshot.wheels), "--offline", "--no-cache",
            "--only-binary", ":all:", "--require-hashes", "--no-deps",
            "-r", str(snapshot.locked_requirements),
        ]
    return [
        str(python), "-m", "pip", "install",
        "--no-index", "--find-links", str(snapshot.wheels), "--no-cache-dir",
        "--only-binary=:all:", "--require-hashes", "--no-deps",
        "-r", str(snapshot.locked_requirements),
    ]


def offline_environment(env: dict[str, str]) -> dict[str, str]:
    clean = dict(env)
    blocked = {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"}
    for key in list(clean):
        upper = key.upper()
        if upper in blocked or upper.startswith((
            "PIP_INDEX", "PIP_EXTRA_INDEX", "PIP_FIND_LINKS", "PIP_TRUSTED_HOST",
            "UV_INDEX", "UV_EXTRA_INDEX", "UV_DEFAULT_INDEX", "UV_FIND_LINKS",
        )):
            clean.pop(key, None)
    clean.update(
        UV_NO_CONFIG="1", UV_NO_INDEX="1", UV_OFFLINE="1", UV_NO_CACHE="1",
        UV_PYTHON_DOWNLOADS="never",
        PIP_NO_INDEX="1", PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_NO_CACHE_DIR="1",
        PIP_CONFIG_FILE=os.devnull,
    )
    return clean


def installed_version_check(python: Path, packages: list[dict[str, Any]]) -> list[str]:
    expected = {str(pkg["name"]): str(pkg["version"]) for pkg in packages}
    code = (
        "import importlib.metadata as m, json, sys\n"
        "def norm(n): return n.lower().replace('_', '-').replace('.', '-')\n"
        f"expected = {json.dumps(expected, sort_keys=True)}\n"
        "actual = {norm(n): m.version(n) for n in expected}\n"
        "assert actual == expected, (actual, expected)\n"
    )
    return [str(python), "-c", code]

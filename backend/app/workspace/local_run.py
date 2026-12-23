"""Explicit, project-local preview processes. Never authorizes workflow tasks."""

from __future__ import annotations

import asyncio
import codecs
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import venv
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import httpx
import psutil
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.workspace.managed import _write_json, environment_dependencies, python_in

CONFIG_FILE = "environment/run.json"
ACTIVE = {"analyzing", "preparing", "starting", "running", "stopping"}


class LocalRunError(ValueError):
    def __init__(self, message: str = "", *, failure_kind: str | None = None,
                 stage: str | None = None, timeout_s: float | None = None,
                 install_attempt: int | None = None, workspace: str | None = None,
                 failure_id: str | None = None):
        super().__init__(message)
        self.failure_kind = failure_kind
        self.stage = stage
        self.timeout_s = timeout_s
        self.install_attempt = install_attempt
        self.workspace = workspace
        self.failure_id = failure_id

    def failure_metadata(self) -> dict[str, Any] | None:
        if self.failure_kind == "environment_install_timeout":
            return {
                "failure_kind": self.failure_kind,
                "stage": self.stage or "",
                "timeout_s": float(self.timeout_s or 0),
                "install_attempt": int(self.install_attempt or 0),
                "workspace": self.workspace or "",
            }
        if self.failure_kind == "environment_plan_timeout":
            return {
                "failure_kind": self.failure_kind,
                "stage": self.stage or "",
                "timeout_s": float(self.timeout_s or 0),
                "workspace": self.workspace or "",
                "failure_id": self.failure_id or "",
            }
        return None



class ServiceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")
    runtime: Literal["node", "fastapi", "flask", "streamlit", "python", "static", "go", "rust", "dotnet", "maven", "php"]
    cwd: str = Field(default=".", max_length=256)
    entry: str = Field(default="", max_length=256)
    script: str = Field(default="dev", pattern=r"^[A-Za-z0-9_][A-Za-z0-9:_-]{0,63}$")
    port: int = Field(default=0, ge=0, le=65535)
    health_path: str = Field(default="/", max_length=256)
    required_env: list[str] = Field(default_factory=list, max_length=50)
    startup_timeout: int = Field(default=60, ge=2, le=180)
    packages: list[str] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def validate_service(self):
        if not self.health_path.startswith("/") or self.health_path.startswith("//") or any(c in self.health_path for c in "\r\n?#"):
            raise ValueError("health_path must be a local HTTP path")
        if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) for key in self.required_env):
            raise ValueError("invalid environment variable name")
        if self.entry.startswith("-") or self.cwd.startswith("-"):
            raise ValueError("paths cannot be command options")
        if self.packages and self.runtime not in {"python", "fastapi", "flask", "streamlit"}:
            raise ValueError("packages is only for Python registry packages; other runtimes use their manifests")
        if any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*(?:\[[A-Za-z0-9_,.-]+\])?(?:[<>=!~]{1,2}[A-Za-z0-9.*+-]+(?:,[<>=!~]{1,2}[A-Za-z0-9.*+-]+)*)?", package) for package in self.packages):
            raise ValueError("only registry package names and version constraints are accepted")
        return self


class RunConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    services: list[ServiceConfig] = Field(min_length=1, max_length=6)

    @model_validator(mode="after")
    def unique_names(self):
        if len({s.name for s in self.services}) != len(self.services):
            raise ValueError("service names must be unique")
        return self


def inside(root: Path, relative: str, *, directory: bool = False) -> Path:
    if "\\" in relative or Path(relative).is_absolute() or ":" in relative:
        raise LocalRunError("运行路径必须是项目内的相对路径")
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()) or any(part in {".git", ".venv", "node_modules", "runs", "secrets"} for part in Path(relative).parts):
        raise LocalRunError("运行路径不能离开项目或指向私有运行目录")
    if directory and not path.is_dir():
        raise LocalRunError(f"运行目录不存在：{relative}")
    return path


def _read_json(path: Path) -> dict[str, Any]:
    if path.stat().st_size > 128 * 1024:
        raise LocalRunError("运行配置或依赖声明过大")
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise LocalRunError("运行配置必须是 JSON 对象")
    return value


def detect_config(root: Path) -> RunConfig | None:
    services: list[ServiceConfig] = []
    for folder in (".", "backend", "frontend", "web"):
        cwd = inside(root, folder)
        if not cwd.is_dir():
            continue
        package = inside(root, f"{folder}/package.json")
        if package.is_file():
            scripts = _read_json(package).get("scripts") or {}
            if not isinstance(scripts, dict):
                raise LocalRunError("package.json 的 scripts 必须是对象")
            script = next((name for name in ("dev", "start") if isinstance(scripts.get(name), str)), None)
            if script:
                services.append(ServiceConfig(name="web" if folder == "." else folder, runtime="node", cwd=folder, script=script))
                continue
        for entry in ("main.py", "app.py", "app/main.py", "src/main.py"):
            path = inside(root, f"{folder}/{entry}")
            if not path.is_file():
                continue
            if path.stat().st_size > 512 * 1024:
                continue
            text = path.read_text(encoding="utf-8")
            if re.search(r"\bFastAPI\s*\(", text) and re.search(r"(?m)^app\s*(?::[^=]+)?=", text):
                module = entry.removesuffix(".py").replace("/", ".") + ":app"
                services.append(ServiceConfig(name="api" if folder == "." else folder, runtime="fastapi", cwd=folder, entry=module, health_path="/docs"))
                break
            if re.search(r"\bFlask\s*\(", text):
                services.append(ServiceConfig(name="api" if folder == "." else folder, runtime="flask", cwd=folder, entry=entry))
                break
            if re.search(r"\b(?:import streamlit|from streamlit import)\b", text):
                services.append(ServiceConfig(name="web" if folder == "." else folder, runtime="streamlit", cwd=folder, entry=entry))
                break
        else:
            if inside(root, f"{folder}/index.html").is_file() and not package.is_file():
                services.append(ServiceConfig(name="web" if folder == "." else folder, runtime="static", cwd=folder))
    if not services:
        return None
    # APIs first; the frontend receives their local URL without changing source.
    services.sort(key=lambda service: service.runtime in {"node", "static", "streamlit"})
    return RunConfig(services=services)


def load_config(root: Path) -> tuple[RunConfig | None, str]:
    path = inside(root, CONFIG_FILE)
    return (RunConfig.model_validate(_read_json(path)), "file") if path.is_file() else (detect_config(root), "detected")


def validate_paths(root: Path, config: RunConfig) -> None:
    if not (root / ".venv").resolve().is_relative_to(root.resolve()):
        raise LocalRunError("项目虚拟环境不能指向项目外部")
    for service in config.services:
        cwd = inside(root, service.cwd, directory=True)
        relative = cwd.relative_to(root).as_posix()
        for cache in ("node_modules", "vendor", ".hexagraph/m2"):
            if not (cwd / cache).resolve().is_relative_to(root.resolve()):
                raise LocalRunError("项目依赖或缓存目录不能指向外部")
        for cache in ("go", "go-cache", "cargo", "dotnet", "nuget", "npm-cache", "pip-cache", "uv-cache"):
            inside(root, f".hexagraph/{cache}")
        if service.runtime == "node":
            package = _read_json(inside(root, f"{relative}/package.json"))
            scripts = package.get("scripts") or {}
            if not isinstance(scripts, dict) or not isinstance(scripts.get(service.script), str):
                raise LocalRunError(f"{service.name} 缺少 npm 脚本：{service.script}")
            manager = package.get("packageManager", "npm")
            if not isinstance(manager, str) or manager.split("@", 1)[0] != "npm":
                raise LocalRunError("目前支持 npm 项目，请提供 package-lock.json 或使用 npm")
        elif service.runtime == "fastapi":
            if not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*:[A-Za-z_]\w*", service.entry):
                raise LocalRunError("FastAPI 入口格式应为 app.main:app")
            module = service.entry.split(":")[0].replace(".", "/") + ".py"
            if not inside(root, f"{relative}/{module}").is_file():
                raise LocalRunError(f"{service.name} 的 Python 入口不存在")
        elif service.runtime in {"flask", "streamlit", "python"}:
            if not service.entry.endswith(".py") or not inside(root, f"{relative}/{service.entry}").is_file():
                raise LocalRunError(f"{service.name} 需要项目内的 .py 入口")
        elif service.runtime in {"go", "rust", "maven", "dotnet", "php"}:
            manifests = {"go": "go.mod", "rust": "Cargo.toml", "maven": "pom.xml"}
            if service.runtime in manifests and not inside(root, f"{relative}/{manifests[service.runtime]}").is_file():
                raise LocalRunError(f"{service.name} 缺少 {manifests[service.runtime]}")
            if service.runtime == "dotnet":
                projects = list(cwd.glob("*.csproj"))
                if len(projects) != 1:
                    raise LocalRunError(f"{service.name} 需要且只能有一个 .csproj")
                inside(root, projects[0].relative_to(root).as_posix())
            if service.runtime == "php" and not inside(root, f"{relative}/index.php").is_file():
                raise LocalRunError(f"{service.name} 缺少 index.php")
        elif not inside(root, f"{relative}/index.html").is_file():
            raise LocalRunError(f"{service.name} 缺少 index.html")
        for filename in ("requirements.txt", "requirements-dev.txt", "pyproject.toml", "package-lock.json", ".env", "composer.json", "Cargo.lock", "go.sum"):
            inside(root, f"{relative}/{filename}")


def _project_env(root: Path, cwd: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for path in dict.fromkeys((root / ".env", cwd / ".env")):
        inside(root, path.relative_to(root).as_posix())
        if path.is_file():
            if path.stat().st_size > 128 * 1024:
                raise LocalRunError("本地 .env 文件过大")
            result.update({k: v for k, v in dotenv_values(path, interpolate=False).items() if v is not None})
    return result


def plan(root: Path) -> dict[str, Any]:
    try:
        config, source = load_config(root)
        if config is None:
            return {"available": False, "reason": "尚未发现可运行应用，请先生成代码或配置 environment/run.json", "config": None, "config_hash": "", "source": "none", "missing_env": []}
        validate_paths(root, config)
        missing: list[str] = []
        digest = hashlib.sha256(config.model_dump_json().encode())
        for service in config.services:
            cwd = inside(root, service.cwd, directory=True)
            env = _project_env(root, cwd)
            missing.extend(f"{service.name}: {key}" for key in service.required_env if not env.get(key) or env[key].lower().startswith(("your_", "change_me", "changeme")))
            for name in ("package.json", "package-lock.json", "requirements.txt", "requirements-dev.txt", "pyproject.toml"):
                path = inside(root, f"{service.cwd}/{name}")
                if path.is_file():
                    if path.stat().st_size > 2 * 1024 * 1024:
                        raise LocalRunError("依赖声明过大，不能自动准备环境")
                    digest.update(path.read_bytes())
        return {"available": not missing, "reason": "缺少必要的本地环境变量" if missing else "", "config": config.model_dump(), "config_hash": digest.hexdigest(), "source": source, "missing_env": missing}
    except (ValueError, OSError, TypeError):
        return {"available": False, "reason": "运行配置无效，请检查项目内入口、依赖声明与 environment/run.json", "config": None, "config_hash": "", "source": "invalid", "missing_env": []}


def npm_command() -> list[str]:
    node, npm = shutil.which("node"), shutil.which("npm")
    if not node or not npm:
        raise LocalRunError("未找到 Node.js / npm，请先在本机安装 Node.js")
    candidates = (Path(npm).resolve(), Path(npm).parent / "node_modules/npm/bin/npm-cli.js", Path(node).parent / "node_modules/npm/bin/npm-cli.js")
    cli = next((path for path in candidates if path.name == "npm-cli.js" and path.is_file()), None)
    if cli is None:
        raise LocalRunError("无法定位 npm-cli.js，请检查 Node.js 安装")
    # Do not invoke Windows .cmd through a shell with project-controlled input.
    return [node, str(cli)]


def _port(preferred: int, occupied: set[int]) -> int:
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", preferred if preferred not in occupied else 0))
        except OSError:
            sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return _port(0, occupied) if port in occupied else port


@dataclass
class Session:
    root: Path
    status: str = "preparing"
    error: str = ""
    started_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    services: list[dict[str, Any]] = field(default_factory=list)
    logs: deque = field(default_factory=lambda: deque(maxlen=400))
    processes: list[Any] = field(default_factory=list)
    identities: dict[int, psutil.Process] = field(default_factory=dict)
    jobs: list[Any] = field(default_factory=list)
    readers: list[asyncio.Task] = field(default_factory=list)
    process_readers: dict[int, asyncio.Task] = field(default_factory=dict)
    task: asyncio.Task | None = None
    secrets: set[str] = field(default_factory=set)
    mode: str = "run"
    analysis: dict[str, Any] | None = None

    def log(self, service: str, message: str) -> None:
        from app.workspace.environment_plan import safe_text

        value = safe_text(message, self.secrets)
        # Bound both line count and individual chunks, including newline-free output.
        self.logs.append({"time": datetime.now(timezone.utc).isoformat(), "service": service, "text": value[-4096:]})
        try:
            _write_json(inside(self.root, ".hexagraph/local-runtime.json"), self.snapshot())
        except (OSError, LocalRunError):
            pass

    def snapshot(self) -> dict[str, Any]:
        return {"status": self.status, "error": self.error, "started_at": self.started_at, "services": [dict(value) for value in self.services], "logs": list(self.logs), "mode": self.mode}


class LocalRunManager:
    def __init__(self) -> None:
        self.sessions: dict[str, Session] = {}
        self.locks: dict[str, asyncio.Lock] = {}
        self.closed = False
        # One installation command's hard timeout. Keep the production default;
        # tests may shorten it to exercise process-tree cleanup deterministically.
        self.install_timeout_s = 240.0
        self.local_wheels_file: Path | None = None

    def snapshot(self, project_id: str, root: Path | None = None) -> dict[str, Any]:
        session = self.sessions.get(project_id)
        if session:
            return session.snapshot()
        if root:
            try:
                path = inside(root, ".hexagraph/local-runtime.json")
                if path.is_file() and path.stat().st_size <= 2 * 1024 * 1024:
                    old = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(old, dict) or old.get("status") not in ACTIVE | {"stopped", "prepared", "failed", "interrupted"}:
                        raise ValueError("invalid runtime record")
                    if old.get("status") in ACTIVE:
                        old.update(status="interrupted", error="工作台已重启，上次进程状态无法确认；不会自动接管旧 PID")
                    from app.workspace.environment_plan import project_secrets, safe_text

                    secrets = project_secrets(root)
                    return {
                        "status": old["status"], "error": safe_text(str(old.get("error", ""))[:1200], secrets),
                        "started_at": old.get("started_at"), "mode": old.get("mode", "run"),
                        "services": [
                            {key: service.get(key) for key in ("name", "runtime", "port")} | {"status": old["status"], "url": ""}
                            for service in old.get("services", [])[:6] if isinstance(service, dict)
                        ],
                        "logs": [
                            {"time": str(item.get("time", ""))[:64], "service": str(item.get("service", ""))[:32],
                             "text": safe_text(str(item.get("text", ""))[-4096:], secrets)}
                            for item in old.get("logs", [])[-400:] if isinstance(item, dict)
                        ],
                    }
            except (ValueError, OSError, TypeError, AttributeError, KeyError):
                pass
        return {"status": "stopped", "error": "", "started_at": None, "services": [], "logs": []}

    async def start(self, project_id: str, root: Path, config_hash: str, prepare, *, analyze=None, prepare_only=False, source_hash="") -> dict[str, Any]:
        async with self.locks.setdefault(project_id, asyncio.Lock()):
            if self.closed:
                raise LocalRunError("运行管理器已关闭")
            session = self.sessions.get(project_id)
            if session and session.status in ACTIVE:
                return session.snapshot()
            current = await asyncio.to_thread(plan, root)
            if analyze is not None:
                from app.workspace.environment_plan import public_plan

                current = await asyncio.to_thread(public_plan, root)
                if not source_hash or source_hash != current["source_hash"] or config_hash != current["config_hash"]:
                    raise LocalRunError("项目源码或运行配置已改变，请刷新并重新确认")
            if not current["available"] and analyze is None:
                raise LocalRunError(current["reason"])
            if analyze is None and (not config_hash or current["config_hash"] != config_hash):
                raise LocalRunError("运行配置已改变，请刷新并重新确认")
            session = Session(root, status="analyzing" if analyze else "preparing", mode="prepare" if prepare_only else "run")
            self.sessions[project_id] = session
            config = RunConfig.model_validate(current["config"]) if current["config"] else None
            session.task = asyncio.create_task(self._run(session, config, prepare, analyze))
            return session.snapshot()

    async def stop(self, project_id: str) -> dict[str, Any]:
        async with self.locks.setdefault(project_id, asyncio.Lock()):
            session = self.sessions.get(project_id)
            if session is None:
                return self.snapshot(project_id)
            session.status = "stopping"
            if session.task and not session.task.done():
                session.task.cancel()
                try:
                    await session.task
                except asyncio.CancelledError:
                    pass
            await self._cleanup(session)
            session.status = "stopped"
            for service in session.services:
                service["status"] = "stopped"
            session.log("system", "本地应用已停止")
            return session.snapshot()

    async def close(self) -> None:
        self.closed = True
        await asyncio.gather(*(self.stop(key) for key in list(self.sessions)))

    async def _spawn(self, session: Session, argv: list[str], cwd: Path, env: dict[str, str], name: str):
        options = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        spawn = asyncio.create_task(asyncio.create_subprocess_exec(*argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, **options))
        cancelled = False
        try:
            process = await asyncio.shield(spawn)
        except asyncio.CancelledError:
            # Register a concurrently created child before the owner can clean up.
            process = await spawn
            cancelled = True
        session.processes.append(process)
        try:
            session.identities[process.pid] = psutil.Process(process.pid)
        except psutil.NoSuchProcess:
            pass

        async def read():
            assert process.stdout is not None
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            pending = ""
            while chunk := await process.stdout.read(4096):
                pending += decoder.decode(chunk)
                while "\n" in pending:
                    line, pending = pending.split("\n", 1)
                    session.log(name, line)
                # Drop an overlong line rather than expose a secret split across chunks.
                if len(pending) > 32768:
                    session.log(name, "[overlong output line omitted]")
                    while chunk := await process.stdout.read(4096):
                        if b"\n" in chunk:
                            pending = decoder.decode(chunk).split("\n", 1)[-1]
                            break
                    else:
                        pending = ""
            if pending:
                session.log(name, pending + decoder.decode(b"", final=True))
        reader = asyncio.create_task(read())
        session.readers.append(reader)
        session.process_readers[process.pid] = reader
        if os.name == "nt" and process.returncode is None:
            from app.tools.process_job import WindowsJob

            try:
                session.jobs.append(WindowsJob(process.pid))
            except OSError as exc:
                await asyncio.sleep(0)
                if process.returncode is None:
                    raise LocalRunError("无法建立 Windows 项目进程隔离组，已中止启动") from exc
        if cancelled:
            raise asyncio.CancelledError
        return process

    def _remember_children(self, session: Session) -> None:
        for parent in list(session.identities.values()):
            try:
                if parent.is_running():
                    for child in parent.children(recursive=True):
                        session.identities[child.pid] = child
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

    def _owns_port(self, session: Session, port: int) -> bool:
        for process in list(session.identities.values()):
            try:
                if process.is_running() and any(
                    connection.status == psutil.CONN_LISTEN and connection.laddr.port == port
                    for connection in process.net_connections(kind="inet")
                ):
                    return True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        return False

    async def _cleanup(self, session: Session) -> None:
        self._remember_children(session)
        for job in session.jobs:
            await asyncio.to_thread(job.close)
        session.jobs.clear()
        if os.name != "nt":
            for process in session.processes:
                try:
                    identity = session.identities.get(process.pid)
                    if process.returncode is None and identity and identity.is_running():
                        os.killpg(process.pid, signal.SIGTERM)
                except (ProcessLookupError, psutil.NoSuchProcess):
                    pass
        owned = list(reversed(list(session.identities.values())))
        for process in owned:
            try:
                process.terminate()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        _, alive = await asyncio.to_thread(psutil.wait_procs, owned, timeout=3)
        for process in alive:
            try:
                process.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        for process in session.processes:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            try:
                await asyncio.wait_for(process.wait(), timeout=3)
            except TimeoutError:
                pass
        try:
            await asyncio.wait_for(asyncio.gather(*session.readers, return_exceptions=True), timeout=3)
        except TimeoutError:
            for reader in session.readers:
                reader.cancel()
        session.processes.clear()
        session.identities.clear()
        session.readers.clear()
        session.process_readers.clear()

    async def _terminate_install_process(self, session: Session, process: Any) -> None:
        """Stop only the process tree spawned for this installation command.

        The installer runs in its own session/process group.  A timed-out uv/npm
        process can otherwise keep downloading or hold the project cache lock and
        collide with the agent's immediate retry, so terminate the owned group
        and wait for it to exit before propagating the error.
        """
        pid = process.pid
        owned: list[psutil.Process] = []
        root = session.identities.get(pid)
        if root is not None:
            try:
                owned.append(root)
                owned.extend(root.children(recursive=True))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        if os.name != "nt":
            try:
                os.killpg(pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
        for child in reversed(owned):
            try:
                child.terminate()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        if owned:
            _, alive = await asyncio.to_thread(psutil.wait_procs, owned, timeout=2)
            for child in alive:
                try:
                    child.kill()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            if alive:
                await asyncio.to_thread(psutil.wait_procs, alive, timeout=2)
        if os.name != "nt" and process.returncode is None:
            try:
                os.killpg(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        if process.returncode is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(process.wait(), timeout=3)
            except TimeoutError:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(process.wait(), timeout=3)
                except TimeoutError:
                    pass
        for item in owned:
            session.identities.pop(item.pid, None)

    async def _reap_install_process(self, session: Session, process: Any) -> None:
        """Drain this command's output reader and remove its bookkeeping."""
        pid = process.pid
        reader = session.process_readers.pop(pid, None)
        if reader is not None:
            if not reader.done():
                try:
                    await asyncio.wait_for(asyncio.shield(reader), timeout=2)
                except (TimeoutError, asyncio.CancelledError):
                    reader.cancel()
                    try:
                        await asyncio.wait_for(asyncio.gather(reader, return_exceptions=True), timeout=1)
                    except (TimeoutError, asyncio.CancelledError):
                        pass
            if reader in session.readers:
                session.readers.remove(reader)
        if process in session.processes:
            session.processes.remove(process)
        session.identities.pop(pid, None)

    async def _install(self, session: Session, argv: list[str], cwd: Path, env: dict[str, str], name: str):
        process = await self._spawn(session, argv, cwd, env, name)
        timeout = float(getattr(self, "install_timeout_s", 240.0) or 240.0)
        try:
            try:
                result = await asyncio.wait_for(process.wait(), timeout=timeout)
            except TimeoutError:
                await asyncio.shield(self._terminate_install_process(session, process))
                raise LocalRunError(
                    f"{name} 依赖安装超时（阶段={name}，时限={timeout:g}s），请检查网络和依赖源",
                    failure_kind="environment_install_timeout", stage=name, timeout_s=timeout,
                ) from None
            except asyncio.CancelledError:
                await asyncio.shield(self._terminate_install_process(session, process))
                raise
            if result:
                raise LocalRunError(f"{name} 依赖安装失败（阶段={name}），请查看运行日志")
        finally:
            if process.returncode is None:
                await asyncio.shield(self._terminate_install_process(session, process))
            await asyncio.shield(self._reap_install_process(session, process))

    async def prepare_python(self, project: dict[str, Any], cwd: Path, session: Session, service: ServiceConfig) -> None:
        python = python_in(session.root / ".venv")
        if not python.is_file():
            await asyncio.to_thread(venv.EnvBuilder(with_pip=False).create, session.root / ".venv")
        _, requirements, dependencies, _ = environment_dependencies(project, cwd)
        dependencies = [*dependencies, *service.packages, *{"fastapi": ["fastapi", "uvicorn"], "flask": ["flask"], "streamlit": ["streamlit"]}.get(service.runtime, [])]
        installer = shutil.which("uv")
        env = {key: value for key, value in os.environ.items() if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"}}
        env.update(PIP_CACHE_DIR=str(session.root / ".hexagraph/pip-cache"), UV_CACHE_DIR=str(session.root / ".hexagraph/uv-cache"))
        from app.workspace.local_wheels import (
            materialize_bundle, offline_environment, offline_install_argv,
            resolve_trusted_source, validate_preview_requirements,
        )

        source = resolve_trusted_source(
            str(project.get("id") or ""),
            config_path=self.local_wheels_file,
            project_root=Path(project["directory"]).resolve(),
        )
        if source is not None:
            source = validate_preview_requirements(source, requirements, dependencies)
            locked_env = offline_environment(env)
            with materialize_bundle(source) as snapshot:
                if installer:
                    argv = offline_install_argv(installer, python, snapshot)
                else:
                    await self._install(session, [str(python), "-m", "ensurepip"], session.root, locked_env, "environment")
                    argv = offline_install_argv(None, python, snapshot)
                await self._install(session, argv, cwd, locked_env, "environment")
                snapshot.verify()
            return
        if installer:
            argv = [installer, "pip", "install", "--python", str(python)]
        else:
            await self._install(session, [str(python), "-m", "ensurepip"], session.root, env, "environment")
            argv = [str(python), "-m", "pip", "install"]
        for requirement in requirements:
            argv.extend(["-r", str(requirement)])
        argv.extend(dependencies)
        await self._install(session, argv, cwd, env, "environment")

    async def _run(self, session: Session, config: RunConfig | None, prepare, analyze=None) -> None:
        try:
            if analyze is not None:
                session.status = "analyzing"
                session.log("system", "模型正在分析项目语言、依赖和运行入口")
                config = await analyze(session)
            if config is None:
                raise LocalRunError("尚无有效运行配置")
            validate_paths(session.root, config)
            for service in config.services:
                if service.runtime == "node":
                    npm_command()
                elif service.runtime in {"go", "rust", "dotnet", "maven", "php"} and not shutil.which({"rust": "cargo", "maven": "mvn"}.get(service.runtime, service.runtime)):
                    raise LocalRunError(f"本机缺少 {service.runtime} 工具链，请安装后重试")
            current = plan(session.root)
            if current["config"] != config.model_dump():
                raise LocalRunError("运行配置已改变，请刷新并重新确认")
            if current["missing_env"]:
                raise LocalRunError("缺少本地环境变量：" + "、".join(current["missing_env"]))
            session.status = "preparing"
            environment_state = inside(session.root, ".hexagraph/environment-local.json")
            _write_json(environment_state, {"status": "preparing", "languages": sorted({s.runtime for s in config.services})})
            ports: set[int] = set()
            base_env = {key: value for key, value in os.environ.items() if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"}}
            live: list[Any] = []
            launches: list[tuple] = []
            api_url = ""
            for service in config.services:
                cwd = inside(session.root, service.cwd, directory=True)
                env = {**base_env, **_project_env(session.root, cwd)}
                session.secrets.update(value for value in _project_env(session.root, cwd).values() if value)
                # Project .env may supply application settings, never executable search/injection controls.
                for key in ("PATH", "PYTHONPATH", "PYTHONHOME", "NODE_OPTIONS", "NODE_PATH", "LD_PRELOAD", "DYLD_INSERT_LIBRARIES"):
                    env.pop(key, None)
                env["PATH"] = base_env.get("PATH", "")
                env["npm_config_cache"] = str(session.root / ".hexagraph/npm-cache")
                port = _port(service.port, ports)
                ports.add(port)
                url = f"http://127.0.0.1:{port}"
                env.update(PORT=str(port), HOST="127.0.0.1", BROWSER="none", PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1")
                app_data = session.root / ".hexagraph" / "app-data"
                app_data.mkdir(parents=True, exist_ok=True)
                env["HEXAGRAPH_DATA_DIR"] = str(app_data)
                if api_url:
                    env.setdefault("VITE_API_URL", api_url)
                    env.setdefault("NEXT_PUBLIC_API_URL", api_url)
                status = {"name": service.name, "runtime": service.runtime, "url": url, "port": port, "status": "preparing"}
                session.services.append(status)
                session.log(service.name, "准备运行环境")
                if service.runtime == "node":
                    npm = npm_command()
                    install = ["ci"] if (cwd / "package-lock.json").is_file() else ["install"]
                    await self._install(session, [*npm, *install, "--no-audit", "--no-fund"], cwd, env, service.name)
                    argv = [*npm, "run", service.script]
                    script = _read_json(cwd / "package.json")["scripts"][service.script]
                    if re.search(r"\bvite\b", script):
                        argv.extend(["--", "--host", "127.0.0.1", "--port", str(port), "--strictPort"])
                    elif re.search(r"\bnext\s+dev\b", script):
                        argv.extend(["--", "--hostname", "127.0.0.1", "--port", str(port)])
                elif service.runtime == "static":
                    argv = [sys.executable, str(Path(__file__).with_name("preview_static.py")), str(cwd), str(port)]
                elif service.runtime in {"go", "rust", "dotnet", "maven", "php"}:
                    executable = shutil.which({"rust": "cargo", "maven": "mvn"}.get(service.runtime, service.runtime))
                    if not executable:
                        raise LocalRunError(f"本机缺少 {service.runtime} 工具链，请安装后重试")
                    env.update(GOPATH=str(session.root / ".hexagraph/go"), GOCACHE=str(session.root / ".hexagraph/go-cache"),
                               CARGO_HOME=str(session.root / ".hexagraph/cargo"), DOTNET_CLI_HOME=str(session.root / ".hexagraph/dotnet"),
                               NUGET_PACKAGES=str(session.root / ".hexagraph/nuget"), ASPNETCORE_URLS=url, SERVER_PORT=str(port))
                    def tool(*args):
                        if os.name == "nt" and Path(executable).suffix.lower() in {".cmd", ".bat"}:
                            return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", subprocess.list2cmdline([executable, *args])]
                        return [executable, *args]
                    if service.runtime == "go":
                        await self._install(session, tool("mod", "download"), cwd, env, service.name)
                        argv = tool("run", ".")
                    elif service.runtime == "rust":
                        await self._install(session, tool("build"), cwd, env, service.name)
                        argv = tool("run", "--offline")
                    elif service.runtime == "dotnet":
                        await self._install(session, tool("restore"), cwd, env, service.name)
                        argv = tool("run", "--no-restore", "--no-launch-profile", "--urls", url)
                    elif service.runtime == "maven":
                        await self._install(session, tool("-B", "-Dmaven.repo.local=.hexagraph/m2", "-DskipTests", "compile"), cwd, env, service.name)
                        argv = tool("-B", "-Dmaven.repo.local=.hexagraph/m2", "spring-boot:run", f"-Dspring-boot.run.arguments=--server.address=127.0.0.1 --server.port={port}")
                    else:
                        if (cwd / "composer.json").is_file():
                            composer = shutil.which("composer")
                            if not composer or Path(composer).suffix.lower() in {".cmd", ".bat"}:
                                raise LocalRunError("PHP 依赖需要可直接执行的 Composer 或 composer.phar")
                            await self._install(session, [composer, "install", "--no-interaction"], cwd, env, service.name)
                        argv = tool("-S", f"127.0.0.1:{port}", "-t", ".")
                else:
                    # The preparation coroutine is owned by this session and cancellation-aware.
                    await prepare(cwd, session, service)
                    python = str(python_in(session.root / ".venv"))
                    env["VIRTUAL_ENV"] = str(session.root / ".venv")
                    env["PATH"] = str(Path(python).parent) + os.pathsep + env["PATH"]
                    if service.runtime == "fastapi":
                        argv = [python, "-m", "uvicorn", service.entry, "--host", "127.0.0.1", "--port", str(port)]
                    elif service.runtime == "flask":
                        argv = [python, "-m", "flask", "--app", service.entry, "run", "--host", "127.0.0.1", "--port", str(port), "--no-debugger", "--no-reload"]
                    elif service.runtime == "streamlit":
                        argv = [python, "-m", "streamlit", "run", service.entry, "--server.address", "127.0.0.1", "--server.port", str(port), "--server.headless", "true"]
                    else:
                        argv = [python, str(inside(session.root, f"{service.cwd}/{service.entry}"))]
                if session.mode == "prepare":
                    status["status"] = "prepared"
                    session.log(service.name, "环境准备完成")
                    continue
                status["status"] = "prepared"
                launches.append((service, argv, cwd, env, status, url, port))
                if service.runtime in {"fastapi", "flask", "python", "go", "rust", "dotnet", "maven", "php"} or service.name in {"api", "backend"}:
                    api_url = url
            # Finish shared dependency updates before any application imports them.
            for service, argv, cwd, env, status, url, port in launches:
                session.status = "starting"
                status["status"] = "starting"
                process = await self._spawn(session, argv, cwd, env, service.name)
                live.append(process)
                deadline = time.monotonic() + service.startup_timeout
                async with httpx.AsyncClient(trust_env=False, timeout=1) as client:
                    while True:
                        self._remember_children(session)
                        if any(child.returncode is not None for child in live):
                            raise LocalRunError(f"{service.name} 在启动时退出，请查看日志")
                        try:
                            response = await client.get(url + service.health_path)
                            if 200 <= response.status_code < 400 and self._owns_port(session, port):
                                break
                        except httpx.HTTPError:
                            pass
                        if time.monotonic() >= deadline:
                            raise LocalRunError(f"{service.name} 健康检查超时：{service.health_path}")
                        await asyncio.sleep(.2)
                status["status"] = "running"
                session.log(service.name, "健康检查通过：" + url)
            record = {
                "status": "ready", "languages": sorted({s.runtime for s in config.services}),
                "prepared_at": datetime.now(timezone.utc).isoformat(),
            }
            if any(s.runtime in {"fastapi", "flask", "streamlit", "python"} for s in config.services):
                record["python"] = str(python_in(session.root / ".venv"))
            _write_json(environment_state, record)
            if session.mode == "prepare":
                session.status = "prepared"
                session.log("system", "项目所需环境已准备完成")
                return
            session.status = "running"
            while True:
                self._remember_children(session)
                if any(process.returncode is not None for process in live):
                    raise LocalRunError("应用进程已退出，请查看日志后重试")
                await asyncio.sleep(.5)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - process failures stay visible without exposing host details
            session.status = "failed"
            session.error = str(exc) if isinstance(exc, LocalRunError) else "本地启动失败，请检查运行配置和日志"
            for service in session.services:
                service["status"] = "failed"
            session.log("system", session.error)
            _write_json(inside(session.root, ".hexagraph/environment-local.json"), {"status": "failed"})
        finally:
            await self._cleanup(session)

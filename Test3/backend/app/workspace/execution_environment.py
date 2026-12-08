"""Prepare and verify dependencies in the exact authorized worktree."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import tomllib
import venv
from contextlib import nullcontext
from pathlib import Path
from urllib.parse import unquote, urlsplit

from app.agents.runtime import run_tool_agent
from app.llm.gateway import USAGE_ACCUMULATOR
from app.schemas.project_run import DevelopmentEnvironmentPlan
from app.workspace.environment_plan import _SKIP, project_secrets, safe_text, source_evidence
from app.workspace.environment_selection import MANIFEST_NAMES, target_evidence, validate_selection
from app.workspace.local_run import LocalRunError, Session, inside, npm_command
from app.workspace.managed import python_in


class ExecutionEnvironment:
    def __init__(self, bench, run, root: Path, *, initial: bool = False):
        self.bench, self.run = bench, run
        self.root = root.resolve()
        self.project_root = Path(bench.projects[run.project_id]["directory"]).resolve()
        self.initial = initial
        self.task = next((
            task for code, task in run.tasks.items()
            if self.root == (bench.run_directory(run) / "wt" / code).resolve()
        ), None)
        self.session = Session(self.root, secrets=project_secrets(self.project_root))
        self.attempts = 0
        self.installed_hash: str | None = None
        self.verified_hash: str | None = None
        self.workspace = self.root.relative_to(self.project_root).as_posix()
        saved = run.artifacts.get("environment_configurations", {}).get(self.workspace)
        self.configuration = DevelopmentEnvironmentPlan.model_validate(saved) if saved else None
        self.env = {key: value for key, value in os.environ.items() if key.upper() in {
            "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
        }}
        for key, value in self.env.items():
            if key.upper() in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"}:
                self.session.secrets.add(value)
                try:
                    password = urlsplit(value).password
                    if password:
                        self.session.secrets.update({password, unquote(password)})
                except ValueError:
                    pass
        self.env.update(
            UV_CACHE_DIR=str(self.project_root / ".hexagraph/uv-cache"),
            PIP_CACHE_DIR=str(self.project_root / ".hexagraph/pip-cache"),
            PYTHONNOUSERSITE="1",
            PIP_DISABLE_PIP_VERSION_CHECK="1",
        )
        self.check()

    def check(self):
        self.bench.automation.check(self.run)
        repo = (self.bench.run_directory(self.run) / "repo").resolve()
        if (
            not self.root.is_relative_to(self.project_root)
            or not self.root.is_dir()
            or (self.root != repo and self.task is None)
        ):
            raise LocalRunError("环境权限仅限本次运行的集成或任务工作区")
        for path in (self.root / ".venv", self.root / ".hexagraph", self.project_root / ".hexagraph"):
            boundary = self.project_root if path == self.project_root / ".hexagraph" else self.root
            if not path.resolve().is_relative_to(boundary):
                raise LocalRunError("环境目录不能通过链接指向工作区外")
        for name in ("npm-cache", "uv-cache", "pip-cache"):
            if not (self.project_root / ".hexagraph" / name).resolve().is_relative_to(self.project_root):
                raise LocalRunError("依赖缓存不能通过链接指向项目外")

    async def authorize(self):
        await self.bench.automation._wait_unpaused(self.run, "preparing" if self.initial else "executing")
        self.check()
        budget = self.bench.budget(self.run)
        pending = sum((USAGE_ACCUMULATOR.get() or {}).values())
        if budget["limit"] and budget["used"] + pending >= budget["limit"]:
            raise LocalRunError("环境配置已达到本次运行的模型预算")

    def commands(self):
        return [
            check["cmd"] for task in self.run.tasks.values()
            for check in task["card"].get("acceptance", [])
        ]

    def planned_files(self):
        return sorted({
            path.replace("\\", "/")
            for task in self.run.tasks.values()
            for path in task["card"].get("outputs", [])
            if isinstance(path, str) and not any(char in path for char in "*?[]")
        })

    def evidence(self):
        return source_evidence(self.root)

    def redacted(self, value):
        if isinstance(value, str):
            return safe_text(value, self.session.secrets)
        if isinstance(value, list):
            return [self.redacted(item) for item in value]
        if isinstance(value, dict):
            return {self.redacted(key): self.redacted(item) for key, item in value.items()}
        return value

    def target_evidence(self):
        return target_evidence(self.root, self.manifests(), self.evidence()["files"], self.planned_files(), self.commands())

    def select(self, payload):
        selection = validate_selection(self, payload)
        self.configuration = selection
        public = self.redacted(selection.model_dump())
        self.run.artifacts.setdefault("environment_configurations", {})[self.workspace] = public
        self.bench.emit(self.run, "automation.environment_selected", self.run.id, {
            "role": "environment_planner", "workspace": self.workspace, **public,
        })

    def manifests(self) -> list[Path]:
        self.check()
        manifests = []
        for folder, directories, filenames in os.walk(self.root, followlinks=False):
            directories[:] = sorted(
                name for name in directories
                if name not in _SKIP and not name.startswith(".")
                and not (Path(folder) / name).is_symlink()
            )
            for name in sorted(name for name in filenames if name in MANIFEST_NAMES or name.endswith(".csproj")):
                path = inside(self.root, (Path(folder) / name).relative_to(self.root).as_posix())
                if path.stat().st_size > 128 * 1024:
                    raise LocalRunError("依赖声明过大")
                manifests.append(path)
            if len(manifests) > 100:
                raise LocalRunError("依赖清单过多，请拆分项目")
        dev = inside(self.root, "environment/requirements-dev.txt")
        if self.needs_python(manifests) and dev.is_file():
            if dev.stat().st_size > 128 * 1024:
                raise LocalRunError("开发依赖声明过大")
            manifests.append(dev)
        return manifests

    def needs_python(self, manifests):
        return any(cmd and cmd[0] in {"python", "python3", "pytest", "ruff"} for cmd in self.commands()) or any(
            path.name.startswith("requirements") for path in manifests
        ) or any(
            target.runtime == "python" for target in (self.configuration.targets if self.configuration else [])
        )

    def fingerprint(self):
        digest = hashlib.sha256()
        for manifest in self.manifests():
            digest.update(manifest.relative_to(self.root).as_posix().encode() + b"\0" + manifest.read_bytes())
        digest.update(json.dumps({
            "version": 2, "commands": self.commands(), "planned_files": self.planned_files(),
            "files": sorted(self.evidence()["files"]),
        }, sort_keys=True).encode())
        return digest.hexdigest()

    def dependency_fingerprint(self):
        """Stable hash of dependency manifests, acceptance commands and target runtimes.

        Unlike ``fingerprint()``, adding ordinary source/test files does not
        invalidate already-verified dependency installations or require another
        ``environment_planner`` LLM round.
        """
        digest = hashlib.sha256()
        for manifest in self.manifests():
            digest.update(manifest.relative_to(self.root).as_posix().encode() + b"\0" + manifest.read_bytes())
        targets = sorted(
            (item["runtime"], item["cwd"], item["purpose"])
            for item in self.target_evidence()
        )
        digest.update(json.dumps({
            "version": 3,
            "commands": self.commands(),
            "targets": targets,
        }, sort_keys=True).encode())
        return digest.hexdigest()

    def installed(self):
        if self.configuration is None:
            return False
        manifests = self.manifests()
        if self.needs_python(manifests) and not python_in(self.root / ".venv").is_file():
            return False
        return all(
            (path.parent / "node_modules").is_dir() or not self._npm_dependencies(path)
            for path in manifests if path.name == "package.json"
        )

    @staticmethod
    def _npm_dependencies(path):
        import json

        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return any(data.get(key) for key in ("dependencies", "devDependencies", "optionalDependencies"))

    async def command(self, argv, cwd):
        await self.authorize()
        if not (cwd / "node_modules").resolve().is_relative_to(self.root):
            raise LocalRunError("依赖目录不能通过链接指向工作区外")
        await self.bench.local_runner._install(self.session, argv, cwd, self.env, "environment")
        await self.authorize()

    async def install(self):
        await self.authorize()
        if self.configuration is None:
            raise LocalRunError("必须先由环境规划 Agent 识别语言并提交 configuration")
        validate_selection(self, self.configuration.model_dump())
        if self.attempts >= 3:
            raise LocalRunError("环境安装已达到三次尝试上限")
        self.attempts += 1
        self.installed_hash = None
        self.verified_hash = None
        self.bench._automation_environment_cache.pop(str(self.root), None)
        before = self.fingerprint()
        manifests = self.manifests()
        if any(cmd and cmd[0] in {"npm", "node", "npx"} for cmd in self.commands()):
            npm_command()
        if self.needs_python(manifests):
            python = python_in(self.root / ".venv")
            if not python.is_file():
                # Await creation even on cancellation so it cannot outlive this operation.
                creation = asyncio.create_task(asyncio.to_thread(venv.EnvBuilder(with_pip=False).create, self.root / ".venv"))
                try:
                    await asyncio.shield(creation)
                except asyncio.CancelledError:
                    await creation
                    raise
            await self.authorize()
            uv = shutil.which("uv")
            if uv:
                argv = [uv, "pip", "install", "--python", str(python)]
            else:
                await self.command([str(python), "-m", "ensurepip"], self.root)
                argv = [str(python), "-m", "pip", "install"]
            options = len(argv)
            for requirement in manifests:
                if requirement.name.startswith("requirements"):
                    argv.extend(["-r", str(requirement)])
                elif requirement.name == "pyproject.toml":
                    dependencies = (tomllib.loads(requirement.read_text(encoding="utf-8")).get("project") or {}).get("dependencies") or []
                    if not isinstance(dependencies, list) or any(
                        not isinstance(item, str) or not item or item.startswith("-") or "\n" in item or "\r" in item
                        for item in dependencies
                    ):
                        raise LocalRunError("Python 依赖声明无效")
                    argv.extend(dependencies)
            if len(argv) > options:
                await self.command(argv, self.root)
        for manifest in manifests:
            if manifest.name != "package.json":
                continue
            await self.authorize()
            cwd = manifest.parent
            install = "ci" if (cwd / "package-lock.json").is_file() else "install"
            args = [*npm_command(), install, "--no-audit", "--no-fund"]
            if install == "install":
                args.append("--package-lock=false")
            self.env["npm_config_cache"] = str(self.project_root / ".hexagraph/npm-cache")
            await self.command(args, cwd)
        if before != self.fingerprint():
            raise LocalRunError("安装期间依赖声明发生改变，请重新准备")
        self.installed_hash = before
        await self.verify()

    async def verify(self):
        await self.authorize()
        self.verified_hash = None
        before = self.fingerprint()
        cached_hash = self.bench._automation_environment_cache.pop(str(self.root), None)
        if before != self.installed_hash and cached_hash not in {before, self.dependency_fingerprint()}:
            raise LocalRunError("当前依赖尚未成功准备，请先调用 prepare_environment")
        manifests = self.manifests()
        if not self.installed():
            raise LocalRunError("工作区依赖尚未安装完整")
        if self.needs_python(manifests):
            python = python_in(self.root / ".venv")
            await self.command([
                str(python), "-c",
                "import sys; from pathlib import Path; assert Path(sys.prefix).resolve() == (Path.cwd()/'.venv').resolve()",
            ], self.root)
            uv = shutil.which("uv")
            await self.command(
                [uv, "pip", "check", "--python", str(python)] if uv else [str(python), "-m", "pip", "check"],
                self.root,
            )
            if any(cmd and cmd[0] in {"pytest", "ruff", "python", "python3"} for cmd in self.commands()):
                await self.command([str(python), "-c", "import pytest; import ruff"], self.root)
        if any(target.runtime == "node" for target in self.configuration.targets):
            await self.command([*npm_command(), "--version"], self.root)
        for manifest in manifests:
            if manifest.name == "package.json":
                await self.command([*npm_command(), "ls", "--depth=0", "--json"], manifest.parent)
        if before != self.fingerprint():
            raise LocalRunError("验证期间依赖声明发生改变")
        self.verified_hash = before

    def error(self, exc):
        detail = "\n".join(item["text"] for item in list(self.session.logs)[-12:])
        return safe_text(f"{exc}\n{detail}", self.session.secrets)[-6000:]


async def prepare(bench, run, root: Path, *, initial: bool = False) -> None:
    from app.tools.environment import EnvironmentToolset

    environment = ExecutionEnvironment(bench, run, root, initial=initial)
    await environment.authorize()
    cache = bench._automation_environment_cache
    plans = getattr(bench, "_automation_environment_plans", None)
    if plans is None:
        plans = {}
        bench._automation_environment_plans = plans
    key = str(environment.root)
    dep_hash = environment.dependency_fingerprint()
    if not initial and cache.get(key) == dep_hash and environment.installed():
        return
    try:
        async with asyncio.timeout(600):
            # Reuse the verified repo-level environment configuration when a
            # task worktree has identical manifests and runtime targets: skip
            # repeating the environment_planner LLM loop on every task.
            reused_plan = None if initial else plans.get(run.id)
            if reused_plan and reused_plan.get("dependency_hash") == dep_hash:
                try:
                    environment.select(reused_plan["configuration"])
                    await environment.install()
                    if environment.verified_hash == environment.fingerprint() and environment.installed():
                        await environment.authorize()
                        cache[key] = dep_hash
                        bench.emit(run, "automation.environment_ready", run.id, {
                            "workspace": environment.root.relative_to(environment.project_root).as_posix(),
                            "dependency_hash": dep_hash, "initial": False, "reused_plan": True,
                        })
                        return
                except (LocalRunError, OSError, ValueError):
                    # Fall back to the full environment_planner LLM loop so it
                    # can diagnose and repair any worktree-specific breakage.
                    environment.attempts = 0
                    environment.installed_hash = None
                    environment.verified_hash = None

            tools = EnvironmentToolset(environment)
            # Existing task scopes already account these calls.
            scope = nullcontext() if USAGE_ACCUMULATOR.get() is not None else bench._usage_scope(run)
            with scope:
                await environment.authorize()
                bench.emit(run, "automation.environment_agent", run.id, {
                    "role": "environment_planner", "workspace": environment.workspace, "repair": False,
                })
                result = await run_tool_agent(
                    "environment_planner",
                    {"project_environment": {**tools.inspect(), "purpose": "development_configuration"}},
                    tools, registry=bench.registry, gateway=bench._gateway_for(run),
                    max_steps=12, before_step=environment.authorize,
                )
                await environment.authorize()
            if not result.get("done") or environment.verified_hash != environment.fingerprint() or not environment.installed():
                summary = safe_text(str(result.get("summary") or ""), environment.session.secrets)[:1200]
                raise LocalRunError(f"环境规划 Agent 未完成真实环境验证：{summary}")
            await environment.authorize()
            final_dep_hash = environment.dependency_fingerprint()
            cache[key] = final_dep_hash
            if environment.configuration is not None:
                plans[run.id] = {
                    "dependency_hash": final_dep_hash,
                    "configuration": environment.configuration.model_dump(),
                }
            bench.emit(run, "automation.environment_ready", run.id, {
                "workspace": environment.root.relative_to(environment.project_root).as_posix(),
                "dependency_hash": final_dep_hash, "initial": initial,
            })
    except TimeoutError:
        raise LocalRunError("环境配置超过十分钟时限，已停止") from None
    finally:
        await bench.local_runner._cleanup(environment.session)

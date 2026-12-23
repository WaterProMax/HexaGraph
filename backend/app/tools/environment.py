"""Capabilities of the existing environment_planner, not a second agent."""

from __future__ import annotations

import json
import re
import shutil
import tomllib
from typing import Any

from app.schemas.project_run import DevelopmentEnvironmentPlan, EnvironmentTarget
from app.tools.sandbox import in_write_set
from app.tools.taskset import _tool_spec
from app.workspace.environment_plan import safe_text
from app.workspace.local_run import LocalRunError, ServiceConfig, inside

DEPENDENCY_FIELDS = {"dependencies", "devDependencies", "optionalDependencies", "peerDependencies"}


class EnvironmentToolset:
    def __init__(self, environment):
        self.environment = environment
        self.repairs = 0
        configuration_schema = DevelopmentEnvironmentPlan.model_json_schema()
        configuration_schema.pop("$defs", None)
        configuration_schema["properties"]["targets"]["items"] = EnvironmentTarget.model_json_schema()
        self.specs = [
            _tool_spec("inspect_environment", "Inspect redacted manifests, available toolchains and permissions.", {}, []),
            _tool_spec(
                "prepare_environment", "Submit an evidence-backed language and dependency plan BEFORE fixed installation and verification.",
                {"configuration": configuration_schema}, ["configuration"],
            ),
            _tool_spec("verify_environment", "Verify real dependencies and interpreter in this worktree.", {}, []),
            _tool_spec(
                "repair_dependency_manifest",
                "Repair an existing dependency manifest inside the approved task write_set, without changing scripts or other metadata.",
                {"path": {"type": "string"}, "content": {"type": "string"}}, ["path", "content"],
            ),
        ]

    def inspect(self):
        env = self.environment
        env.check()
        remaining = 48000
        manifests = {}
        for path in env.manifests():
            text = safe_text(path.read_text(encoding="utf-8-sig"), env.session.secrets)
            manifests[path.relative_to(env.root).as_posix()] = text[:remaining]
            remaining = max(0, remaining - len(text))
        source = env.evidence()
        remaining = 16000
        snippets = []
        for item in source["evidence"]:
            if item["path"] in manifests or not remaining:
                continue
            snippets.append({**item, "content": item["content"][:remaining], "truncated": item["truncated"] or len(item["content"]) > remaining})
            remaining = max(0, remaining - len(item["content"]))
        source["context_truncated"] |= len(snippets) < len(source["evidence"])
        source["evidence"] = snippets
        result = {
            "workspace": env.root.relative_to(env.project_root).as_posix(),
            "manifests": manifests,
            "source": source,
            "approved_tasks": [
                {key: task["card"].get(key) for key in ("code", "title", "description", "outputs")}
                for task in env.run.tasks.values()
            ],
            "target_evidence": env.target_evidence(),
            "supported_development_runtimes": ["python", "node", "static"],
            "configuration": env.configuration.model_dump() if env.configuration else None,
            "acceptance_commands": [[safe_text(arg, env.session.secrets) for arg in cmd] for cmd in env.commands()],
            "toolchains": {name: bool(shutil.which(name)) for name in ("node", "npm", "uv", "go", "cargo", "dotnet", "mvn", "php")},
            "repair_write_set": env.task["card"]["write_set"] if env.task else [],
            "limits": {"install_attempts_remaining": 3 - env.attempts, "repair_attempts_remaining": 3 - self.repairs},
            "permissions": ["inspect", "install_declared_project_dependencies", "verify", "repair_approved_dependency_manifest"],
        }
        return env.redacted(result)

    async def execute(self, name: str, arguments: dict[str, Any] | None):
        env = self.environment
        await env.authorize()
        args = arguments or {}
        if name not in {spec["function"]["name"] for spec in self.specs}:
            return {"ok": False, "denied": True, "error": "未授予此环境工具权限"}
        expected = {
            "repair_dependency_manifest": {"path", "content"}, "prepare_environment": {"configuration"},
        }.get(name, set())
        if not isinstance(args, dict) or set(args) - expected:
            return {"ok": False, "denied": True, "error": "环境工具不接受命令、额外参数或提权选项"}
        try:
            if name == "inspect_environment":
                return {"ok": True, **self.inspect()}
            if name == "prepare_environment":
                if "configuration" not in args:
                    raise LocalRunError("必须先识别项目语言并提供 configuration，不能默认安装 Python")
                env.select(args["configuration"])
                await env.install()
            elif name == "verify_environment":
                await env.verify()
            else:
                self.repair(args)
            await env.authorize()
            return {"ok": True, "verified": env.verified_hash == env.fingerprint()}
        except (LocalRunError, OSError, ValueError) as exc:
            env.note_failure(exc)
            if name == "prepare_environment" and env.attempts:
                env.bench.emit(env.run, "automation.environment_agent", env.run.id, {
                    "role": "environment_planner", "workspace": env.workspace, "repair": True,
                })
            result = {"ok": False, "error": env.error(exc)}
            if env.last_environment_timeout:
                result["failure"] = dict(env.last_environment_timeout)
            return result

    def repair(self, args):
        env = self.environment
        env.check()
        self.repairs += 1
        if self.repairs > 3:
            raise LocalRunError("依赖清单修复已达到三次上限")
        rel, content = args.get("path"), args.get("content")
        if not isinstance(rel, str) or not isinstance(content, str) or len(content.encode()) > 128 * 1024:
            raise LocalRunError("依赖修复必须提供有界文本和项目内相对路径")
        path = inside(env.root, rel)
        if (
            not env.task or not in_write_set(path, env.root, env.task["card"]["write_set"])
            or path not in env.manifests()
            or path.name not in {"package.json", "requirements.txt", "requirements-dev.txt", "pyproject.toml"}
            or path.relative_to(env.root).as_posix().startswith("environment/")
        ):
            raise LocalRunError("只允许修复当前任务已批准写集内的现有依赖清单")
        old = path.read_text(encoding="utf-8-sig")
        if path.name == "package.json":
            before, after = json.loads(old), json.loads(content)
            if not isinstance(before, dict) or not isinstance(after, dict) or {
                key: value for key, value in before.items() if key not in DEPENDENCY_FIELDS
            } != {key: value for key, value in after.items() if key not in DEPENDENCY_FIELDS}:
                raise LocalRunError("环境权限不能修改 npm 脚本、入口或非依赖字段")
            for key in DEPENDENCY_FIELDS:
                values = after.get(key, {})
                if not isinstance(values, dict) or len(values) > 300:
                    raise LocalRunError("npm 依赖声明无效")
                for name, value in values.items():
                    if not re.fullmatch(r"(?:@[a-z0-9._-]+/)?[a-z0-9][a-z0-9._-]*", name) or not isinstance(value, str):
                        raise LocalRunError("npm 依赖名称或版本无效")
                    if isinstance(before.get(key), dict) and before[key].get(name) == value:
                        continue
                    if value.startswith("file:"):
                        target = (path.parent / value[5:]).resolve()
                        if not target.is_relative_to(env.root) or not target.is_dir() or target == env.root:
                            raise LocalRunError("本地依赖必须位于当前工作区内")
                    elif not re.fullmatch(r"[A-Za-z0-9*^~<>=|.+ -]{1,160}", value):
                        raise LocalRunError("新增 npm 依赖仅允许注册表版本或项目内 file 依赖")
        elif path.name == "pyproject.toml":
            before, after = tomllib.loads(old), tomllib.loads(content)
            if not isinstance(after.get("project"), dict) or not isinstance(before.get("project"), dict):
                raise LocalRunError("只允许修复已有 project.dependencies")
            dependencies = after["project"].pop("dependencies", [])
            before["project"].pop("dependencies", None)
            if before != after or not isinstance(dependencies, list):
                raise LocalRunError("环境权限只能修改 project.dependencies")
            ServiceConfig(name="check", runtime="python", packages=dependencies)
        else:
            original = set(old.splitlines())
            for line in content.splitlines():
                value = line.strip()
                if value and not value.startswith("#") and line not in original:
                    ServiceConfig(name="check", runtime="python", packages=[value])
        env.verified_hash = None
        env.installed_hash = None
        env.bench._automation_environment_cache.pop(str(env.root), None)
        path.write_text(content, encoding="utf-8")
        env.bench.emit(env.run, "automation.environment_manifest_repaired", env.run.id, {
            "role": "environment_planner", "task_code": env.task["card"]["code"],
            "path": path.relative_to(env.root).as_posix(),
        })

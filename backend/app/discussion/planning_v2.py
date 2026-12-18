"""Leader planning v2 pipeline for approved discussion projects.

This module is deliberately self-contained: prompts are loaded verbatim from
``prompts/discussion_p4/planning_v2`` (never copied into code), each stage has
its own strict output schema, completed results are cached by input digest in
``run.artifacts["planning_v2"]`` and version snapshots are written next to the
run for audit.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Any, Callable, Iterable

from pydantic import BaseModel, ValidationError

from app.bots.chat import system_prompt
from app.bots.registry import BotNotFound, BotRegistry
from app.discussion.driver import _call, _extract_json, _load_bot_context
from app.discussion.requirement_scope import adopted_scope, scope_digest, scope_prompt_payload
from app.discussion.session_store import DiscussionSessionStore
from app.docs.checks import (
    _known_plan_sources,
    check_task_acceptance,
)
from app.errors import ValidationFailed
from app.execution.baseline import hash_artifact
from app.schemas import planning_v2 as schemas  # noqa: F401
from app.schemas.docs import DesignDoc, SpecDoc, TaskCard, TaskGraph, WorkPackage
from app.schemas.planning_v2 import (
    TECHNICAL_REVIEW_CATEGORIES,
    PackageAssignment,
    PackagesOutput,
    PackageTasksOutput,
    ProductReviewOutput,
    RepairOutput,
    StrategyOutput,
    TechnicalReviewOutput,
    UnderstandingOutput,
    canonical_technical_category,
)
from app.settings import PROMPTS_DIR, load_profile
from app.storage.models import ProjectMembershipRow
from app.workspace.atomic import write_text_atomic
from app.workspace.environment_plan import source_evidence

logger = logging.getLogger(__name__)

REPOSITORY_ANALYSIS_QUESTION = "是否允许 Leader 只读分析当前项目？"
REPOSITORY_ANALYSIS_INCLUDED_SCOPE = [
    "项目目录结构",
    "技术栈/依赖",
    "相关业务模块",
    "接口定义",
    "测试配置",
]
REPOSITORY_ANALYSIS_EXCLUDED_SCOPE = ["密钥", "敏感配置", "无关私有文件"]
REPOSITORY_ANALYSIS_SCOPE_VERSION = "readonly-repository-analysis-v1"


def repository_analysis_policy() -> dict[str, Any]:
    return {
        "question": REPOSITORY_ANALYSIS_QUESTION,
        "included_scope": list(REPOSITORY_ANALYSIS_INCLUDED_SCOPE),
        "excluded_scope": list(REPOSITORY_ANALYSIS_EXCLUDED_SCOPE),
        "scope_version": REPOSITORY_ANALYSIS_SCOPE_VERSION,
    }


def _session_repository_authorization(record: Any) -> dict[str, Any]:
    raw = getattr(record, "repository_analysis_authorization", None)
    return copy.deepcopy(raw) if isinstance(raw, dict) and raw else {}


async def _repository_authorization_for_record(
    bench: Any, run: Any, record: Any
) -> dict[str, Any]:
    authorization = _session_repository_authorization(record)
    session_id = str(getattr(record, "session_id", "") or "")
    if not session_id:
        session_id = str((getattr(run, "artifacts", None) or {}).get("discussion_session_id") or "")
    if session_id and hasattr(bench, "db_session"):
        try:
            async with bench.db_session() as session:
                fresh = await DiscussionSessionStore(session).get(session_id)
            fresh_authorization = _session_repository_authorization(fresh)
            # Persisted session authorization is authoritative; fall back to the
            # in-memory record only when no persisted choice exists.
            if fresh_authorization or not authorization:
                authorization = fresh_authorization
        except Exception:  # noqa: BLE001 - direct library callers may not persist
            pass
    return authorization


PROMPT_DIR = Path(PROMPTS_DIR) / "discussion_p4" / "planning_v2"
PROMPT_FILES = {
    "01": "01_common.md",
    "02": "02_understanding.md",
    "03": "03_strategy.md",
    "04": "04_packages.md",
    "05": "05_tasks.md",
    "06": "06_product_review.md",
    "07": "07_technical_review.md",
    "08": "08_repair.md",
}
DEFAULT_TIMEOUT_SECONDS = 900.0
STAGE_LABELS = {
    "02": "项目理解与需求核对",
    "03": "技术分析与协作策略",
    "04": "划分工作包",
    "05": "任务拆解",
    "06": "产品评审",
    "07": "技术评审",
    "08": "计划返修",
}
STAGE_FILES = {key: value for key, value in PROMPT_FILES.items() if key != "01"}
STAGE_MODELS: dict[str, type[BaseModel]] = {
    "02": UnderstandingOutput,
    "03": StrategyOutput,
    "04": PackagesOutput,
    "05": PackageTasksOutput,
    "06": ProductReviewOutput,
    "07": TechnicalReviewOutput,
    "08": RepairOutput,
}
STAGE_PROMPT_NAMES = {
    "understanding": "02",
    "strategy": "03",
    "packages": "04",
    "tasks": "05",
    "product_review": "06",
    "technical_review": "07",
    "repair": "08",
}
STAGE_OPERATIONS = {
    "02": "understanding",
    "03": "strategy",
    "04": "packages",
    "05": "tasks",
    "06": "product_review",
    "07": "technical_review",
    "08": "repair",
}
ACCEPTANCE_REF = re.compile(r"\bAC-\d{3,}\b")
PATH_TOKEN = re.compile(r"(?:[A-Za-z0-9_.\-]+/)+[A-Za-z0-9_.\-]+|\b[A-Za-z_\-][A-Za-z0-9_\-]*\.[A-Za-z][A-Za-z0-9]{0,7}\b")
# Dotted identifiers such as ``repository_evidence.files`` are object field
# references, not repository paths. A slash or a known file suffix is required.
_REPO_PATH_EXTENSIONS = {
    "py", "pyi", "js", "jsx", "ts", "tsx", "mjs", "cjs", "json", "jsonl", "md", "txt",
    "yaml", "yml", "toml", "ini", "cfg", "conf", "html", "htm", "css", "scss", "sass",
    "less", "vue", "svelte", "sh", "bash", "zsh", "sql", "xml", "csv", "lock", "env",
    "gitignore", "dockerfile", "makefile", "test", "spec", "rst", "go", "rs", "java",
    "kt", "swift", "rb", "php", "c", "h", "cpp", "hpp", "cs",
}
SOURCE_FORMAT_HINT = (
    "sources 每项只填写一个真实编号（需求如 F1、设计模块如 M1、接口如 C1），"
    "不能填写验收编号 AC-xxx、工作包编号 W...、任务编号或中文说明，"
    "不要加 SPEC:/DESIGN: 前缀，也不要把多个编号合并在一个字符串里"
)
EMPTY_REPO_CLAIMS = (
    "仓库为空",
    "空仓库",
    "没有任何文件",
    "没有已有代码",
    "没有任何已有代码",
    "项目为空",
    "empty repo",
    "empty repository",
)


class PlanningSetupError(ValidationFailed):
    """Missing prompt/reviewer/configuration prevents v2 planning from running."""


@dataclass
class PromptBundle:
    texts: dict[str, str]
    versions: dict[str, dict[str, Any]]

    def system_for(self, role_prefix: str, stage_code: str) -> str:
        return "\n\n".join(
            [role_prefix, self.texts["01"].rstrip(), self.texts[stage_code].rstrip()]
        )


@dataclass
class RoleContext:
    bot: Any
    memory: list[dict]
    files_text: str

    def role_version(self) -> dict[str, Any]:
        bot = self.bot
        return {
            "bot_id": bot.bot_id,
            "display_name": bot.display_name,
            "role_template": bot.role_template,
            "provider_ref": bot.provider_ref,
            "model": bot.model,
            "slot": bot.slot,
            "primary_dimension": bot.primary_dimension,
            "memory_sha256": hash_artifact(self.memory or []),
            "files_sha256": hashlib.sha256((self.files_text or "").encode("utf-8")).hexdigest(),
        }

    def system_prefix(self) -> str:
        return system_prompt(self.bot, self.memory, self.files_text)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _prompt_version(text: str) -> int | None:
    match = re.search(r"<!--\s*version:\s*(\d+)\s*-->", text)
    return int(match.group(1)) if match else None


def load_prompt_bundle() -> PromptBundle:
    """Load the finalized prompt files verbatim from disk."""
    texts: dict[str, str] = {}
    versions: dict[str, dict[str, Any]] = {}
    for code, filename in PROMPT_FILES.items():
        path = PROMPT_DIR / filename
        if not path.is_file():
            raise PlanningSetupError(f"缺少规划 v2 提示词文件: {path}")
        raw = path.read_bytes()
        text = raw.decode("utf-8")
        texts[code] = text
        versions[code] = {
            "file": str(path.relative_to(PROMPT_DIR.parents[2]))
            if path.is_relative_to(PROMPT_DIR.parents[2])
            else str(path),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "version": _prompt_version(text),
        }
    return PromptBundle(texts=texts, versions=versions)


def effective_planning_version(record: Any, run: Any) -> int:
    """Resolve the planning version, failing closed on mixed/unsupported values."""
    raw_run = (getattr(run, "artifacts", None) or {}).get("planning_version")
    raw_session = getattr(record, "planning_version", 1)
    values: list[int] = []
    for raw in (raw_run, raw_session):
        if raw in (None, ""):
            continue
        try:
            values.append(int(raw))
        except (TypeError, ValueError):
            raise ValidationFailed("规划版本配置无效")
    if not values:
        return 1
    if len(set(values)) > 1:
        raise ValidationFailed("运行与讨论会话绑定的规划版本不一致，禁止混用旧版与新版规划")
    version = values[0]
    if version not in {1, 2}:
        raise ValidationFailed(f"不支持的规划版本: {version}")
    return version


def effective_planning_protocol(record: Any, run: Any) -> str:
    """Resolve 1 / 2 / 2.1. 2.1 is explicit and never the default."""
    raw_run = (getattr(run, "artifacts", None) or {}).get("planning_protocol")
    raw_session = getattr(record, "planning_protocol", "") or ""
    values: list[str] = []
    for raw in (raw_run, raw_session):
        if raw in (None, ""):
            continue
        text = str(raw).strip()
        if text not in {"1", "2", "2.1"}:
            raise ValidationFailed("规划协议版本配置无效")
        values.append(text)
    if len(set(values)) > 1:
        raise ValidationFailed("运行与讨论会话绑定的规划协议不一致，禁止混用")
    version = effective_planning_version(record, run)
    if not values:
        return str(version)
    protocol = values[0]
    if protocol == "2.1":
        if version != 2:
            raise ValidationFailed("Planning V2.1 只能在规划版本 2 上显式启用")
        return protocol
    if protocol != str(version):
        raise ValidationFailed("运行与讨论会话绑定的规划版本不一致，禁止混用旧版与新版规划")
    return protocol


def _limits(bench: Any, run: Any = None) -> dict[str, Any]:
    source = None
    if run is not None:
        source = ((getattr(run, "limits", None) or {}).get("plan"))
    if not isinstance(source, dict):
        source = (getattr(bench, "limits", None) or {}).get("plan") or {}
    plan = copy.deepcopy(source)
    plan.setdefault("capacity_points", 600)
    plan.setdefault("max_write_files", 8)
    plan.setdefault("max_points_per_task", 8)
    plan.setdefault("min_work_packages", 3)
    plan.setdefault("max_work_packages", 10)
    plan.setdefault("max_tasks_per_package", 25)
    plan.setdefault("max_repair_rounds", 2)
    plan.setdefault("format_retries", 2)
    plan.setdefault("validation_retries", 2)
    plan.setdefault("parallel_packages", 4)
    plan.setdefault("planning_review_timeout_s", DEFAULT_TIMEOUT_SECONDS)
    plan.setdefault("planning_stage_timeout_s", DEFAULT_TIMEOUT_SECONDS)
    return plan


def _model_config_identifier(bench: Any, slots: Iterable[str]) -> dict[str, Any]:
    models = getattr(getattr(bench, "gateway", None), "models", None)
    config: dict[str, Any] = {
        "provider": getattr(models, "provider", ""),
        "base_url": getattr(models, "base_url", ""),
        "slots": {},
    }
    slots_map = getattr(models, "slots", None) or {}
    for slot_name in sorted(set(slots)):
        cfg = slots_map.get(slot_name) if isinstance(slots_map, dict) else getattr(slots_map, slot_name, None)
        if cfg is None:
            continue
        config["slots"][slot_name] = {
            "model": cfg.model,
            "temperature": cfg.temperature,
            "max_tokens": cfg.max_tokens,
            "fallback": cfg.fallback,
            "json_mode": cfg.json_mode,
            "extra_body": cfg.extra_body,
        }
    return config


# ---------------------------------------------------------------------------
# Acceptance index


def _approved_version(record: Any, spec: SpecDoc) -> dict[str, Any]:
    package = getattr(record, "decision_package", None)
    return {
        "decision_id": getattr(package, "decision_id", ""),
        "decision_sha256": getattr(package, "sha256", ""),
        "spec_sha256": hash_artifact(spec.model_dump()),
        "approved_scope_version": getattr(record, "adopted_scope_version", None),
    }


def build_acceptance_index(spec: SpecDoc, record: Any) -> list[dict[str, Any]]:
    """Allocate a stable index per acceptance criterion, separate from sources."""
    version = _approved_version(record, spec)
    rows: list[dict[str, Any]] = []
    seq = 0
    for group_kind, items in (("功能", spec.features), ("非功能", spec.nonfunc)):
        for item in items:
            manual = list(item.manual or [])
            for original_seq, text in enumerate(item.acceptance, start=1):
                seq += 1
                flag = bool(manual[original_seq - 1]) if original_seq - 1 < len(manual) else False
                rows.append(
                    {
                        "index": f"AC-{seq:03d}",
                        "requirement_code": item.code,
                        "requirement_kind": item.kind or group_kind,
                        "requirement_title": item.title,
                        "priority": item.priority,
                        "original_seq": original_seq,
                        "text": text,
                        "manual": flag,
                        "approved_version": version,
                    }
                )
    return rows


# ---------------------------------------------------------------------------
# Authorized repository evidence


def _redact_value(value: Any) -> Any:
    from app.execution.trace_log import redact_text

    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _redact_value(item) for key, item in value.items()}
    return value


async def collect_repository_evidence(bench: Any, run: Any, record: Any) -> dict[str, Any]:
    """Only use authorization-granted, redacted, read-only evidence.

    Without explicit authorization we must not inspect the project repository or
    run commands; the result is an explicit ``unknown`` marker (not ``[]`` which
    could be misread as an empty repository).  Authorization can come from the
    persisted session choice (normal product flow), an explicit run flag, or
    test-injected ``authorized_repo_evidence``.
    """
    artifacts = getattr(run, "artifacts", None) or {}
    planned = artifacts.get("authorized_repo_evidence")
    authorized_flag = bool(artifacts.get("planning_repo_evidence_authorized"))
    if isinstance(planned, dict):
        if planned.get("authorized") is False and not authorized_flag:
            planned = None
        elif planned.get("status") in {"unauthorized", "unknown"} and not authorized_flag:
            planned = None
        else:
            source = _redact_value(copy.deepcopy(planned))
            source.pop("api_key", None)
            source["authorized"] = True
            source["status"] = "authorized"
            source.setdefault("version", hash_artifact(source))
            source.setdefault("files", [])
            source.setdefault("evidence", [])
            return source

    authorization = await _repository_authorization_for_record(bench, run, record)
    if authorization:
        run.artifacts["repository_analysis_authorization"] = copy.deepcopy(authorization)
    session_authorized = bool(authorization.get("authorized"))
    if not session_authorized and not authorized_flag:
        declined = authorization.get("decision") == "declined"
        return {
            "status": "unknown",
            "authorized": False,
            "version": "unknown:unauthorized",
            "files": [],
            "evidence": [],
            "authorization": copy.deepcopy(authorization),
            "note": (
                "用户已拒绝 Leader 只读分析当前项目，仓库内容未知；不得声称仓库为空或已有实现。"
                if declined
                else "未授权读取用户仓库，仓库是否存在、是否为空及其内容均未知。"
                "不得声称仓库为空，也不得声称已有实现。"
            ),
        }
    authorization_meta = {
        key: copy.deepcopy(authorization.get(key))
        for key in (
            "authorized",
            "decision",
            "authorized_by",
            "authorized_at",
            "reason",
            "question",
            "included_scope",
            "excluded_scope",
            "scope_version",
        )
        if key in authorization
    } if session_authorized else {}
    # Explicit authorization was granted. Read only the managed project
    # repository and return bounded, redacted evidence.
    try:
        projects = getattr(bench, "projects", {}) or {}
        project = projects.get(getattr(run, "project_id", ""))
        if not project or not project.get("repo_path"):
            return {
                "status": "unknown",
                "authorized": True,
                "version": "unknown:no-repo",
                "files": [],
                "evidence": [],
                "authorization": authorization_meta,
                "note": "已授权但未找到项目仓库路径，内容未知。",
            }
        raw = await asyncio.to_thread(source_evidence, Path(project["repo_path"]))
        files = sorted(str(item) for item in raw.get("files") or [])
        evidence = _redact_value(list(raw.get("evidence") or []))
        repository_version = str(raw.get("fingerprint") or hash_artifact(evidence))
        version = (
            hash_artifact(
                {"repository_fingerprint": repository_version, "authorization": authorization_meta}
            )
            if authorization_meta
            else repository_version
        )
        result = {
            "status": "authorized",
            "authorized": True,
            "version": version,
            "files": files,
            "evidence": evidence,
            "toolchains": raw.get("toolchains") or {},
            "python_version": raw.get("python_version") or "",
            "context_truncated": bool(raw.get("context_truncated")),
        }
        if authorization_meta:
            result["authorization"] = authorization_meta
        return result
    except Exception as exc:  # noqa: BLE001 - fail closed with unknown, never invent
        logger.warning("authorized repository evidence unavailable: %s", type(exc).__name__)
        return {
            "status": "unknown",
            "authorized": True,
            "version": "unknown:unreadable",
            "files": [],
            "evidence": [],
            "authorization": authorization_meta,
            "note": "已授权但仓库证据读取失败，内容未知。",
        }


def _repository_evidence_version(evidence: dict[str, Any]) -> str:
    return str(evidence.get("version") or "unknown")


# ---------------------------------------------------------------------------
# Reviewer resolution and manifest


def _role_kind(bot: Any) -> str:
    role = str(getattr(bot, "role_template", "") or "").strip().lower()
    name = str(getattr(bot, "display_name", "") or "").lower()
    dimension = getattr(bot, "primary_dimension", None)
    blob = f"{role} {name}"
    if any(word in blob for word in ("产品", "product", "pm")) or dimension in {"value"}:
        return "product"
    if any(word in blob for word in ("技术", "tech", "架构", "architect")) or dimension in {"feasibility"}:
        return "technical"
    if any(word in blob for word in ("qa", "test", "测试")) or dimension == "testability":
        return "technical"
    if any(word in blob for word in ("backend", "coder", "developer", "dev", "开发", "后端")):
        return "technical"
    return "other"


async def resolve_reviewers(bench: Any, record: Any, load_context: bool = True) -> dict[str, RoleContext]:
    """Resolve the two independent planning reviewers.

    Explicit session bindings win; otherwise active project-member bots are
    matched by role template / primary dimension.  Missing roles are a hard
    configuration error -- we never simulate a pass.
    """
    async with bench.db_session() as session:
        rows = list(
            (
                await session.execute(
                    __import__("sqlalchemy").select(ProjectMembershipRow).where(
                        ProjectMembershipRow.project_id == record.project_id
                    )
                )
            ).scalars()
        )
        membership_ids = [row.bot_id for row in rows]
        registry = BotRegistry(session)
        bots: list[Any] = []
        for bot_id in membership_ids:
            try:
                bot = await registry.get(bot_id)
            except BotNotFound:
                continue
            if getattr(bot, "status", "active") == "active":
                bots.append(bot)
    leader_id = str(getattr(record, "leader_bot_id", "") or "")
    by_id = {bot.bot_id: bot for bot in bots}
    explicit = getattr(record, "execution_snapshot", None) or {}
    reviewers_conf = explicit.get("planning_reviewers") if isinstance(explicit, dict) else {}
    product_id = str(getattr(record, "planning_product_reviewer_bot_id", "") or "")
    technical_id = str(getattr(record, "planning_technical_reviewer_bot_id", "") or "")
    if isinstance(reviewers_conf, dict):
        product_id = product_id or str(reviewers_conf.get("product_bot_id") or reviewers_conf.get("product") or "")
        technical_id = technical_id or str(
            reviewers_conf.get("technical_bot_id") or reviewers_conf.get("technical") or ""
        )
    product = by_id.get(product_id) if product_id else None
    if product_id and product is None:
        raise PlanningSetupError(f"指定的产品评审角色不存在、非项目成员或已归档: {product_id}")
    technical = by_id.get(technical_id) if technical_id else None
    if technical_id and technical is None:
        raise PlanningSetupError(f"指定的技术评审角色不存在、非项目成员或已归档: {technical_id}")
    candidates = [
        bot
        for bot in sorted(bots, key=lambda item: (item.role_template, item.display_name, item.bot_id))
        if bot.bot_id != leader_id
    ]
    if product is None:
        product_candidates = [bot for bot in candidates if _role_kind(bot) == "product"]
        if not product_candidates:
            raise PlanningSetupError(
                "缺少产品评审角色：请为项目添加产品/PM 角色的参与 Bot，或在会话中指定产品评审角色"
            )
        product = product_candidates[0]
    if technical is None:
        technical_candidates = [
            bot
            for bot in candidates
            if bot.bot_id != product.bot_id and _role_kind(bot) == "technical"
        ]
        if not technical_candidates:
            raise PlanningSetupError(
                "缺少技术评审角色：请为项目添加技术/开发/测试角色的参与 Bot，或在会话中指定技术评审角色"
            )
        technical = technical_candidates[0]
    if product.bot_id == leader_id or technical.bot_id == leader_id:
        raise PlanningSetupError("评审角色不能由 Leader 兼任")
    if product.bot_id == technical.bot_id:
        raise PlanningSetupError("产品评审与技术评审必须是两个独立角色")
    result: dict[str, RoleContext] = {}
    if load_context:
        _, product_memory, product_files = await _load_bot_context(bench, record, product.bot_id)
        _, technical_memory, technical_files = await _load_bot_context(bench, record, technical.bot_id)
        result["product"] = RoleContext(product, product_memory, product_files)
        result["technical"] = RoleContext(technical, technical_memory, technical_files)
    else:
        result["product"] = RoleContext(product, [], "")
        result["technical"] = RoleContext(technical, [], "")
    return result


def _manifest(
    *,
    run: Any,
    record: Any,
    spec: SpecDoc,
    design: DesignDoc,
    leader: RoleContext,
    reviewers: dict[str, RoleContext],
    prompts: PromptBundle,
    limits: dict[str, Any],
    repository_evidence: dict[str, Any],
    bench: Any,
) -> dict[str, Any]:
    package = getattr(record, "decision_package", None)
    slots = [leader.bot.slot, reviewers["product"].bot.slot, reviewers["technical"].bot.slot]
    approved_spec = str(getattr(package, "body_md", "") or "")
    manifest = {
        "schema_version": 1,
        "planning_version": 2,
        "approved_document_sha256": {
            "decision_package": str(getattr(package, "sha256", "") or ""),
            "approved_specification": hashlib.sha256(approved_spec.encode("utf-8")).hexdigest(),
            "spec": hash_artifact(spec.model_dump()),
            "design": hash_artifact(design.model_dump()),
        },
        "approved_scope": {
            "version": getattr(record, "adopted_scope_version", None),
            "digest": scope_digest(adopted_scope(record)) if adopted_scope(record) is not None else "",
        },
        "role_versions": {
            "leader": leader.role_version(),
            "product_reviewer": reviewers["product"].role_version(),
            "technical_reviewer": reviewers["technical"].role_version(),
        },
        "prompt_versions": prompts.versions,
        "model_config": _model_config_identifier(bench, slots),
        "policy_limits": limits,
        "authorized_repo_evidence_version": _repository_evidence_version(repository_evidence),
        "authorized_repo_evidence_authorized": bool(repository_evidence.get("authorized")),
    }
    return manifest


def _manifest_digest(manifest: dict[str, Any]) -> str:
    return hash_artifact(manifest)


async def _build_planning_manifest_snapshot(
    bench: Any,
    run: Any,
    record: Any,
    *,
    spec: SpecDoc,
    design: DesignDoc,
    protocol: str | None = None,
) -> dict[str, Any]:
    limits = _limits(bench, run)
    if protocol is None:
        protocol = effective_planning_protocol(record, run)
    if protocol == "2.1":
        from app.discussion.planning_v2_1 import PROTOCOL_NOTE, load_prompt_bundle_v21

        prompts = load_prompt_bundle_v21()
    else:
        prompts = load_prompt_bundle()
    leader_bot, leader_memory, leader_files = await _load_bot_context(
        bench, record, record.leader_bot_id
    )
    leader = RoleContext(leader_bot, leader_memory, leader_files)
    reviewers = await resolve_reviewers(bench, record)
    repository_evidence = await collect_repository_evidence(bench, run, record)
    manifest = _manifest(
        run=run,
        record=record,
        spec=spec,
        design=design,
        leader=leader,
        reviewers=reviewers,
        prompts=prompts,
        limits=limits,
        repository_evidence=repository_evidence,
        bench=bench,
    )
    if protocol == "2.1":
        manifest["planning_protocol"] = "2.1"
        manifest["protocol_note_sha256"] = hashlib.sha256(PROTOCOL_NOTE.encode("utf-8")).hexdigest()
    return {
        "manifest": manifest,
        "manifest_digest": _manifest_digest(manifest),
        "prompts": prompts,
        "leader": leader,
        "reviewers": reviewers,
        "repository_evidence": repository_evidence,
        "limits": limits,
    }


# ---------------------------------------------------------------------------
# Blockers and helpers


def blockers_from_errors(stage: str, errors: Iterable[str]) -> list[dict[str, Any]]:
    rows = []
    for index, error in enumerate(errors):
        rows.append(
            {
                "code": f"{stage}-{index + 1}",
                "evidence": [str(error)],
                "impact": f"{STAGE_LABELS.get(stage, stage)}阶段无法继续，后续规划已被停止",
                "needed": "请修正证据指向的上游材料或计划内容后重试规划",
                "owner": "人工或对应上游责任方",
                "stage": stage,
                "resolution": "修正后在工作台确认重试；不会静默降级为旧版规划",
            }
        )
    return rows


def _blocker_dicts(output: BaseModel) -> list[dict[str, Any]]:
    return [item.model_dump() for item in getattr(output, "blockers", [])]


def _model_error_text(exc: ValidationError, *, root: str = "规划输出") -> list[str]:
    return [
        f"{'.'.join(str(part) for part in issue['loc']) or root}（{issue['type']}）"
        for issue in exc.errors(include_input=False, include_context=False, include_url=False)[:8]
    ]


# Structured-output diagnostics and recovery helpers.  Feedback is derived from
# the actual Pydantic JSON schema and validation errors so it stays in sync with
# the contracts instead of maintaining a second list of hard-coded constraints.

_DIAGNOSTIC_MAX_VALUE_CHARS = 240
_DIAGNOSTIC_MAX_FEEDBACK_ITEMS = 24
_DIAGNOSTIC_MAX_FEEDBACK_ITEM_CHARS = 1200
_DIAGNOSTIC_MAX_FEEDBACK_CHARS = 12000
_PREVIOUS_OUTPUT_MAX_CHARS = 12000


def _safe_diagnostic_text(value: Any, *, limit: int = _DIAGNOSTIC_MAX_VALUE_CHARS) -> str:
    redacted = _redact_value(value)
    if isinstance(redacted, str):
        text = redacted
    else:
        try:
            text = json.dumps(redacted, ensure_ascii=False, sort_keys=True, default=str)
        except Exception:  # noqa: BLE001
            text = str(redacted)
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 12)] + "…(已截断)"


def _safe_actual_value(value: Any) -> Any:
    redacted = _redact_value(value)
    try:
        encoded = json.dumps(redacted, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        return _safe_diagnostic_text(redacted)
    if len(encoded) <= _DIAGNOSTIC_MAX_VALUE_CHARS:
        return redacted
    return _safe_diagnostic_text(redacted)


def _safe_previous_output(value: Any) -> Any:
    """Redacted, bounded previous output included only for retry correction."""
    redacted = _redact_value(value)
    try:
        encoded = json.dumps(redacted, ensure_ascii=False, separators=(",", ":"), default=str)
    except Exception:  # noqa: BLE001
        return _safe_diagnostic_text(redacted, limit=_PREVIOUS_OUTPUT_MAX_CHARS)
    if len(encoded) <= _PREVIOUS_OUTPUT_MAX_CHARS:
        return redacted
    return encoded[: _PREVIOUS_OUTPUT_MAX_CHARS - 40] + "…(内容过长已截断，请仅依据字段错误修正并重新输出完整 JSON)"


def _schema_deref(node: Any, root: dict[str, Any]) -> Any:
    seen = 0
    while isinstance(node, dict) and isinstance(node.get("$ref"), str) and seen < 12:
        ref = str(node["$ref"])
        if ref.startswith("#/$defs/"):
            node = (root.get("$defs") or {}).get(ref.rsplit("/", 1)[-1])
        elif ref.startswith("#/definitions/"):
            node = (root.get("definitions") or {}).get(ref.rsplit("/", 1)[-1])
        else:
            break
        seen += 1
    return node


def _schema_for_segment(
    node: Any, root: dict[str, Any], segment: str | int
) -> tuple[Any, Any]:
    resolved = _schema_deref(node, root)
    if not isinstance(resolved, dict):
        return None, None
    for union_key in ("anyOf", "oneOf"):
        branches = resolved.get(union_key)
        if isinstance(branches, list):
            for branch in branches:
                if not isinstance(branch, dict):
                    continue
                found, branch_node = _schema_for_segment(branch, root, segment)
                if found is not None:
                    return found, branch_node
            return None, resolved
    if isinstance(segment, int):
        items = resolved.get("items")
        if isinstance(items, dict):
            return items, resolved
        if isinstance(items, list) and 0 <= segment < len(items):
            return items[segment], resolved
        return None, resolved
    if isinstance(segment, str):
        properties = resolved.get("properties")
        if isinstance(properties, dict) and segment in properties:
            return properties[segment], resolved
        additional = resolved.get("additionalProperties")
        if isinstance(additional, dict):
            return additional, resolved
    return None, resolved


def _resolve_schema_path(
    schema: dict[str, Any], loc: tuple[Any, ...] | list[Any]
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, bool]:
    node: Any = schema
    parent: dict[str, Any] | None = None
    for position, segment in enumerate(loc):
        child, parent_node = _schema_for_segment(node, schema, segment)
        if child is None:
            resolved_parent = _schema_deref(parent_node, schema) if isinstance(parent_node, dict) else None
            return resolved_parent, parent, position < len(loc)
        node = child
        parent = _schema_deref(parent_node, schema) if isinstance(parent_node, dict) else None
    resolved = _schema_deref(node, schema)
    return resolved if isinstance(resolved, dict) else None, parent, True


def _schema_constraints(
    target: dict[str, Any] | None, parent: dict[str, Any] | None, root: dict[str, Any]
) -> dict[str, Any]:
    constraints: dict[str, Any] = {}
    resolved = _schema_deref(target, root) if target is not None else None
    if isinstance(resolved, dict):
        if isinstance(resolved.get("enum"), list):
            constraints["allowed_values"] = list(resolved["enum"])
        elif "const" in resolved:
            constraints["allowed_values"] = [resolved["const"]]
        if isinstance(resolved.get("type"), str):
            constraints["expected_type"] = resolved["type"]
        if isinstance(resolved.get("properties"), dict):
            constraints["allowed_fields"] = list(resolved["properties"].keys())
        if isinstance(resolved.get("required"), list):
            constraints["required_fields"] = list(resolved["required"])
        for schema_key, name in (
            ("minLength", "min_length"),
            ("maxLength", "max_length"),
            ("minItems", "min_items"),
            ("maxItems", "max_items"),
            ("minimum", "minimum"),
            ("maximum", "maximum"),
            ("exclusiveMinimum", "exclusive_minimum"),
            ("exclusiveMaximum", "exclusive_maximum"),
            ("minProperties", "min_properties"),
            ("maxProperties", "max_properties"),
        ):
            if schema_key in resolved and resolved[schema_key] is not None:
                constraints[name] = resolved[schema_key]
        if isinstance(resolved.get("pattern"), str):
            constraints["pattern"] = resolved["pattern"]
        branches = resolved.get("anyOf") or resolved.get("oneOf")
        if isinstance(branches, list):
            union_enums: list[Any] = []
            for branch in branches:
                branch_node = _schema_deref(branch, root)
                if isinstance(branch_node, dict):
                    if isinstance(branch_node.get("enum"), list):
                        union_enums.extend(branch_node["enum"])
                    elif "const" in branch_node:
                        union_enums.append(branch_node["const"])
            if union_enums:
                constraints["allowed_values"] = union_enums
    if isinstance(parent, dict):
        if "allowed_fields" not in constraints and isinstance(parent.get("properties"), dict):
            constraints["allowed_fields"] = list(parent["properties"].keys())
        if "required_fields" not in constraints and isinstance(parent.get("required"), list):
            constraints["required_fields"] = list(parent["required"])
    return constraints


def _issue_instruction(issue_type: str, constraints: dict[str, Any]) -> str:
    if issue_type == "literal_error":
        return (
            "请从 allowed_values 中选择一个符合实际内容的允许值，同时检查同一对象或数组中所有同名字段，"
            "保留已正确的编号和内容，重新输出完整 JSON。"
        )
    if issue_type == "missing":
        required = "、".join(str(item) for item in (constraints.get("required_fields") or [])[:20])
        suffix = f"（该对象必填字段：{required}）" if required else ""
        return f"请补充缺失的必填字段{suffix}，不得用空值占位，保留已正确内容并重新输出完整 JSON。"
    if issue_type == "extra_forbidden":
        fields = "、".join(str(item) for item in (constraints.get("allowed_fields") or [])[:30])
        suffix = f"（该对象允许字段：{fields}）" if fields else ""
        return f"请删除 schema 不允许的额外字段{suffix}，只保留声明的字段后重新输出完整 JSON。"
    if issue_type in {"list_type", "array_type", "tuple_type", "set_type"}:
        return "该字段必须是 JSON 数组（[]），不要输出对象、字符串或其他类型；按元素 schema 补全每一项。"
    if issue_type in {"dict_type", "model_type", "model_attributes_type"}:
        return "该字段必须是 JSON 对象（{}），不要把对象写成数组或字符串；按 schema 补齐必填字段。"
    if issue_type in {"string_too_short", "too_short"}:
        return "请补足内容或数组元素至最小长度限制，不要用无意义占位，保留已正确内容并重新输出完整 JSON。"
    if issue_type in {"string_too_long", "too_long"}:
        return "请精简至最大长度限制内，保留关键信息和全部必填字段后重新输出完整 JSON。"
    if issue_type in {"greater_than_equal", "greater_than", "less_than_equal", "less_than", "finite_number"}:
        return "请调整为允许范围内的数值，不得改变批准资料中的业务单位或规则；保留已正确内容并重新输出完整 JSON。"
    if issue_type in {"value_error", "assertion_error"}:
        return (
            "请按该字段约束修正取值；若校验与批准资料确实矛盾，请在相应说明字段列出两边依据，"
            "不得伪造证据、删除验收或改报业务阻塞。"
        )
    if issue_type in {"json_invalid", "json_type"}:
        return "请输出单个合法 JSON 对象，不要代码围栏、注释或解释文字。"
    return (
        "请按 field_path 和 expected_constraint 修正该字段，保留已正确的编号与内容，"
        "并重新输出完整 JSON。"
    )


def _schema_validation_issues(
    exc: ValidationError, *, schema: dict[str, Any], stage_code: str
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for raw in exc.errors(include_input=True, include_context=True, include_url=False):
        loc = list(raw.get("loc") or [])
        issue_type = str(raw.get("type") or "validation_error")
        path = ".".join(str(part) for part in loc) or stage_code
        target, parent, _resolved = _resolve_schema_path(schema, loc)
        constraints = _schema_constraints(target, parent, schema)
        issue: dict[str, Any] = {
            "stage": stage_code,
            "error_type": issue_type,
            "field_path": path,
        }
        if issue_type != "missing" and "input" in raw:
            issue["actual_value"] = _safe_actual_value(raw.get("input"))
        issue.update(constraints)
        message = str(raw.get("msg") or "")
        context = raw.get("ctx")
        if isinstance(context, dict) and context.get("error"):
            detail = str(context["error"])
            if detail and detail not in message:
                message = f"{message}: {detail}" if message else detail
        if message:
            issue["message"] = _safe_diagnostic_text(message, limit=300)
        issue["instruction"] = _issue_instruction(issue_type, constraints)
        results.append(issue)
    return results


def _schema_feedback_items(stage_code: str, issues: list[dict[str, Any]]) -> list[str]:
    return [json.dumps(issue, ensure_ascii=False, separators=(",", ":")) for issue in issues]


def _diagnostic_issue_rows(issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for issue in issues[: _DIAGNOSTIC_MAX_FEEDBACK_ITEMS]:
        row = {
            key: value
            for key, value in issue.items()
            if key
            in {
                "stage",
                "error_type",
                "field_path",
                "actual_value",
                "allowed_values",
                "allowed_fields",
                "required_fields",
                "expected_type",
                "min_length",
                "max_length",
                "min_items",
                "max_items",
                "minimum",
                "maximum",
                "message",
                "instruction",
            }
        }
        if isinstance(row.get("allowed_values"), list):
            row["allowed_values"] = row["allowed_values"][:30]
        rows.append(row)
    return rows


def _business_issue_rows(stage_code: str, errors: Iterable[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for error in list(errors)[: _DIAGNOSTIC_MAX_FEEDBACK_ITEMS]:
        text = str(error)
        field_match = re.search(r"（字段 ([^；）]+)", text)
        rows.append(
            {
                "stage": stage_code,
                "error_type": "business_validation",
                "field_path": field_match.group(1).strip() if field_match else "",
                "message": _safe_diagnostic_text(text, limit=500),
                "instruction": "请按错误项中的字段路径与格式/编号要求逐条修正，保留已正确的编号和内容，不得删除验收或伪造引用。",
            }
        )
    return rows


def _limit_feedback(items: Iterable[str]) -> list[str]:
    raw = list(dict.fromkeys(str(item) for item in items))
    selected = raw[: _DIAGNOSTIC_MAX_FEEDBACK_ITEMS]
    if len(raw) > len(selected):
        selected.append(f"…另有 {len(raw) - len(selected)} 项同类问题未展开，请同样按 schema 与批准资料处理。")
    limited: list[str] = []
    total = 0
    for item in selected:
        text = item
        if len(text) > _DIAGNOSTIC_MAX_FEEDBACK_ITEM_CHARS:
            text = text[: _DIAGNOSTIC_MAX_FEEDBACK_ITEM_CHARS - 12] + "…(已截断)"
        if limited and total + len(text) > _DIAGNOSTIC_MAX_FEEDBACK_CHARS:
            limited.append("…反馈内容已达长度上限，请优先修正以上字段并对照 schema 检查其余字段。")
            break
        limited.append(text)
        total += len(text)
    return limited


def _feedback_snapshot(feedback: Iterable[str]) -> list[str]:
    raw = [str(item) for item in feedback]
    rows = [_safe_diagnostic_text(item, limit=500) for item in raw[: _DIAGNOSTIC_MAX_FEEDBACK_ITEMS]]
    if len(raw) > _DIAGNOSTIC_MAX_FEEDBACK_ITEMS:
        rows.append("…其余反馈项已在长度上限内省略")
    return rows


def _error_fingerprint(issues: list[dict[str, Any]]) -> str:
    signature = []
    for issue in issues:
        if issue.get("error_type") == "business_validation":
            signature.append(("business_validation", str(issue.get("message") or "")))
        else:
            signature.append((str(issue.get("error_type") or ""), str(issue.get("field_path") or "")))
    return hashlib.sha256(json.dumps(signature, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _repeat_feedback(previous_issues: list[dict[str, Any]] | None, issues: list[dict[str, Any]]) -> str:
    if not previous_issues or not issues:
        return ""
    if _error_fingerprint(previous_issues) == _error_fingerprint(issues):
        return (
            "注意：本次再次出现与上一次相同的校验错误。请不要简单复述上次输出，"
            "逐项对照 field_path、allowed_values/expected_type 修改对应字段，并保留已正确内容。"
        )
    return ""


def _empty_state(manifest: dict[str, Any], acceptance_index: list[dict[str, Any]], limits: dict[str, Any]) -> dict[str, Any]:
    return {
        "planning_version": 2,
        "version": 2,
        "planning_round": 1,
        "status": "running",
        "message": "",
        "current_plan_version": 1,
        "repair_round": 0,
        "max_repair_rounds": int(limits.get("max_repair_rounds") or 2),
        "manifest": manifest,
        "manifest_digest": _manifest_digest(manifest),
        "acceptance_index": acceptance_index,
        "stages": {},
        "packages": {},
        "program_validation": {"ok": False, "errors": [], "warnings": []},
        "reviews": {},
        "repair": {},
        "versions": {},
        "history": [],
        "blockers": [],
        "user_decisions": [],
        "final_plan_version": None,
        "blocked_stage": "",
        "started_at": _now_iso(),
        "updated_at": _now_iso(),
    }


def _summary(state: dict[str, Any]) -> dict[str, Any]:
    """Compact, UI-facing summary of the versioned pipeline state."""
    version = str(state.get("current_plan_version") or 1)
    version_state = (state.get("versions") or {}).get(version) or {}
    stages = version_state.get("stages") or state.get("stages") or {}
    goal = ""
    understanding = (stages.get("02") or {}).get("output") or {}
    if isinstance(understanding, dict):
        goal = str(understanding.get("goal") or "")
    risks = []
    strategy = (stages.get("03") or {}).get("output") or {}
    if isinstance(strategy, dict):
        risks = list(strategy.get("risks") or [])
    reviews = state.get("reviews") or {}
    combined = reviews.get("combined") or {}
    summary = {
        "planning_version": 2,
        "planning_round": int(state.get("planning_round") or 1),
        "status": state.get("status") or "",
        "message": state.get("message") or "",
        "plan_version": int(state.get("current_plan_version") or 1),
        "final_plan_version": state.get("final_plan_version"),
        "repair_round": int(state.get("repair_round") or 0),
        "max_repair_rounds": int(state.get("max_repair_rounds") or 2),
        "blocked_stage": state.get("blocked_stage") or "",
        "stage": state.get("blocked_stage") or _current_stage(state),
        "stage_label": STAGE_LABELS.get(state.get("blocked_stage") or "", ""),
        "goal": goal,
        "risks": risks,
        "blockers": copy.deepcopy(state.get("blockers") or []),
        "user_decisions": copy.deepcopy(state.get("user_decisions") or []),
        "freeze_conflict": copy.deepcopy(state.get("freeze_conflict") or {}),
        "reviews": {
            "product": _review_summary(reviews.get("product") or {}),
            "technical": _review_summary(reviews.get("technical") or {}),
            "combined": copy.deepcopy(combined),
        },
        "diff": copy.deepcopy((version_state.get("repair_diff") or {})),
        "manifest_digest": state.get("manifest_digest") or "",
        "versions": sorted((state.get("versions") or {}).keys(), key=lambda item: int(item) if item.isdigit() else 0),
    }
    if state.get("planning_protocol"):
        summary["planning_protocol"] = state.get("planning_protocol")
    return summary


_FREEZE_ACTION_CHOICES = (
    {
        "action": "restore_environment",
        "label": "恢复原规划环境",
        "description": "恢复原模型、提示词、角色与限制后继续原计划；不会丢弃已完成阶段。",
    },
    {
        "action": "replan_current_config",
        "label": "按当前配置重新规划",
        "description": "保留旧规划历史与版本，按当前冻结输入创建新一轮并重新生成、评审计划。",
    },
    {
        "action": "pause_project",
        "label": "暂停项目",
        "description": "暂停当前运行并保留冻结冲突，不做任何自动重试或模型调用。",
    },
)

_FREEZE_FIELD_LABELS = {
    "approved_document_sha256": "批准文档摘要",
    "approved_scope": "批准范围",
    "role_versions": "角色版本",
    "prompt_versions": "提示词版本",
    "model_config": "模型配置",
    "policy_limits": "策略限制",
    "authorized_repo_evidence_version": "授权仓库证据",
    "authorized_repo_evidence_authorized": "授权仓库证据",
    "authorized_repo_evidence": "授权仓库证据",
}


def _freeze_conflict_payload(
    frozen_manifest: dict[str, Any],
    current_manifest: dict[str, Any],
    current_digest: str,
    *,
    stored_digest: str = "",
    previous_status: str = "",
) -> dict[str, Any]:
    frozen = dict(frozen_manifest or {})
    current = dict(current_manifest or {})
    changed_fields = sorted(
        key for key in set(frozen) | set(current) if frozen.get(key) != current.get(key)
    )
    changed_sections: list[str] = []
    for field in changed_fields:
        label = _FREEZE_FIELD_LABELS.get(field, field)
        if label not in changed_sections:
            changed_sections.append(label)
    if not changed_sections:
        changed_sections = ["规划环境"]
    return {
        "active": True,
        "stored_manifest_digest": stored_digest or _manifest_digest(frozen),
        "current_manifest_digest": current_digest,
        "changed_fields": changed_fields,
        "changed_sections": changed_sections,
        "choices": [dict(choice) for choice in _FREEZE_ACTION_CHOICES],
        "previous_status": previous_status,
        "detected_at": _now_iso(),
    }


def _freeze_conflict_message(conflict: dict[str, Any]) -> str:
    sections = "、".join(conflict.get("changed_sections") or ["规划环境"])
    return (
        f"规划冻结输入已变化（{sections}）：批准文档摘要、角色版本、提示词版本、"
        "模型配置、策略限制或授权仓库证据不一致，不能确认旧计划"
    )


def planning_summary(state: dict[str, Any]) -> dict[str, Any]:
    return _summary(state)


def _review_summary(review: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(review, dict):
        return {}
    output = review.get("output") if isinstance(review.get("output"), dict) else {}
    return {
        "status": review.get("status") or "",
        "verdict": output.get("verdict") or "",
        "plan_version": review.get("plan_version") or output.get("plan_version") or 0,
        "reviewer_bot_id": review.get("reviewer_bot_id") or "",
        "reviewer_name": review.get("reviewer_name") or "",
        "findings": copy.deepcopy(output.get("findings") or []),
        "coverage": copy.deepcopy(output.get("coverage") or []),
        "errors": list(review.get("errors") or []),
        "failed_reason": review.get("failed_reason") or "",
        "duration_ms": review.get("duration_ms") or 0,
        "usage": copy.deepcopy(review.get("usage") or {}),
        "attempts": review.get("attempts") or 0,
        "retries": review.get("retries") or 0,
    }


def _current_stage(state: dict[str, Any]) -> str:
    stages = state.get("stages") or {}
    for code in ("02", "03", "04"):
        record = stages.get(code) or {}
        if record.get("status") != "completed":
            return code
    packages = state.get("packages") or {}
    if packages and any(record.get("status") != "completed" for record in packages.values()):
        return "05"
    if not (state.get("program_validation") or {}).get("ok"):
        return "05"
    reviews = state.get("reviews") or {}
    if (reviews.get("product") or {}).get("status") != "completed" or (
        reviews.get("technical") or {}
    ).get("status") != "completed":
        return "06"
    if (state.get("repair") or {}).get("output"):
        return "08"
    return ""


def _save_progress(bench: Any, run: Any, state: dict[str, Any]) -> None:
    state["updated_at"] = _now_iso()
    run.artifacts["planning_v2"] = state
    bench._persist_snapshot(run)


def _persist_version_file(bench: Any, run: Any, state: dict[str, Any], version: int) -> str:
    try:
        folder = bench.run_directory(run) / "planning"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"plan-v{version}.json"
        payload = copy.deepcopy((state.get("versions") or {}).get(str(version)) or {})
        write_text_atomic(path, json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return str(path)
    except Exception as exc:  # noqa: BLE001 - evidence file failure must not corrupt state
        logger.warning("failed to persist planning version file: %s", type(exc).__name__)
        return ""


def _emit(bench: Any, run: Any, kind: str, subject: str, payload: dict[str, Any]) -> None:
    try:
        bench.emit(run, kind, subject, payload)
    except Exception:  # noqa: BLE001 - telemetry must not break planning
        logger.exception("failed to emit planning event %s", kind)


# ---------------------------------------------------------------------------
# Validation: stage 02


def design_gap_errors(spec: SpecDoc, design: DesignDoc) -> list[dict[str, Any]]:
    """Requirements with no design module support are a hard preflight gap."""
    module_sources = {source for module in design.modules for source in module.sources}
    gaps: list[dict[str, Any]] = []
    for item in spec.features:
        if item.code not in module_sources:
            gaps.append(
                {
                    "code": "missing_design_support",
                    "evidence": [
                        f"批准需求 {item.code}（{item.title}）存在于已批准 SPEC",
                        f"设计 modules[].sources 未包含 {item.code}",
                    ],
                    "impact": f"需求 {item.code} 没有可承接的设计模块/能力，无法形成可执行计划",
                    "needed": "请补充或修改设计规格并重新确认 DESIGN 基线，或明确调整已批准需求范围",
                    "owner": "设计负责人或需求批准人",
                    "requirement_code": item.code,
                    "stage": "02",
                    "resolution": "回到 DESIGN 基线补齐能力或由有权角色调整批准范围后重试规划",
                }
            )
    return gaps


def validate_understanding(
    output: UnderstandingOutput,
    *,
    acceptance_index: list[dict[str, Any]],
    spec: SpecDoc,
    design: DesignDoc,
) -> list[str]:
    if output.status == "blocked":
        if not output.blockers:
            return ["status=blocked 时必须逐条列出 blockers（证据、影响、需要的资料/决定、负责角色）"]
        return []
    errors: list[str] = []
    if output.blockers:
        errors.append("status=ready 时不应同时列出阻塞项 blockers")
    if not str(output.goal or "").strip():
        errors.append("goal 为空：必须用一句话说明目标用户、起始条件、主要操作和最终可见结果")
    if not output.journeys:
        errors.append("journeys 为空：至少列出一条有来源的关键用户流程")
    if not output.coverage:
        errors.append("coverage 为空：必须逐条核对验收标准")
    index_by = {row["index"]: row for row in acceptance_index}
    seen: set[str] = set()
    modules = {module.code: module for module in design.modules}
    interfaces = {item.code: item for item in design.interfaces}
    for position, item in enumerate(output.coverage):
        ref = item.acceptance_index
        if ref not in index_by:
            errors.append(f"coverage[{position}] 引用了不存在的验收索引 {ref}")
            continue
        if ref in seen:
            errors.append(
                f"验收索引重复核对: {ref}（字段 coverage[{position}].acceptance_index；每个验收索引只能出现一次，请删除重复项）"
            )
        seen.add(ref)
        entry = index_by[ref]
        if item.requirement_code != entry["requirement_code"]:
            errors.append(
                f"验收索引 {ref} 属于需求 {entry['requirement_code']}，不能关联到 {item.requirement_code}"
            )
        if item.module:
            module = modules.get(item.module)
            if module is None:
                module_hint = "、".join(sorted(modules)) or "无"
                errors.append(
                    f"{ref} 引用了不存在的设计模块 {item.module}"
                    f"（字段 coverage[{position}].module；只能填写一个已存在的设计模块编号，现有模块：{module_hint}）"
                )
            elif entry["requirement_kind"] == "功能" and entry["requirement_code"] not in module.sources:
                errors.append(
                    f"{ref} 关联模块 {item.module} 的 sources 未声明支持需求 {entry['requirement_code']}"
                    f"（字段 coverage[{position}].module；请改选 sources 包含 {entry['requirement_code']} 的模块）"
                )
        if item.interface and item.interface not in interfaces:
            errors.append(f"{ref} 引用了不存在的设计接口 {item.interface}")
        if not item.module and not item.gap_reason.strip():
            errors.append(f"{ref} 未关联设计模块且未在 gap_reason 说明原因")
    missing = [row["index"] for row in acceptance_index if row["index"] not in seen]
    if missing:
        errors.append(
            "coverage 遗漏验收条目: " + "、".join(missing[:12]) + "（请在 coverage 中补齐，每条 acceptance_index 恰好出现一次）"
        )
    # Cross-check approved scope exclusion entries against explicit dispositions.
    out_codes = {
        str(entry.get("code") or "")
        for entry in spec.out_of_scope
        if isinstance(entry, dict) and entry.get("code")
    }
    for position, item in enumerate(output.exclusions):
        if item.code and out_codes and item.code not in out_codes:
            errors.append(f"exclusions[{position}] 引用了不存在的范围条目 {item.code}")
    return errors


# ---------------------------------------------------------------------------
# Validation: stage 03


_CONFIG_QUOTED_VALUE = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*\s*=\s*)(?:'[^']*'|\"[^\"]*\"|“[^”]*”|‘[^’]*’)"
)


def _path_refs(text: str) -> list[str]:
    """Return file-like repository path references in evidence text.

    Quoted values assigned to a config key are literal configuration values,
    not claims that a repository file exists; identifier pairs such as
    ``save_record/list_records`` are function names, not paths. Only tokens
    that contain a file extension (or explicit relative-path prefix) count as
    existing-file references for authorization checks.
    """
    cleaned = _CONFIG_QUOTED_VALUE.sub(r"\1 ", str(text or ""))
    refs: list[str] = []
    for token in PATH_TOKEN.findall(cleaned):
        if token.startswith(("./", "../")):
            is_path = True
        else:
            base = token.rsplit("/", 1)[-1]
            if "." in base:
                is_path = base.rsplit(".", 1)[-1].lower() in _REPO_PATH_EXTENSIONS
            else:
                is_path = base.lower() in {"readme", "license", "makefile", "dockerfile", "procfile"}
        if is_path and token not in refs:
            refs.append(token)
    return refs


def _is_clean_artifact_path(value: str) -> bool:
    artifact = str(value or "").strip()
    if not artifact or artifact.startswith("/") or ".." in Path(artifact).parts:
        return False
    if re.search(r"[\s:()（）\[\]{}<>\"'，。；、]", artifact) or re.search(r"[\u4e00-\u9fff]", artifact):
        return False
    if artifact.startswith("./") or "/" in artifact:
        return True
    if "." in artifact:
        return artifact.rsplit(".", 1)[-1].lower() in _REPO_PATH_EXTENSIONS
    return artifact.lower() in {"readme", "license", "makefile", "dockerfile", "procfile"}


def validate_strategy(
    output: StrategyOutput,
    *,
    acceptance_index: list[dict[str, Any]],
    spec: SpecDoc,
    design: DesignDoc,
    repository_evidence: dict[str, Any],
) -> list[str]:
    if output.status == "blocked":
        if not output.blockers:
            return ["status=blocked 时必须逐条列出 blockers（证据、影响、需要的资料/决定、负责角色）"]
        return []
    errors: list[str] = []
    if output.blockers:
        errors.append("status=ready 时不应同时列出阻塞项 blockers")
    modules = {module.code: module for module in design.modules}
    interfaces = {item.code: item for item in design.interfaces}
    baseline = output.baseline
    authorized = bool(repository_evidence.get("authorized"))
    evidence_files = {str(item) for item in (repository_evidence.get("files") or [])}
    if not authorized:
        if baseline.project_state != "未知":
            errors.append(
                "未授权读取仓库时 baseline.project_state 必须为 未知，不得声称新建（仓库为空）或已有"
            )
        for item in baseline.items:
            blob = f"{item.item} {item.evidence}"
            lowered = blob.lower()
            if any(claim in lowered for claim in EMPTY_REPO_CLAIMS):
                errors.append(f"未授权读取仓库时不得声称仓库为空: {item.item}")
            for path in _path_refs(item.evidence):
                errors.append(f"未授权读取仓库时不得引用仓库路径作为证据: {path}")
    else:
        if baseline.project_state == "已有" and not baseline.items:
            errors.append("项目状态为已有时必须逐项列出已有入口/模块/配置/测试入口及授权证据")
        for item in baseline.items:
            for path in _path_refs(f"{item.item} {item.evidence}"):
                if evidence_files and path not in evidence_files:
                    errors.append(f"baseline 引用了授权证据中不存在的路径: {path}")
    journey = output.first_journey
    if not journey.start.strip() or not journey.real_steps or not journey.observable_end.strip() or not journey.verification.strip():
        errors.append("first_journey 必须完整说明起点、真实处理环节、可观察终点和验证方法")
    seen_interfaces: set[str] = set()
    for position, contract in enumerate(output.contracts):
        code = contract.interface_code
        if code in seen_interfaces:
            errors.append(f"contracts 中接口重复: {code}")
        seen_interfaces.add(code)
        iface = interfaces.get(code)
        if iface is None:
            errors.append(f"contracts[{position}] 引用了不存在的设计接口 {code}")
        else:
            if contract.provider_module != iface.provider:
                errors.append(
                    f"接口 {code} 的唯一提供方应为 {iface.provider}，不能写成 {contract.provider_module}"
                )
            invalid_consumers = [
                item for item in contract.consumer_modules if item not in iface.consumers
            ]
            if invalid_consumers:
                errors.append(
                    f"接口 {code} 的消费方 {invalid_consumers} 未在设计 consumers 中声明"
                )
        for module_code in [contract.provider_module, *contract.consumer_modules]:
            if module_code not in modules:
                errors.append(f"接口 {code} 引用了不存在的模块 {module_code}")
    for position, resource in enumerate(output.shared_resources):
        if resource.owner_module not in modules:
            errors.append(
                f"shared_resources[{position}] 的负责模块不存在: {resource.owner_module}"
                f"（字段 shared_resources[{position}].owner_module；只能填写一个已存在的设计模块编号，"
                f"当前可用：{'、'.join(sorted(modules)) or '无'}；不要填写“全局”等描述词）"
            )
    for position, dep in enumerate(output.dependencies):
        for role, value in (("provider", dep.provider), ("consumer", dep.consumer)):
            if re.fullmatch(r"M\d+", value) and value not in modules:
                errors.append(f"dependencies[{position}] 的 {role} 模块不存在: {value}")
            if re.fullmatch(r"C\d+", value) and value not in interfaces:
                errors.append(f"dependencies[{position}] 的 {role} 接口不存在: {value}")
    index_by = {row["index"]: row for row in acceptance_index}
    seen_verification: set[str] = set()
    for position, item in enumerate(output.verification):
        ref = item.acceptance_index
        if ref not in index_by:
            errors.append(f"verification[{position}] 引用了不存在的验收索引 {ref}")
            continue
        if ref in seen_verification:
            errors.append(f"verification 重复覆盖验收索引 {ref}")
        seen_verification.add(ref)
        if index_by[ref]["manual"] and item.evidence_kind != "人工核实":
            errors.append(f"验收索引 {ref} 已标记人工验收，必须保留人工核实并允许自动辅助检查")
    missing = [row["index"] for row in acceptance_index if row["index"] not in seen_verification]
    if missing:
        errors.append("verification 遗漏验收条目: " + "、".join(missing[:12]))
    if not output.verification:
        errors.append("verification 为空：每条验收标准必须有最小有效证据")
    return errors


# ---------------------------------------------------------------------------
# Validation: stage 04


def _overlap_path(left: str, right: str) -> bool:
    a = str(left).strip().strip("/")
    b = str(right).strip().strip("/")
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def _package_reachability(deps: dict[str, list[str]]) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for start in deps:
        seen: set[str] = set()
        stack = list(deps.get(start) or [])
        while stack:
            node = stack.pop()
            if node in seen:
                continue
            seen.add(node)
            stack.extend(deps.get(node) or [])
        result[start] = seen
    return result


def validate_packages(
    output: PackagesOutput,
    *,
    acceptance_index: list[dict[str, Any]],
    spec: SpecDoc,
    design: DesignDoc,
    extra_sources: Iterable[str],
    min_packages: int,
    max_packages: int,
) -> list[str]:
    if output.status == "blocked":
        if not output.blockers:
            return ["status=blocked 时必须逐条列出 blockers（证据、影响、需要的资料/决定、负责角色）"]
        return []
    errors: list[str] = []
    if output.blockers:
        errors.append("status=ready 时不应同时列出阻塞项 blockers")
    packages = output.work_packages
    if not packages:
        errors.append("work_packages 为空：无法形成可确认计划")
    if packages and not (min_packages <= len(packages) <= max_packages):
        errors.append(
            f"工作包数量 {len(packages)} 需在 {min_packages}-{max_packages} 之间；"
            "若无法自然划分，请返回 blocked 指出调整需要，禁止添加空包凑数"
        )
    known = _known_plan_sources(spec, design, extra_sources)
    modules = {module.code for module in design.modules}
    package_codes: list[str] = []
    for position, package in enumerate(packages):
        code = str(package.code or "").strip()
        if not code:
            errors.append(f"work_packages[{position}] 缺少编号")
        if code in package_codes:
            errors.append(f"工作包编号重复: {code}")
        package_codes.append(code)
        if not str(package.title or "").strip():
            errors.append(f"{code or position} 缺少标题")
        if not str(package.summary or "").strip():
            errors.append(f"{code or position} 缺少 summary")
        if package.module not in modules:
            errors.append(f"{code} 的所属模块无效: {package.module}")
        if not package.sources:
            errors.append(f"{code} 缺少来源")
        for source in package.sources:
            if source not in known:
                errors.append(
                    f"{code} 来源不存在: {source}（字段 work_packages[{position}].sources；{SOURCE_FORMAT_HINT}）"
                )
    package_set = {code for code in package_codes if code}
    index_by = {row["index"]: row for row in acceptance_index}
    assignments_by_code: dict[str, PackageAssignment] = {}
    assigned_owners: dict[str, list[tuple[str, int]]] = {}
    for position, assignment in enumerate(output.assignments):
        code = str(assignment.package_code or "").strip()
        if code in assignments_by_code:
            errors.append(f"assignments 重复补充工作包 {code}")
            continue
        if code not in package_set:
            errors.append(f"assignments[{position}] 引用了不存在的工作包 {code}")
            continue
        assignments_by_code[code] = assignment
        if not assignment.scope.strip():
            errors.append(f"{code} assignment 缺少范围 scope")
        if not assignment.complexity.strip() or not assignment.complexity_reason.strip():
            errors.append(f"{code} assignment 缺少复杂度或主要原因")
        if not assignment.implementation_owner.strip() or not assignment.verification_owner.strip() or not assignment.integration_owner.strip():
            errors.append(f"{code} assignment 必须明确谁实现、谁验证、谁接通")
        seen_in_assignment: set[str] = set()
        for ref in assignment.acceptance_indexes:
            if ref not in index_by:
                errors.append(f"{code} 指定了不存在的验收索引 {ref}")
                continue
            if ref in seen_in_assignment:
                errors.append(
                    f"{code} assignments[{position}].acceptance_indexes 重复列出 {ref}（同一工作包只保留一次）"
                )
                continue
            seen_in_assignment.add(ref)
            assigned_owners.setdefault(ref, []).append((code, position))
        for collaborator in assignment.collaborators:
            if collaborator == code:
                errors.append(f"{code} 不能把自己列为协作包")
            elif collaborator not in package_set:
                errors.append(f"{code} 引用了不存在的协作包 {collaborator}")
        for dep in assignment.dependencies:
            if dep == code:
                errors.append(f"{code} 不能依赖自身")
            elif dep not in package_set:
                errors.append(f"{code} 引用了不存在的依赖包 {dep}")
    missing_packages = [code for code in package_codes if code and code not in assignments_by_code]
    if missing_packages:
        errors.append("assignments 遗漏工作包: " + "、".join(missing_packages))
    duplicate_details: list[str] = []
    duplicate_rows: list[tuple[str, list[tuple[str, int]]]] = []
    for row in acceptance_index:
        ref = row["index"]
        owners = assigned_owners.get(ref, [])
        if len(owners) <= 1:
            continue
        duplicate_rows.append((ref, owners))
        labels = "、".join(f"{code}@assignments[{position}].acceptance_indexes" for code, position in owners)
        duplicate_details.append(f"{ref} 同时出现在 {labels}")
    if duplicate_details:
        assignment_positions = {
            str(assignment.package_code or "").strip(): position
            for position, assignment in enumerate(output.assignments)
        }
        ownership_map = "；".join(
            f"{code}@assignments[{assignment_positions[code]}]"
            f"={list(assignments_by_code[code].acceptance_indexes)}"
            for code in package_codes
            if code in assignments_by_code
        )
        first_ref, first_owners = duplicate_rows[0]
        left_code, left_pos = first_owners[0]
        right_code, right_pos = first_owners[1]
        fix_example = (
            f"例如对 {first_ref} 二选一：若 {left_code} 是最终负责包，就从 {right_code} 的 "
            f"assignments[{right_pos}].acceptance_indexes 删除 {first_ref}；"
            f"若 {right_code} 是最终负责包，就从 {left_code} 的 assignments[{left_pos}].acceptance_indexes 删除 {first_ref}"
        )
        errors.append(
            "验收索引被多个工作包重复指定为最终负责包: "
            + "；".join(duplicate_details[:24])
            + f"。当前归属：{ownership_map}。每个 AC 只能保留在一个最终负责包的 acceptance_indexes 中："
            "请从上述非最终负责包的 assignments[位置].acceptance_indexes 中删除该 AC，只保留唯一最终负责包；"
            f"{fix_example}。协作包可以 acceptance_indexes=[] 并通过 collaborators/dependencies/scope 表达参与，"
            "不要为了每个包都有 AC 而重复归属，也不能两边都保留；其他工作包参与协作时继续使用 collaborators/dependencies 表达，"
            "不要重复声明最终归属"
        )
    missing_indexes = [row["index"] for row in acceptance_index if row["index"] not in assigned_owners]
    if missing_indexes:
        errors.append(
            "验收标准遗漏最终负责包: "
            + "、".join(missing_indexes[:24])
            + "（请把每个缺失 AC 加入恰好一个负责实现/交付该验收项的工作包的 assignments[位置].acceptance_indexes）"
        )
    # Package dependency graph must be acyclic.
    deps_map = {
        code: sorted(set(assignments_by_code[code].dependencies))
        for code in package_set
        if code in assignments_by_code
    }
    try:
        TopologicalSorter(deps_map).prepare()
    except CycleError as exc:
        errors.append("工作包依赖成环: " + " -> ".join(str(item) for item in exc.args[1]))
    reach = _package_reachability(deps_map)
    written: list[tuple[str, str]] = []
    for code, assignment in assignments_by_code.items():
        for path in assignment.write_ownership:
            written.append((code, path))
    for i, (left_code, left_path) in enumerate(written):
        for right_code, right_path in written[i + 1 :]:
            if left_code == right_code or not _overlap_path(left_path, right_path):
                continue
            if right_code in reach.get(left_code, set()) or left_code in reach.get(right_code, set()):
                continue
            errors.append(
                f"写入归属冲突: {left_code} 与 {right_code} 都声明 {left_path}/{right_path}"
                "（字段 assignments[].write_ownership 与 assignments[].deliverables）；二选一修复："
                f"（1）只保留一个最终写入包，从另一个包的 write_ownership 和 deliverables 中删除该文件，"
                "改为通过 design interface（如 C1）+ handoff/collaborators 协作；"
                f"（2）若确实必须串行修改，只在一个包的 assignments[].dependencies 中声明依赖顺序"
                f"（例如 {right_code}.dependencies 包含 {left_code} 表示 {right_code} 在 {left_code} 之后），"
                "不要两个方向都声明；无关包不要串行"
            )
    return errors


# ---------------------------------------------------------------------------
# Validation: stage 05


def _task_code_key(code: str) -> tuple[int, str]:
    match = re.search(r"(\d+)$", str(code or ""))
    return (int(match.group(1)) if match else 10**9, str(code or ""))


def _extract_criterion_refs(text: str, acceptance_index: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    """Return known acceptance indexes and unknown AC-like references."""
    known = {row["index"] for row in acceptance_index}
    refs = ACCEPTANCE_REF.findall(str(text or ""))
    known_refs: list[str] = []
    unknown_refs: list[str] = []
    for ref in refs:
        if ref in known:
            if ref not in known_refs:
                known_refs.append(ref)
        elif ref not in unknown_refs:
            unknown_refs.append(ref)
    return known_refs, unknown_refs


def _stage05_blockers_are_substantive(
    blockers: list[Any],
    *,
    min_tasks: int,
    max_tasks: int,
) -> bool:
    structured_markers = (
        "write_set",
        "outputs",
        "inputs",
        "acceptance",
        "acceptance.cmd",
        "cmd",
        "command",
        "sources",
        "source",
        "handoff",
        "schema",
        "json",
        "字段",
        "路径不合法",
        "输出路径",
        "输入引用",
        "来源不存在",
        "编号重复",
        "禁用字符",
        "元字符",
        "内联",
        "parent",
        "points",
        "status=ready",
        "status=blocked",
        "结构化",
        "格式校验",
    )
    scale_markers = (
        "超过",
        "超出",
        "上限",
        "容量",
        "预算",
        "点数",
        "任务数",
        "批次",
        "max_tasks",
        "max_tasks_per_package",
        "capacity",
        "capacity_points",
        "budget",
        "limit",
    )
    boundary_markers = ("拆分", "分割", "边界", "未覆盖", "遗漏", "分批", "分批交付", "split", "boundary", "uncovered")
    has_scale = False
    has_boundary = False
    for blocker in blockers:
        evidence = " ".join(str(item or "") for item in getattr(blocker, "evidence", []) or [])
        blob = " ".join(
            [
                str(getattr(blocker, "code", "") or ""),
                evidence,
                str(getattr(blocker, "impact", "") or ""),
                str(getattr(blocker, "needed", "") or ""),
                str(getattr(blocker, "owner", "") or ""),
            ]
        ).lower()
        if any(marker in blob for marker in structured_markers):
            return False
        if any(marker in blob for marker in scale_markers):
            has_scale = True
        if any(marker in blob for marker in boundary_markers):
            has_boundary = True
    return has_scale and has_boundary


def validate_package_tasks(
    package: WorkPackage,
    output: PackageTasksOutput,
    *,
    all_packages: list[WorkPackage],
    spec: SpecDoc,
    design: DesignDoc,
    acceptance_index: list[dict[str, Any]],
    extra_sources: Iterable[str],
    min_tasks: int = 1,
    max_tasks: int = 25,
    max_write_files: int = 8,
    repository_evidence: dict[str, Any] | None = None,
    package_write_ownerships: dict[str, Iterable[str]] | None = None,
    handoff_contracts: Iterable[dict[str, Any]] | None = None,
) -> list[str]:
    if output.status == "blocked":
        if not output.blockers:
            return ["status=blocked 时必须逐条列出 blockers（证据、影响、需要的资料/决定、负责角色）"]
        if not _stage05_blockers_are_substantive(output.blockers, min_tasks=min_tasks, max_tasks=max_tasks):
            return [
                "工作包任务拆解的 status=blocked 只能用于真实的任务数超过批次/容量预算且已指出分割边界和未覆盖项；"
                "不得把字段、路径、sources、验收命令、handoff 或格式校验错误改写成业务 blockers，"
                "也不要因为需要多写几条 JSON 就返回 blocked（字段：status/blockers）。"
                "请重新输出 status=ready 的完整任务列表，按 validation_feedback 逐条修正所有结构/字段/命令问题"
            ]
        return []
    errors: list[str] = []
    if output.blockers:
        errors.append("status=ready 时不应同时列出阻塞项 blockers")
    tasks = output.tasks
    if not tasks:
        errors.append(
            f"工作包 {package.code} 的任务为空：非空包至少需要 {min_tasks} 项有效任务；"
            "若无法自然拆分请返回 blocked 指出边界和未覆盖项"
        )
    if len(tasks) < min_tasks:
        errors.append(f"工作包 {package.code} 当前 {len(tasks)} 个任务，至少需要 {min_tasks} 项有效任务")
    if len(tasks) > max_tasks:
        errors.append(
            f"工作包 {package.code} 当前 {len(tasks)} 个任务超过单批上限 {max_tasks}；"
            "请指出可分割的交付边界和未覆盖项并返回 blocked，不能截断后声称完整"
        )
    if output.depends_on_packages:
        errors.append("depends_on_packages 必须留空；跨包依赖用 handoffs 声明并交由汇总阶段连接")
    known = _known_plan_sources(spec, design, extra_sources)
    modules = {module.code for module in design.modules}
    interfaces = {item.code for item in design.interfaces}
    package_ownerships = {
        str(package_code): [str(item).strip() for item in (paths or []) if str(item or "").strip()]
        for package_code, paths in (package_write_ownerships or {}).items()
    }
    owned_paths = package_ownerships.get(str(package.code), [])
    other_package_owners = [
        (package_code, paths)
        for package_code, paths in package_ownerships.items()
        if package_code != str(package.code)
    ]
    contract_guide = {
        str(row.get("artifact") or ""): row
        for row in (handoff_contracts or [])
        if isinstance(row, dict) and row.get("artifact")
    }
    local_codes = [str(task.code or "").strip() for task in tasks]
    if len(set(local_codes)) != len(local_codes):
        errors.append(f"工作包 {package.code} 的本地任务编号重复")
    local_set = {code for code in local_codes if code}
    local_graph = {str(task.code): [dep for dep in task.depends_on] for task in tasks}
    local_reach = _commands_for_reachability(local_graph)
    local_output_owners: dict[str, set[str]] = {}
    for task in tasks:
        for path in task.outputs:
            local_output_owners.setdefault(str(path), set()).add(str(task.code or "").strip())
    for task_index, task in enumerate(tasks):
        code = str(task.code or "").strip()
        if not code:
            errors.append(f"工作包 {package.code} 存在空任务编号")
        if re.match(r"^W\d+(?:-\d+)?$", code):
            errors.append(
                f"工作包 {package.code} 的任务编号 {code} 使用了全局编号格式（字段 tasks[{task_index}].code）；"
                "本阶段请使用包内本地编号（如 L1、L2 或 T1），全局编号由汇总阶段统一生成"
            )
        if task.parent and task.parent != package.code:
            errors.append(f"{package.code}/{code} 的 parent 应留空或为 {package.code}，不能是 {task.parent}")
        if task.points != 1:
            errors.append(f"{package.code}/{code} points 必须为 1（当前执行约定每项 1 点）")
        if task.module not in modules:
            errors.append(f"{package.code}/{code} 的所属模块无效: {task.module}")
        if not task.sources:
            errors.append(f"{package.code}/{code} 缺少来源")
        for source in task.sources:
            if source not in known:
                errors.append(
                    f"{package.code}/{code} 来源不存在: {source}（字段 tasks[{task_index}].sources；{SOURCE_FORMAT_HINT}）"
                )
        if not str(task.title or "").strip():
            errors.append(f"{package.code}/{code} 缺少标题")
        if not str(task.description or "").strip():
            errors.append(f"{package.code}/{code} 缺少描述")
        if not task.write_set:
            errors.append(
                f"{package.code}/{code} 缺少 write_set（字段 tasks[{task_index}].write_set）；"
                "每个任务至少填写一个真实工作区相对文件路径，例如 src/record.py 或 tests/test_record.py，不能为空列表"
            )
        if len(task.write_set) > max_write_files:
            errors.append(f"{package.code}/{code} 写集文件超过 {max_write_files}")
        if not task.outputs:
            errors.append(
                f"{package.code}/{code} 缺少 outputs 实际交付物（字段 tasks[{task_index}].outputs）；"
                "请填写本任务实际产出的工作区相对文件路径，并与 write_set 保持一致，不能为空列表"
            )
        for task_path in task.write_set:
            if ":" in task_path:
                errors.append(
                    f"{package.code}/{code} 的 write_set 路径不合法: {task_path}（字段 tasks[{task_index}].write_set；"
                    "只能填写真实工作区相对文件路径，不能包含冒号、函数名或描述句）"
                )
            if task_path.startswith("/") or ".." in Path(task_path).parts:
                errors.append(f"{package.code}/{code} 的 write_set 必须为工作区相对路径: {task_path}")
        for output_path in task.outputs:
            if ":" in output_path:
                errors.append(
                    f"{package.code}/{code} 的 outputs 路径不合法: {output_path}（字段 tasks[{task_index}].outputs；"
                    "只能填写真实工作区相对文件路径，不能写成 `文件:函数名` 或描述句）"
                )
            if output_path not in task.write_set:
                errors.append(
                    f"{package.code}/{code} 的 outputs 路径 {output_path} 未包含在 write_set 中"
                )
        if package_ownerships:
            for owned_path in dict.fromkeys([*task.write_set, *task.outputs]):
                if not owned_path:
                    continue
                if any(_overlap_path(owned_path, owner) for owner in owned_paths):
                    continue
                other_owners = [
                    other_code
                    for other_code, other_paths in other_package_owners
                    if any(_overlap_path(owned_path, owner) for owner in other_paths)
                ]
                if other_owners:
                    errors.append(
                        f"{package.code}/{code} 写入了其他工作包负责的路径 {owned_path}"
                        f"（字段 tasks[{task_index}].write_set/outputs）；该路径在 assignment.write_ownership 中属于 "
                        f"{'、'.join(other_owners[:6])}，不属于本包 {package.code} "
                        f"（本包负责：{'、'.join(owned_paths[:12]) or '未列出'}）；"
                        "只能修改本包负责的文件，其他包的文件请通过 handoff/inputs 消费，不要在其他包名下产出或重复生产"
                    )
        if not task.acceptance:
            errors.append(
                f"{package.code}/{code} 验收命令为空（字段 tasks[{task_index}].acceptance）；"
                "每个任务至少填写一条可运行的验收命令、pass_criteria 和 from_criterion"
            )
        for check in task.acceptance:
            if not str(check.pass_criteria or "").strip():
                errors.append(f"{package.code}/{code} 的 acceptance 缺少 pass_criteria")
            if not str(check.from_criterion or "").strip():
                errors.append(f"{package.code}/{code} 的 acceptance 缺少 from_criterion")
            known_refs, unknown_refs = _extract_criterion_refs(check.from_criterion, acceptance_index)
            if unknown_refs:
                errors.append(
                    f"{package.code}/{code} 的 from_criterion 引用不存在的验收索引: "
                    + "、".join(unknown_refs)
                )
            for _raw_ref, ref_path, _selector in _acceptance_cmd_file_refs(check.cmd):
                if not ref_path or ref_path in task.write_set or ref_path in task.outputs or ref_path in task.inputs:
                    continue
                owners = local_output_owners.get(ref_path) or set()
                if not owners or code in owners:
                    continue
                upstream_owners = local_reach.get(code, set())
                if any(owner in upstream_owners for owner in owners):
                    continue
                errors.append(
                    f"{package.code}/{code} 的验收命令引用了本包后续或非上游任务产出的文件 {ref_path}"
                    f"（字段 tasks[{task_index}].acceptance；产出任务："
                    + "、".join(sorted(owners))
                    + "）；该文件在本任务完成时尚未创建，请把最小行为测试文件纳入本任务 write_set/outputs 并使用 "
                    "node --test 或 python -m pytest，或只检查本任务产出及上游任务 outputs 的文件"
                )
        for check_error in check_task_acceptance(task):
            errors.append(f"工作包 {package.code}: {check_error}")
        if code:
            deps = list(task.depends_on)
            if len(set(deps)) != len(deps):
                errors.append(f"{package.code}/{code} 的 depends_on 有重复编号")
            if code in deps:
                errors.append(f"{package.code}/{code} 存在自依赖")
            for dep in deps:
                if dep != code and dep not in local_set:
                    errors.append(f"{package.code}/{code} 依赖了本包不存在的任务 {dep}")
        available_interfaces = "、".join(sorted(interfaces)) or "无"
        for ref in task.inputs:
            if ":" in ref:
                errors.append(
                    f"{package.code}/{code} 的 inputs 引用不合法: {ref}（字段 tasks[{task_index}].inputs；"
                    f"inputs 只能填写设计接口编号本身（当前可用：{available_interfaces}）或上游任务 outputs 的相对文件路径；"
                    "不能写成 `文件:函数名`、`文件:常量`；函数名、既有配置项或已有仓库文件请在 description 说明，不要虚构生产依赖）"
                )
                continue
            if re.match(r"^C\d+(?:\.|$)", ref):
                if ref not in interfaces:
                    errors.append(
                        f"{package.code}/{code} 输入引用不存在: {ref}（字段 tasks[{task_index}].inputs；"
                        f"接口引用只能填写设计接口编号本身（当前可用：{available_interfaces}），"
                        "不能填写 C1.方法名；文件引用请写工作区相对路径并确保由上游 outputs 交付）"
                    )
            elif not ("/" in ref or "." in ref):
                # Unknown non-path input references are rejected below during
                # aggregation if they cannot resolve to an output path.
                continue
        for output_path in task.outputs:
            if output_path.startswith("/") or ".." in Path(output_path).parts:
                errors.append(f"{package.code}/{code} 交付路径必须为工作区相对路径: {output_path}")
    # Local dependency cycle check and within-package write ordering.
    try:
        TopologicalSorter(local_graph).prepare()
    except CycleError as exc:
        errors.append(
            f"工作包 {package.code} 任务依赖成环: "
            + " -> ".join(str(item) for item in exc.args[1])
        )
    for left_index, left in enumerate(tasks):
        for right_index, right in enumerate(tasks[left_index + 1 :], start=left_index + 1):
            overlap = [
                (left_path, right_path)
                for left_path in left.write_set
                for right_path in right.write_set
                if _overlap_path(left_path, right_path)
            ]
            if not overlap:
                continue
            if right.code in local_reach.get(left.code, set()) or left.code in local_reach.get(
                right.code, set()
            ):
                continue
            errors.append(
                f"工作包 {package.code} 内任务 {left.code} 与 {right.code} 都写同一路径 {overlap[0][0]} "
                f"且没有 depends_on 先后顺序（字段 tasks[{left_index}].write_set 与 tasks[{right_index}].write_set）；"
                "请合并任务、指定唯一写入方，或在后执行任务的 depends_on 中声明前置任务"
                f"（例如若 {right.code} 在 {left.code} 之后执行，请在 {right.code}.depends_on 中只加入 \"{left.code}\"；"
                f"若 {left.code} 在后则反过来；不要两边都写导致成环）"
            )
    other_packages = {item.code for item in all_packages} - {package.code}
    seen_handoffs: set[tuple[str, str, str, str]] = set()
    for handoff in output.handoffs:
        key = (handoff.artifact, handoff.task_code, handoff.direction, handoff.other_package)
        if key in seen_handoffs:
            errors.append(f"工作包 {package.code} 存在重复 handoff: {handoff.artifact}/{handoff.task_code}")
        seen_handoffs.add(key)
        artifact = str(handoff.artifact or "").strip()
        if ":" in handoff.artifact:
            errors.append(
                f"工作包 {package.code} 的 handoff artifact 不合法: {handoff.artifact}；"
                "跨包接口交接请逐字使用设计接口编号（如 C1），纯文件交接请使用真实相对文件路径，不能写成 `文件:函数名`"
            )
        elif artifact not in interfaces and not _is_clean_artifact_path(artifact):
            errors.append(
                f"工作包 {package.code} 的 handoff artifact 不合法: {handoff.artifact}（字段 handoffs.artifact）；"
                f"跨包接口交接必须逐字使用设计接口编号（当前可用：{'、'.join(sorted(interfaces)) or '无'}），"
                "不能附加括号、英文说明、中文描述或函数名；纯文件交接必须使用真实工作区相对文件路径"
            )
        elif artifact.startswith("C") and re.match(r"^C\d+$", artifact) and artifact not in interfaces:
            errors.append(
                f"工作包 {package.code} 的 handoff artifact 引用了不存在的设计接口 {artifact}；"
                f"当前可用接口编号：{'、'.join(sorted(interfaces)) or '无'}"
            )
        if artifact in contract_guide:
            row = contract_guide[artifact]
            providers = [str(item) for item in (row.get("provider_packages") or [])]
            if handoff.direction == "provide" and providers and package.code not in providers:
                errors.append(
                    f"工作包 {package.code} 的 handoff 声明由 {handoff.task_code} 提供接口 {artifact}，"
                    f"但接口契约的生产包是 {'、'.join(providers)}，不是 {package.code}（字段 handoffs.artifact/direction）；"
                    "测试或协作包请只声明 consume，不要重复 provide 接口"
                )
        if handoff.task_code not in local_set:
            errors.append(
                f"工作包 {package.code} 的 handoff 引用了本包不存在的任务 {handoff.task_code}"
            )
        elif (
            handoff.direction == "provide"
            and artifact not in interfaces
            and _is_clean_artifact_path(artifact)
        ):
            provider_task = next(
                (task for task in tasks if str(task.code or "").strip() == handoff.task_code),
                None,
            )
            if provider_task is not None and artifact not in provider_task.outputs:
                errors.append(
                    f"工作包 {package.code} 的 handoff 声明由 {handoff.task_code} 提供 {artifact}，"
                    f"但该任务 outputs 不包含此文件（字段 handoffs.artifact/task_code/outputs）；"
                    "纯文件交接的 artifact 必须逐字等于提供任务 outputs 中的相对路径，接口交接请直接使用接口编号"
                )
        if handoff.other_package not in other_packages:
            errors.append(
                f"工作包 {package.code} 的 handoff 引用了不存在或自身的工作包 {handoff.other_package}"
            )
        if handoff.other_package == package.code:
            errors.append(f"工作包 {package.code} 不能把自身声明为 handoff 对方包")
    # Authorized evidence showing an existing file must not be rebuilt as a new scaffold.
    evidence = repository_evidence or {}
    files = {str(item) for item in (evidence.get("files") or [])}
    if evidence.get("authorized") and files:
        for task in tasks:
            if task.kind not in {"scaffold", "stub"}:
                continue
            text = f"{task.title} {task.description}"
            if any(token in text for token in ("创建", "新建", "初始化", "搭建", "create")):
                overlap = [path for path in task.write_set if path in files]
                if overlap:
                    errors.append(
                        f"{package.code}/{task.code} 重复搭建授权证据中已存在的文件: "
                        + "、".join(overlap)
                    )
    return errors


# ---------------------------------------------------------------------------
# Aggregation and global validation


def _criterion_refs_for_task(task: TaskCard, acceptance_index: list[dict[str, Any]]) -> set[str]:
    refs: set[str] = set()
    for check in task.acceptance:
        known, _unknown = _extract_criterion_refs(check.from_criterion, acceptance_index)
        refs.update(known)
    return refs


def _commands_for_reachability(graph: dict[str, list[str]]) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for start in graph:
        seen: set[str] = set()
        stack = list(graph.get(start) or [])
        while stack:
            node = stack.pop()
            if node in seen:
                continue
            seen.add(node)
            stack.extend(graph.get(node) or [])
        result[start] = seen
    return result


def _acceptance_cmd_file_refs(cmd: list[str]) -> list[tuple[str, str, str]]:
    refs: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for token in cmd:
        if not isinstance(token, str):
            continue
        if token.startswith("-"):
            continue
        if token in {"python", "python3", "pytest", "node", "npm", "npx", "ruff", "grep", "test", "check", "--test", "--check"}:
            continue
        raw = token
        path, _, selector = token.partition("::")
        if "/" in path or re.search(r"\.[A-Za-z][A-Za-z0-9]{0,7}$", path):
            item = (raw, path, selector)
            if item not in seen:
                seen.add(item)
                refs.append(item)
    return refs


def _file_refs_from_cmd(cmd: list[str]) -> list[str]:
    return [path for _, path, _ in _acceptance_cmd_file_refs(cmd)]


def assemble_plan(
    *,
    packages_output: PackagesOutput,
    package_outputs: dict[str, PackageTasksOutput],
    spec: SpecDoc,
    design: DesignDoc,
    acceptance_index: list[dict[str, Any]],
    extra_sources: Iterable[str],
    capacity_points: int,
    max_points_per_task: int,
    repository_evidence: dict[str, Any] | None = None,
    identity_map: dict[str, dict[str, str]] | None = None,
    deferrable_artifacts: set[str] | None = None,
) -> tuple[TaskGraph, dict[str, Any], list[str]]:
    errors: list[str] = []
    packages = packages_output.work_packages
    all_tasks: list[TaskCard] = []
    local_to_global: dict[str, dict[str, str]] = {}
    package_tasks: dict[str, list[TaskCard]] = {}
    handoff_rows: list[dict[str, Any]] = []
    for package in packages:
        output = package_outputs.get(package.code)
        if output is None:
            errors.append(f"缺少工作包 {package.code} 的任务输出")
            continue
        if output.status != "ready":
            errors.append(f"工作包 {package.code} 未完成: status={output.status}")
            continue
        preserved = None
        if identity_map and package.code in identity_map:
            preserved = {str(key): str(value) for key, value in identity_map[package.code].items()}
        if preserved is None:
            ordered = sorted(output.tasks, key=lambda task: _task_code_key(task.code))
            mapping = {}
            for index, task in enumerate(ordered, start=1):
                mapping[str(task.code)] = f"{package.code}-{index:02d}"
        else:
            ordered = list(output.tasks)
            mapping = dict(preserved)
            for task in ordered:
                if str(task.code) not in mapping:
                    errors.append(f"缺少持久化任务编号映射: {package.code}/{task.code}")
        local_to_global[package.code] = mapping
        prepared: list[TaskCard] = []
        for task in ordered:
            if str(task.code) not in mapping:
                continue
            item = TaskCard.model_validate(task.model_dump())
            item.code = mapping[str(task.code)]
            item.parent = package.code
            item.points = 1
            mapped_deps: list[str] = []
            for dep in task.depends_on:
                if dep in mapping:
                    mapped_deps.append(mapping[dep])
                elif preserved is not None:
                    errors.append(f"{package.code}/{task.code} 依赖了不存在的本包任务 {dep}")
            item.depends_on = mapped_deps
            prepared.append(item)
        package_tasks[package.code] = prepared
        all_tasks.extend(prepared)
        for handoff in output.handoffs:
            handoff_rows.append(
                {
                    **handoff.model_dump(),
                    "package_code": package.code,
                    "global_task_code": mapping.get(handoff.task_code, ""),
                }
            )
    task_by_code = {task.code: task for task in all_tasks}
    if len(task_by_code) != len(all_tasks):
        errors.append("全局任务编号重复")
    if not all_tasks and not errors:
        errors.append("任务图为空")
    # Package dependency reachability (explicit serial declaration only).
    package_deps = {
        item.package_code: sorted(set(item.dependencies)) for item in packages_output.assignments
    }
    package_reach = _package_reachability(package_deps)
    # Output/deliverable producers.  Two packages may update the same existing
    # deliverable only when their package assignments explicitly serialize them;
    # otherwise the write conflict / duplicate producer check below rejects it.
    producers: dict[str, list[tuple[str, str]]] = {}
    for task in all_tasks:
        for output_path in task.outputs:
            producers.setdefault(output_path, []).append((task.parent, task.code))
    # Handoff resolution: pair provide/consume across packages and verify paths.
    handoff_by_artifact: dict[str, list[dict[str, Any]]] = {}
    for row in handoff_rows:
        handoff_by_artifact.setdefault(row["artifact"], []).append(row)
    cross_package_edges: list[dict[str, Any]] = []
    for artifact, rows in handoff_by_artifact.items():
        provides = [row for row in rows if row["direction"] == "provide"]
        consumes = [row for row in rows if row["direction"] == "consume"]
        path_like = "/" in artifact or bool(re.search(r"\.[A-Za-z0-9]{1,8}$", artifact))
        if not provides:
            for row in consumes:
                errors.append(
                    f"缺少生产方: {row['package_code']}/{row['global_task_code']} 消费 {artifact}，但没有提供方"
                    "（跨包接口交接请核对双方 handoff.artifact 是否逐字使用同一个设计接口编号，不要各自改写描述；"
                    f"可用的设计接口编号：{ '、'.join(sorted(item.code for item in design.interfaces)) or '无' }）"
                )
            continue
        if not consumes:
            for row in provides:
                errors.append(
                    f"悬空跨包产物: {row['package_code']}/{row['global_task_code']} 提供 {artifact} 但没有消费方"
                    "（handoff 只声明真正跨包交付的产物；跨包接口请使用设计接口编号并确保消费方 handoff.artifact 逐字一致，"
                    "仅本包内部或最终交付产物不要声明 provide）"
                )
        if len({row["global_task_code"] for row in provides}) > 1:
            errors.append(
                f"重复生产方: 跨包产物 {artifact} 有多个提供任务 ("
                + "、".join(sorted({row["global_task_code"] for row in provides}))
                + ")"
            )
        for row in provides:
            task = task_by_code.get(row["global_task_code"])
            if task is None:
                continue
            if path_like and artifact not in task.outputs:
                errors.append(
                    f"交付路径不符: {row['package_code']}/{row['global_task_code']} 声明提供 {artifact}，"
                    f"但 outputs 为 {task.outputs}"
                )
            elif not path_like and not any(
                artifact in str(value) or str(value) in str(row["evidence"])
                for value in [artifact, *row["evidence"].split()]
            ):
                # Non-path artifact ids must still be grounded in a real output.
                if not task.outputs:
                    errors.append(
                        f"交付路径不符: {row['package_code']}/{row['global_task_code']} 没有可核对的 outputs"
                    )
        for consumer in consumes:
            provider_rows = [
                row
                for row in provides
                if row["other_package"] == consumer["package_code"]
                and consumer["other_package"] == row["package_code"]
            ]
            if not provider_rows:
                # Be tolerant when only one side filled counterparty; still
                # require a unique provider task in the declared other package.
                provider_rows = [
                    row for row in provides if row["package_code"] == consumer["other_package"]
                ]
            if not provider_rows:
                errors.append(
                    f"缺少生产方: {consumer['package_code']}/{consumer['global_task_code']} 消费 {artifact}，"
                    f"在 {consumer['other_package']} 中找不到对应提供方"
                )
                continue
            provider_codes = {row["global_task_code"] for row in provider_rows}
            if len(provider_codes) > 1:
                errors.append(
                    f"重复生产方: {consumer['package_code']}/{consumer['global_task_code']} 消费的 {artifact} "
                    "对应多个生产任务"
                )
                continue
            provider_code = next(iter(provider_codes))
            provider_task = task_by_code.get(provider_code)
            consumer_task = task_by_code.get(consumer["global_task_code"])
            if provider_task is None or consumer_task is None:
                continue
            if path_like:
                if artifact not in provider_task.outputs:
                    errors.append(
                        f"交付路径不符: 生产任务 {provider_code} 的 outputs 不包含 {artifact}"
                    )
                for ref in consumer_task.inputs:
                    if "/" in ref or re.search(r"\.[A-Za-z0-9]{1,8}$", ref):
                        if ref != artifact:
                            errors.append(
                                f"交付路径不符: 消费任务 {consumer_task.code} 期望 {ref}，生产任务 {provider_code} 交付 {artifact}"
                            )
                if artifact not in consumer_task.inputs and not any(
                    artifact == ref for ref in consumer_task.inputs
                ):
                    # Cross-package consumption is connected by handoff even
                    # when inputs only names an interface.
                    pass
            defer_edge = deferrable_artifacts is not None and artifact in deferrable_artifacts
            if not defer_edge and provider_code not in consumer_task.depends_on:
                consumer_task.depends_on = sorted(set(consumer_task.depends_on) | {provider_code})
                cross_package_edges.append(
                    {
                        "from": consumer_task.code,
                        "to": provider_code,
                        "artifact": artifact,
                        "via": "handoff",
                    }
                )
    # Cross-package input references by producer output path.
    for task in all_tasks:
        for ref in task.inputs:
            if ref.startswith("C") and ref in {item.code for item in design.interfaces}:
                continue
            if not ("/" in ref or re.search(r"\.[A-Za-z0-9]{1,8}$", ref)):
                if ref not in {item.code for item in design.interfaces}:
                    errors.append(f"{task.code} 输入引用不存在: {ref}")
                continue
            owners = producers.get(ref) or []
            if not owners:
                # Also allow write_set producer paths? Prompt says outputs.
                errors.append(
                    f"{task.code} 输入引用不存在或未被任何任务产出: {ref}"
                    "（inputs 只能填设计接口编号或上游任务 outputs 路径；既有仓库文件/配置常量请写在 description，不要作为生产依赖）"
                )
                continue
            if len(owners) > 1:
                errors.append(f"重复生产方: 输入引用 {ref} 对应多个生产任务")
                continue
            producer_pkg, producer_code = owners[0]
            if producer_pkg != task.parent:
                if producer_code not in task.depends_on:
                    task.depends_on = sorted(set(task.depends_on) | {producer_code})
                    cross_package_edges.append(
                        {
                            "from": task.code,
                            "to": producer_code,
                            "artifact": ref,
                            "via": "input",
                        }
                    )
            else:
                if producer_code != task.code and producer_code not in task.depends_on:
                    errors.append(
                        f"{task.code} 的 inputs 引用了 {ref}，但未依赖本包生产任务 {producer_code}"
                    )
    # Validate global depends_on existence, cycles and reachability.
    for task in all_tasks:
        if task.code in task.depends_on:
            errors.append(f"{task.code} 存在自依赖")
        for dep in task.depends_on:
            if dep not in task_by_code:
                errors.append(f"{task.code} 悬空依赖 {dep}")
    graph_map = {task.code: list(task.depends_on) for task in all_tasks}
    reachable = _commands_for_reachability(graph_map)
    # Write conflicts: same/overlapping write paths must be explicitly ordered
    # by task dependency or by an explicit serial package dependency.  Adding
    # an edge here only follows a declared dependency; free-form package order
    # never serializes unrelated tasks.
    added_serial_edges = False
    remaining_overlaps: list[tuple[TaskCard, TaskCard, str]] = []
    for index, left in enumerate(all_tasks):
        for right in all_tasks[index + 1 :]:
            overlap = [
                (a, b)
                for a in left.write_set
                for b in right.write_set
                if _overlap_path(a, b)
            ]
            if not overlap:
                continue
            if right.code in reachable.get(left.code, set()) or left.code in reachable.get(
                right.code, set()
            ):
                continue
            if right.parent in package_reach.get(left.parent, set()):
                # left package depends on right package -> left task comes later.
                left.depends_on = sorted(set(left.depends_on) | {right.code})
                cross_package_edges.append(
                    {
                        "from": left.code,
                        "to": right.code,
                        "artifact": overlap[0][0],
                        "via": "write_ownership_serial",
                    }
                )
                added_serial_edges = True
            elif left.parent in package_reach.get(right.parent, set()):
                # right package depends on left package -> right task comes later.
                right.depends_on = sorted(set(right.depends_on) | {left.code})
                cross_package_edges.append(
                    {
                        "from": right.code,
                        "to": left.code,
                        "artifact": overlap[0][0],
                        "via": "write_ownership_serial",
                    }
                )
                added_serial_edges = True
            else:
                remaining_overlaps.append((left, right, overlap[0][0]))
    graph_map = {task.code: list(task.depends_on) for task in all_tasks}
    try:
        TopologicalSorter(graph_map).prepare()
    except CycleError as exc:
        errors.append("任务图有环: " + " -> ".join(str(item) for item in exc.args[1]))
    if added_serial_edges:
        reachable = _commands_for_reachability(graph_map)
    for left, right, path in remaining_overlaps:
        if right.code in reachable.get(left.code, set()) or left.code in reachable.get(
            right.code, set()
        ):
            continue
        if path in producers and len(producers.get(path) or []) > 1:
            errors.append(
                f"重复生产方: 交付物 {path} 由多个任务产出 ("
                + "、".join(code for _pkg, code in producers[path])
                + ")"
            )
        errors.append(
            f"写入冲突无先后依赖: {left.code} / {right.code} 写同一路径 {path}"
        )
    # Outputs must be distinct producers across the graph (already checked above).
    # Acceptance commands must reference files produced by self or upstream tasks,
    # or files proven to already exist in the authorized repository baseline.
    all_produced: dict[str, list[str]] = {}
    for task in all_tasks:
        for path in {*task.write_set, *task.outputs}:
            all_produced.setdefault(path, []).append(task.code)
    evidence = repository_evidence or {}
    existing_files = {str(item) for item in (evidence.get("files") or [])} if evidence.get("authorized") else set()
    existing_content: dict[str, dict[str, Any]] = {}
    if existing_files:
        for row in evidence.get("evidence") or []:
            if isinstance(row, dict) and row.get("path"):
                existing_content[str(row["path"])] = row
    for task in all_tasks:
        upstream = reachable.get(task.code, set())
        for check in task.acceptance:
            for raw_ref, ref, selector in _acceptance_cmd_file_refs(check.cmd):
                owners = all_produced.get(ref, [])
                if not owners:
                    if ref in existing_files:
                        row = existing_content.get(ref) or {}
                        content = str(row.get("content") or "")
                        if selector and content and not row.get("truncated"):
                            selector_name = selector.split("::")[-1].split("[")[0]
                            if selector_name and selector_name not in content:
                                errors.append(
                                    f"{task.code} 验收引用了仓库基线中尚未存在的测试用例: {raw_ref}"
                                    "（该文件已在授权仓库中，但证据内容中找不到该用例名；"
                                    "不能提前依赖未来任务要新增的测试用例，请先声明对创建任务的上游依赖或改用当前可运行的检查）"
                                )
                        continue
                    errors.append(
                        f"{task.code} 验收引用了尚未生成的文件: {raw_ref}"
                        "（没有任何任务产出该文件；请把最小自检测试文件加入本任务 write_set 并列入 outputs，"
                        "验收命令只能引用本任务实际产出、上游任务 outputs/write_set 中已有的文件或授权仓库基线已存在的文件）"
                    )
                    continue
                valid_owner = any(
                    owner == task.code or owner in upstream for owner in owners
                )
                if not valid_owner:
                    errors.append(
                        f"{task.code} 验收引用了尚未由上游生成的文件: {raw_ref}"
                        f"（该文件由其他任务 {'、'.join(owners)} 产出，但不在本任务或其上游依赖中；"
                        "不能依赖任务完成时尚未创建的测试，请改用本任务即可运行的检查或修正依赖与验收范围）"
                    )
    # P0/P1 global implementation & test coverage (sources or acceptance refs).
    known_index_requirement = {row["index"]: row["requirement_code"] for row in acceptance_index}
    requirement_tasks: dict[str, list[TaskCard]] = {}
    for task in all_tasks:
        refs = _criterion_refs_for_task(task, acceptance_index)
        requirement_codes = {known_index_requirement[ref] for ref in refs if ref in known_index_requirement}
        requirement_codes.update(source for source in task.sources if re.fullmatch(r"[FN]-?\d+", source) or re.fullmatch(r"[FN]\d+", source))
        for code in requirement_codes:
            requirement_tasks.setdefault(code, []).append(task)
    for item in spec.features:
        if item.priority not in {"P0", "P1"}:
            continue
        related = requirement_tasks.get(item.code, [])
        if not any(task.kind in {"impl", "integration"} for task in related):
            errors.append(f"{item.code} 缺少实现或集成任务")
        if not any(task.kind == "test" for task in related):
            errors.append(f"{item.code} 缺少测试任务")
    # Capacity and point constraints.
    total_points = sum(task.points for task in all_tasks)
    if total_points > capacity_points:
        errors.append(f"总点数 {total_points} 超过容量 {capacity_points}")
    for task in all_tasks:
        if task.points > max_points_per_task:
            errors.append(f"{task.code} 点数超过 {max_points_per_task}")
    if not any((assignment.acceptance_indexes) for assignment in packages_output.assignments):
        errors.append("工作包未绑定任何验收标准")
    graph = TaskGraph(
        tasks=[task_by_code[code] for code in sorted(task_by_code, key=lambda c: _task_code_key(c))],
        work_packages=packages,
        capacity=capacity_points,
    )
    meta = {
        "local_to_global": local_to_global,
        "cross_package_dependencies": cross_package_edges,
        "handoffs": handoff_rows,
        "producers": {path: [{"package": pkg, "task": code} for pkg, code in owners] for path, owners in producers.items()},
        "acceptance_index": acceptance_index,
        "package_assignments": [item.model_dump() for item in packages_output.assignments],
    }
    return graph, meta, list(dict.fromkeys(errors))


# ---------------------------------------------------------------------------
# Review validation / combination


def _normalize_review_finding_ids(output: Any, role: str) -> None:
    """Assign deterministic, role-scoped finding ids regardless of model output."""
    prefix = "PR" if role == "product" else "TR"
    if output is None:
        return
    if isinstance(output, dict):
        findings = output.get("findings") or []
        for index, finding in enumerate(findings, start=1):
            if isinstance(finding, dict):
                finding["id"] = f"{prefix}-{index:03d}"
        return
    for index, finding in enumerate(getattr(output, "findings", None) or [], start=1):
        if hasattr(finding, "id"):
            finding.id = f"{prefix}-{index:03d}"


def _program_findings(program_errors: Iterable[str] | None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for error in program_errors or []:
        text = str(error).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        rows.append(
            {
                "id": f"SYS-{len(rows) + 1:03d}",
                "severity": "blocking",
                "source": "程序校验",
                "task_location": "",
                "message": text,
                "counterexample": text,
                "impact": text,
                "minimal_fix": "",
                "recheck": "",
            }
        )
    return rows


def _all_review_finding_ids(
    reviews: dict[str, Any], program_errors: Iterable[str] | None = None
) -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for role, prefix in (("product", "PR"), ("technical", "TR")):
        output = (reviews.get(role) or {}).get("output") or {}
        for index, finding in enumerate(output.get("findings") or [], start=1):
            if not isinstance(finding, dict):
                continue
            fid = f"{prefix}-{index:03d}"
            rows[fid] = {**finding, "id": fid, "role": role}
    for finding in _program_findings(program_errors):
        rows[finding["id"]] = {"role": "program", **finding}
    return rows


_REVIEW_PLACEHOLDER_TEXT = {
    "已看",
    "看过",
    "已检查",
    "检查过",
    "已核对",
    "核对过",
    "看过了",
    "无",
    "没有",
    "通过",
    "ok",
    "okay",
    "pass",
    "yes",
    "是",
    "否",
    "na",
    "none",
    "同上",
    "见上",
    "略",
    "好",
    "可以",
    "没问题",
}

_TECHNICAL_REVIEW_CATEGORIES = TECHNICAL_REVIEW_CATEGORIES


def _substantive_review_text(value: Any, *, min_length: int = 4) -> bool:
    text = str(value or "").strip()
    if len(text) < min_length:
        return False
    normalized = re.sub(r"[\s。.，,；;:：!！?？、\-_/\\]+", "", text).lower()
    if not normalized:
        return False
    return normalized not in _REVIEW_PLACEHOLDER_TEXT


def _canonical_technical_category(value: Any) -> str:
    return canonical_technical_category(value)


def _task_supports_acceptance(
    task: TaskCard,
    *,
    acceptance_index: list[dict[str, Any]],
    index: str,
    requirement_code: str,
) -> bool:
    if index in _criterion_refs_for_task(task, acceptance_index):
        return True
    return bool(requirement_code and requirement_code in set(task.sources or []))


def validate_product_review(
    output: ProductReviewOutput,
    *,
    plan_version: int,
    acceptance_index: list[dict[str, Any]],
    task_by_code: dict[str, TaskCard],
) -> list[str]:
    _normalize_review_finding_ids(output, "product")
    errors: list[str] = []
    if output.plan_version != plan_version:
        errors.append(
            f"产品评审针对计划版本 {output.plan_version}，当前版本为 {plan_version}，旧答复不能用于新版本"
        )
    index_by = {row["index"]: row for row in acceptance_index}
    seen: set[str] = set()
    if output.verdict == "pass" and not output.coverage:
        errors.append("产品评审 verdict=pass 时必须逐条给出 coverage")
    for position, item in enumerate(output.coverage):
        if item.acceptance_index not in index_by:
            errors.append(f"产品评审 coverage[{position}] 引用不存在的验收索引 {item.acceptance_index}")
            continue
        row = index_by[item.acceptance_index]
        if item.acceptance_index in seen:
            errors.append(f"产品评审 coverage 重复核对 {item.acceptance_index}")
        seen.add(item.acceptance_index)
        if item.requirement_code and item.requirement_code != row["requirement_code"]:
            errors.append(
                f"产品评审 coverage[{position}] 需求编号与验收索引不匹配: {item.acceptance_index}"
            )
        if not _substantive_review_text(item.acceptance_criterion, min_length=2):
            errors.append(f"产品评审 coverage[{position}] 缺少对应验收标准描述")
        if not _substantive_review_text(item.judgment_basis):
            errors.append(f"产品评审 coverage[{position}] 缺少具体判断依据")
        if not _substantive_review_text(item.expected_verification_result):
            errors.append(f"产品评审 coverage[{position}] 缺少预期验证结果")
        for task_code in item.task_codes:
            if task_code not in task_by_code:
                errors.append(f"产品评审 coverage[{position}] 引用不存在的任务 {task_code}")
        valid_impl: list[str] = []
        for task_code in item.implementation_task_codes:
            task = task_by_code.get(task_code)
            if task is None:
                errors.append(f"产品评审 coverage[{position}] 实现任务 {task_code} 不存在")
                continue
            if task.kind not in {"impl", "integration"}:
                errors.append(
                    f"产品评审 coverage[{position}] 实现任务 {task_code} 类型为 {task.kind}，应为 impl/integration"
                )
                continue
            if not _task_supports_acceptance(
                task,
                acceptance_index=acceptance_index,
                index=item.acceptance_index,
                requirement_code=row["requirement_code"],
            ):
                errors.append(
                    f"产品评审 coverage[{position}] 实现任务 {task_code} 未关联验收条目 {item.acceptance_index}"
                )
                continue
            valid_impl.append(task_code)
        valid_verification: list[str] = []
        for task_code in item.verification_task_codes:
            task = task_by_code.get(task_code)
            if task is None:
                errors.append(f"产品评审 coverage[{position}] 验证任务 {task_code} 不存在")
                continue
            if task.kind != "test":
                test_codes = sorted(
                    code
                    for code, task in task_by_code.items()
                    if str(getattr(task, "kind", "") or "") == "test"
                )
                hint = (
                    f"（当前计划中的 test 任务：{'、'.join(test_codes)}）"
                    if test_codes
                    else "（当前计划没有 test 任务，请先补齐测试任务规划）"
                )
                errors.append(
                    f"产品评审 coverage[{position}] 验证任务 {task_code} 类型为 {task.kind}，应为 test；"
                    f"verification_task_codes 只能填写 kind=test 的测试任务，不能填写 integration/impl 实现任务{hint}"
                )
                continue
            if not _task_supports_acceptance(
                task,
                acceptance_index=acceptance_index,
                index=item.acceptance_index,
                requirement_code=row["requirement_code"],
            ):
                errors.append(
                    f"产品评审 coverage[{position}] 验证任务 {task_code} 未关联验收条目 {item.acceptance_index}"
                )
                continue
            valid_verification.append(task_code)
        valid_steps = [
            step for step in item.manual_verification_steps
            if _substantive_review_text(step, min_length=2)
        ]
        if len(valid_steps) != len(item.manual_verification_steps):
            errors.append(f"产品评审 coverage[{position}] 人工检查步骤为空或过于笼统")
        if item.status == "完整":
            if not item.implementation_task_codes:
                errors.append(
                    f"产品评审 coverage[{position}] 状态为完整但缺少对应实现任务"
                )
            elif not valid_impl:
                errors.append(
                    f"产品评审 coverage[{position}] 状态为完整但没有有效实现任务"
                )
            if bool(row.get("manual")):
                if not valid_steps:
                    errors.append(
                        f"产品评审 coverage[{position}] 人工验收项 {item.acceptance_index} 缺少人工检查步骤"
                    )
            else:
                if not item.verification_task_codes:
                    errors.append(
                        f"产品评审 coverage[{position}] 自动化验收项 {item.acceptance_index} 缺少对应测试任务"
                    )
                elif not valid_verification:
                    errors.append(
                        f"产品评审 coverage[{position}] 自动化验收项 {item.acceptance_index} 没有有效测试任务"
                    )
        if output.verdict == "pass" and item.status != "完整":
            errors.append(
                f"产品评审 verdict=pass 但 {item.acceptance_index} 状态为 {item.status}"
            )
    missing = [row["index"] for row in acceptance_index if row["index"] not in seen]
    if missing:
        errors.append("产品评审遗漏验收条目: " + "、".join(missing[:12]))
    ids: set[str] = set()
    for position, finding in enumerate(output.findings):
        if finding.id in ids:
            errors.append(f"产品评审 finding 编号重复: {finding.id}")
        ids.add(finding.id)
        if output.verdict == "pass" and finding.severity.strip().lower() in {
            "blocking", "blocker", "critical", "严重", "阻断",
        }:
            errors.append(f"产品评审 verdict=pass 但发现阻断问题 {finding.id}")
    if output.verdict in {"revise", "escalate"} and not output.findings:
        errors.append(f"产品评审 verdict={output.verdict} 时必须给出 findings")
    return errors


def validate_technical_review(
    output: TechnicalReviewOutput,
    *,
    plan_version: int,
    task_by_code: dict[str, TaskCard],
) -> list[str]:
    _normalize_review_finding_ids(output, "technical")
    errors: list[str] = []
    if output.plan_version != plan_version:
        errors.append(
            f"技术评审针对计划版本 {output.plan_version}，当前版本为 {plan_version}，旧答复不能用于新版本"
        )
    if output.verdict == "pass" and not output.coverage:
        errors.append("技术评审 verdict=pass 时必须给出 coverage")
    seen_categories: set[str] = set()
    applicable_count = 0
    for position, item in enumerate(output.coverage):
        category = _canonical_technical_category(item.category)
        if not category:
            errors.append(f"技术评审 coverage[{position}] 类别无法识别: {item.category}")
        else:
            seen_categories.add(category)
        if not _substantive_review_text(item.check_object, min_length=2):
            errors.append(f"技术评审 coverage[{position}] 检查对象不明确")
        if not _substantive_review_text(item.basis):
            errors.append(f"技术评审 coverage[{position}] 缺少具体依据")
        for task_code in item.task_codes:
            if task_code not in task_by_code:
                errors.append(f"技术评审 coverage[{position}] 引用不存在的任务 {task_code}")
        if not item.applicable:
            if not _substantive_review_text(item.not_applicable_reason):
                errors.append(f"技术评审 coverage[{position}] 标记为不适用但未说明原因")
        else:
            applicable_count += 1
            if output.verdict == "pass" and item.conclusion != "通过":
                errors.append(
                    f"技术评审 verdict=pass 但 coverage[{position}] 结论为 {item.conclusion}"
                )
    missing_categories = [category for category in _TECHNICAL_REVIEW_CATEGORIES if category not in seen_categories]
    if missing_categories:
        errors.append("技术评审 coverage 缺少必备检查类别: " + "、".join(missing_categories))
    if output.verdict == "pass" and applicable_count == 0:
        errors.append("技术评审将所有检查标为不适用，不能判定通过")
    ids: set[str] = set()
    for finding in output.findings:
        if finding.id in ids:
            errors.append(f"技术评审 finding 编号重复: {finding.id}")
        ids.add(finding.id)
        for task_code in finding.task_codes:
            if task_code not in task_by_code:
                errors.append(f"技术评审 finding {finding.id} 引用不存在的任务 {task_code}")
        if output.verdict == "pass" and finding.severity.strip().lower() in {
            "blocking", "blocker", "critical", "严重", "阻断",
        }:
            errors.append(f"技术评审 verdict=pass 但发现阻断问题 {finding.id}")
    if output.verdict in {"revise", "escalate"} and not output.findings:
        errors.append(f"技术评审 verdict={output.verdict} 时必须给出 findings")
    return errors


def validate_repair(
    output: RepairOutput,
    *,
    plan_version: int,
    reviews: dict[str, Any],
    package_codes: Iterable[str],
    task_codes: Iterable[str],
    acceptance_index: list[dict[str, Any]],
    program_errors: list[str] | None = None,
) -> list[str]:
    errors: list[str] = []
    if output.base_version != plan_version:
        errors.append(
            f"计划返修基于版本 {output.base_version}，当前计划版本为 {plan_version}，过期意见不能套用于新版"
        )
    findings = _all_review_finding_ids(reviews, program_errors or [])
    expected_ids = set(findings)
    resolved_ids: list[str] = []
    resolution_ids: set[str] = set()
    for position, item in enumerate(output.resolutions):
        if item.opinion_id in resolution_ids:
            errors.append(f"resolutions 重复处理意见 {item.opinion_id}")
        resolution_ids.add(item.opinion_id)
        resolved_ids.append(item.opinion_id)
        if expected_ids and item.opinion_id not in expected_ids:
            errors.append(f"resolutions[{position}] 引用了不存在的评审意见 {item.opinion_id}")
    missing = sorted(expected_ids - set(resolved_ids))
    if missing:
        errors.append("resolutions 遗漏评审意见: " + "、".join(missing))
    if output.status == "blocked" and not output.blockers:
        errors.append("返修 status=blocked 时必须列出 blockers")
    if (
        output.status == "blocked"
        and output.resolutions
        and all(item.disposition != "需裁决" for item in output.resolutions)
    ):
        errors.append(
            "返修 status=blocked 但 resolutions 中没有任何 需裁决 项（字段：status/resolutions）；"
            "若所有意见均可在允许范围内修复，必须返回 status=ready 并给出 changes 和 rechecks；"
            "只有确实需要人工决定、版本过期、修改范围不明确或目标任务已执行时才能返回 blocked，"
            "此时请把对应意见标为 需裁决 并在 blockers 中说明原因"
        )
    if output.status == "ready":
        if output.blockers:
            errors.append("返修 status=ready 时不应同时列出 blockers")
        if any(item.disposition == "需裁决" for item in output.resolutions):
            errors.append("存在需裁决意见时不能返回 ready，应交人工处理")
        if not output.changes:
            errors.append("返修 status=ready 时 changes 不能为空")
        if not output.rechecks:
            errors.append("返修 status=ready 时 rechecks 不能为空")
        if not program_errors and not (output.resolutions and all(item.disposition == "已有证据" for item in output.resolutions)):
            # Changes are still required whenever a revise verdict asks for edits.
            pass
    known_packages = set(package_codes)
    for code in output.affected_packages:
        if code not in known_packages:
            errors.append(f"affected_packages 引用了不存在的工作包 {code}")
    known_tasks = set(task_codes)
    known_indexes = {row["index"] for row in acceptance_index}
    for position, change in enumerate(output.changes):
        raw_obj = change.object_id
        field_match = re.match(r"^(W\d+-\d+)(?:\.[A-Za-z_][A-Za-z0-9_.]*)?$", raw_obj)
        obj = field_match.group(1) if field_match else raw_obj
        if re.match(r"W\d+-\d+", obj):
            if obj not in known_tasks:
                errors.append(
                    f"changes[{position}] 引用了不存在的任务 {obj}（字段 changes[{position}].object_id）；"
                    "object_id 只能引用当前计划中已存在的任务、工作包或验收索引；若返修需要在重新生成任务阶段新增/修改任务，"
                    "请改为引用所属现有工作包代码或对应验收索引 AC-xxx，不要引用尚未生成的新任务编号"
                )
        elif obj.startswith("W") and obj not in known_packages:
            errors.append(f"changes[{position}] 引用了不存在的工作包 {obj}")
        elif obj.startswith("AC-") and obj not in known_indexes:
            errors.append(f"changes[{position}] 引用了不存在的验收索引 {obj}")
    # If findings clearly point at an earlier stage, restart_stage must not be later.
    earliest = _earliest_restart_stage(findings, program_errors or [])
    if earliest and int(output.restart_stage) > int(earliest):
        errors.append(
            f"restart_stage 必须从最早受影响阶段 {earliest} 重新生成，不能只从 {output.restart_stage} 开始"
        )
    return errors


def _earliest_restart_stage(findings: dict[str, Any], program_errors: list[str]) -> str:
    inferred = "08"

    def lower(stage: str) -> None:
        nonlocal inferred
        inferred = min(inferred, stage, key=lambda item: int(item) if item.isdigit() else 99)

    for finding in findings.values():
        source = str(finding.get("source") or "").lower()
        location = str(finding.get("task_location") or "").lower()
        blob = " ".join(
            str(finding.get(key) or "")
            for key in ("source", "task_location", "minimal_fix", "counterexample", "failure_condition", "impact")
        )
        has_task_or_package = bool(re.search(r"\bw\d+(?:-\d+)?\b", location)) or any(
            key in source for key in ("05", "task", "任务", "write_set", "测试", "验收命令")
        )
        missing_task = location in {"", "缺失", "无", "missing", "none"} or "no task" in location
        if any(key in source for key in ("04", "package", "工作包", "分工", "归属", "协作")) or any(
            word in blob for word in ("工作包边界", "分工错误", "重复主责", "写入归属", "缺少工作包")
        ):
            lower("04")
        if any(key in source for key in ("03", "strategy", "策略", "contract", "契约")) or any(
            word in blob for word in ("接口分工", "接口契约不一致", "跨模块契约不一致", "contracts")
        ):
            lower("03")
        if missing_task and (
            any(key in source for key in ("02", "understanding", "需求核对", "需求", "spec", "验收标准"))
            or any(word in blob for word in ("遗漏验收", "漏掉验收", "验收标准未进入", "需求核对"))
        ):
            lower("02")
        if has_task_or_package or any(
            key in blob
            for key in (
                "缺少断言", "测试只", "假数据", "未生成", "验收命令", "依赖", "循环", "写入冲突",
                "任务卡", "实现任务", "测试任务", "重读", "重新读取", "断言",
            )
        ):
            lower("05")
    if program_errors:
        # Program validation runs on the assembled task graph after stage 05.
        # Some error explanations mention design interface codes or packages as
        # guidance text, but the defect is still fixed by regenerating stage 05
        # tasks, not by rewriting approved strategy or stage-04 assignments.
        lower("05")
    return "" if inferred == "08" else inferred


def _targeted_repair_packages(
    repair_output: RepairOutput,
    packages_output: PackagesOutput,
    strategy_output: StrategyOutput,
    *,
    restart_stage: str,
) -> set[str]:
    """Resolve which packages actually need regeneration for a repair round."""
    all_codes = [item.code for item in packages_output.work_packages]
    all_set = set(all_codes)
    if int(restart_stage) < 5:
        return all_set
    module_by_pkg = {item.code: item.module for item in packages_output.work_packages}
    direct: set[str] = set()
    chunks: list[str] = []
    for code in repair_output.affected_packages:
        if code in all_set:
            direct.add(code)
    for change in repair_output.changes:
        obj = str(change.object_id or "")
        match = re.match(r"^(W\d+)(?:-\d+)?(?:\.[A-Za-z_][A-Za-z0-9_.]*)?$", obj)
        if match and match.group(1) in all_set:
            direct.add(match.group(1))
        chunks.extend(
            [obj, change.original_issue, change.change_requirement, *change.must_keep]
        )
    for item in repair_output.resolutions:
        chunks.extend([item.opinion_id, item.rationale, item.evidence])
    for item in repair_output.rechecks:
        chunks.extend([item.opinion_id, item.check, item.expected])
    if not direct:
        # Without any concrete scope we must not leave stale packages behind.
        direct = set(all_set)

    dependents: dict[str, set[str]] = {code: set() for code in all_codes}
    for assignment in packages_output.assignments:
        if assignment.package_code not in all_set:
            continue
        for dependency in assignment.dependencies:
            if dependency in dependents and dependency != assignment.package_code:
                dependents[dependency].add(assignment.package_code)
    targeted = set(direct)
    queue = list(direct)
    while queue:
        current = queue.pop()
        for consumer in dependents.get(current, set()):
            if consumer not in targeted:
                targeted.add(consumer)
                queue.append(consumer)

    text = " ".join(str(item or "") for item in chunks)
    lower = text.lower()
    contract_hits = [
        contract
        for contract in strategy_output.contracts
        if str(contract.interface_code or "").lower() in lower
        or str(contract.provider_module or "").lower() in lower
        or any(str(module or "").lower() in lower for module in contract.consumer_modules)
    ]
    resource_hits = [
        resource
        for resource in strategy_output.shared_resources
        if str(resource.resource or "").lower() in lower
        or str(resource.owner_module or "").lower() in lower
    ]
    scope_keywords = (
        "接口", "契约", "contract", "共享资源", "shared resource", "shared_resource",
        "handoff", "交付路径", "跨包", "写入归属", "write_ownership",
    )
    if any(keyword in lower for keyword in scope_keywords) or contract_hits or resource_hits:
        modules = {module_by_pkg.get(code, "") for code in targeted if module_by_pkg.get(code)}
        changed = True
        while changed:
            changed = False
            for contract in strategy_output.contracts:
                contract_modules = {contract.provider_module, *contract.consumer_modules}
                if (
                    contract_modules & modules
                    or str(contract.interface_code or "").lower() in lower
                    or any(str(module or "").lower() in lower for module in contract_modules)
                ) and not contract_modules <= modules:
                    modules.update(contract_modules)
                    changed = True
            for resource in strategy_output.shared_resources:
                resource_modules = {resource.owner_module}
                for constraint in resource.serial_constraints:
                    for module in set(module_by_pkg.values()):
                        if module and module in str(constraint):
                            resource_modules.add(module)
                if (
                    resource_modules & modules
                    or str(resource.resource or "").lower() in lower
                    or str(resource.owner_module or "").lower() in lower
                ) and not resource_modules <= modules:
                    modules.update(resource_modules)
                    changed = True
            for dependency in strategy_output.dependencies:
                dependency_modules = {dependency.provider, dependency.consumer}
                if dependency_modules & modules and not dependency_modules <= modules:
                    modules.update(dependency_modules)
                    changed = True
        for code, module in module_by_pkg.items():
            if module in modules:
                targeted.add(code)
    return targeted & all_set


def combine_review_verdicts(product: dict[str, Any], technical: dict[str, Any]) -> str:
    """escalate > revise > pass; missing/failed reviews never pass."""
    for review in (product, technical):
        if review.get("status") != "completed" or not isinstance(review.get("output"), dict):
            return "incomplete"
    p = str((product.get("output") or {}).get("verdict") or "")
    t = str((technical.get("output") or {}).get("verdict") or "")
    if "escalate" in {p, t}:
        return "escalate"
    if "revise" in {p, t}:
        return "revise"
    if p == "pass" and t == "pass":
        return "pass"
    return "incomplete"


# ---------------------------------------------------------------------------
# Model call with bounded format/validation retries


def _parse_json_result(result: Any) -> tuple[Any, str]:
    parsed = getattr(result, "parsed", None)
    if isinstance(parsed, dict):
        return parsed, ""
    text = getattr(result, "text", "") or ""
    try:
        value = _extract_json(text)
        if isinstance(value, dict):
            return value, ""
    except Exception:  # noqa: BLE001
        pass
    try:
        loaded = json.loads(text)
        if isinstance(loaded, dict):
            return loaded, ""
    except Exception:  # noqa: BLE001
        pass
    return None, "回复不是合法的 JSON 对象"


async def _call_stage(
    *,
    bench: Any,
    session_id: str,
    role_ctx: RoleContext,
    stage_code: str,
    prompts: PromptBundle,
    material: dict[str, Any],
    schema_cls: type[BaseModel],
    validate: Callable[[BaseModel], list[str]],
    format_retries: int,
    validation_retries: int,
    timeout: float,
    operation: str,
    initial_feedback: list[str] | None = None,
) -> dict[str, Any]:
    """Call one stage with separate format & validation retry budgets."""
    system = prompts.system_for(role_ctx.system_prefix(), stage_code)
    schema = schema_cls.model_json_schema()
    feedback = [str(item) for item in (initial_feedback or [])]
    format_failures = 0
    validation_failures = 0
    attempts = 0
    retries = 0
    calls: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    started = time.monotonic()
    last_output: BaseModel | None = None
    last_errors: list[str] = []
    last_issues: list[dict[str, Any]] = []
    previous_output: Any = None
    seen_fingerprints: dict[str, int] = {}
    repeated_any = False
    plan_version = material.get("plan_version")
    package_raw = material.get("package")
    package_code = str(package_raw.get("code") or "") if isinstance(package_raw, dict) else ""
    prompt_versions = {
        code: copy.deepcopy(prompts.versions[code])
        for code in ("01", stage_code)
        if code in prompts.versions
    }

    def add_diagnostic(
        *,
        validation_result: str,
        error_type: str = "",
        issues: list[dict[str, Any]] | None = None,
        repeated: bool = False,
        repeat_count: int = 1,
        duration_ms: int = 0,
        tokens_in: int = 0,
        tokens_out: int = 0,
        finish_reason: str = "",
        model: str = "",
        usage_known: bool = True,
        feedback_sent: list[str] | None = None,
        message: str = "",
    ) -> None:
        rows = list(issues or [])
        field_paths = [str(row.get("field_path")) for row in rows if row.get("field_path")]
        diagnostic: dict[str, Any] = {
            "session_id": session_id,
            "plan_version": plan_version,
            "stage": stage_code,
            "package_code": package_code,
            "operation": operation,
            "role_template": str(getattr(role_ctx.bot, "role_template", "") or ""),
            "model": model or str(getattr(role_ctx.bot, "model", "") or ""),
            "prompt_versions": copy.deepcopy(prompt_versions),
            "attempt": attempts,
            "duration_ms": duration_ms,
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "usage_known": usage_known,
            "finish_reason": finish_reason,
            "validation_result": validation_result,
            "error_type": error_type,
            "field_path": field_paths[0] if field_paths else "",
            "field_paths": field_paths[: _DIAGNOSTIC_MAX_FEEDBACK_ITEMS],
            "issues": _diagnostic_issue_rows(rows),
            "feedback_sent": _feedback_snapshot(feedback_sent or []),
            "repeated_error": repeated,
            "repeat_count": repeat_count,
        }
        if message:
            diagnostic["message"] = message
        diagnostics.append(diagnostic)

    def count_fingerprint(issues: list[dict[str, Any]]) -> tuple[bool, int, str]:
        fingerprint = _error_fingerprint(issues)
        count = seen_fingerprints.get(fingerprint, 0) + 1
        seen_fingerprints[fingerprint] = count
        return count > 1, count, fingerprint

    while True:
        attempts += 1
        if attempts > 1:
            retries += 1
        sent_feedback = _limit_feedback(feedback)
        payload = {
            **material,
            "schema": schema,
            "validation_feedback": sent_feedback,
        }
        if attempts > 1 and previous_output is not None:
            # Only on retries: let the model target corrections while requiring
            # a complete replacement output under the full schema.
            payload["previous_output"] = previous_output
        call_started = time.monotonic()
        result = None
        try:
            result = await _call(
                bench,
                session_id,
                role_ctx.bot,
                [
                    {"role": "system", "content": system},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                ],
                operation=operation,
                json_mode=True,
                track_discussion_usage=False,
                timeout=timeout,
                checkpoint=False,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - classified failure, not a format retry
            duration_ms = int((time.monotonic() - started) * 1000)
            category = getattr(exc, "category", None) or type(exc).__name__
            add_diagnostic(
                validation_result="transport_error",
                error_type=str(category),
                duration_ms=duration_ms,
                model=str(getattr(role_ctx.bot, "model", "") or ""),
                usage_known=False,
                feedback_sent=sent_feedback,
                message=_safe_diagnostic_text(str(exc), limit=300),
            )
            return {
                "status": "failed",
                "stage": stage_code,
                "output": None,
                "errors": [f"{STAGE_LABELS.get(stage_code, stage_code)}调用失败（{category}）"],
                "failed_reason": str(category),
                "attempts": attempts,
                "retries": retries,
                "format_retries": format_failures,
                "validation_retries": validation_failures,
                "duration_ms": duration_ms,
                "calls": calls,
                "usage": _sum_usage(calls),
                "usage_known": all(item.get("usage_known", True) for item in calls),
                "diagnostics": diagnostics,
                "repeat_detected": repeated_any,
            }
        usage = {
            "tokens_in": int(getattr(result, "tokens_in", 0) or 0),
            "tokens_out": int(getattr(result, "tokens_out", 0) or 0),
            "usage_known": bool(getattr(result, "usage_known", True)),
            "duration_ms": int((time.monotonic() - call_started) * 1000),
            "model": str(getattr(result, "model", "") or role_ctx.bot.model),
            "finish_reason": str(getattr(result, "finish_reason", "") or ""),
        }
        calls.append(usage)
        finish_reason = usage["finish_reason"]
        if finish_reason == "length":
            format_failures += 1
            issue = {
                "stage": stage_code,
                "error_type": "truncated",
                "field_path": "",
                "message": "模型输出达到长度上限被截断",
                "instruction": "缩小单批/精简描述，保留全部必填字段与验收；无法容纳时返回 blocked 说明交付边界。",
            }
            repeated, repeat_count, _ = count_fingerprint([issue])
            repeated_any = repeated_any or repeated
            add_diagnostic(
                validation_result="length_truncated",
                error_type="truncated",
                issues=[issue],
                repeated=repeated,
                repeat_count=repeat_count,
                duration_ms=usage["duration_ms"],
                tokens_in=usage["tokens_in"],
                tokens_out=usage["tokens_out"],
                finish_reason=finish_reason,
                model=usage["model"],
                usage_known=usage["usage_known"],
                feedback_sent=sent_feedback,
            )
            if format_failures > format_retries:
                return _stage_failure(
                    stage_code,
                    ["模型输出达到长度上限被截断，计划不完整；未通过"],
                    "truncated",
                    attempts,
                    retries,
                    format_failures,
                    validation_failures,
                    started,
                    calls,
                    diagnostics=diagnostics,
                    repeat_detected=repeated_any,
                )
            feedback = [
                "上一次输出达到模型长度上限被截断，JSON 不完整，不是格式问题。"
                "不能截断后声称完整：请缩小单批/精简描述并保留全部必填字段和所有验收检查；"
                "若单批无法容纳，请指出可分割的交付边界和未覆盖项，返回 status=blocked 及 blockers。"
                "已有编号和已正确内容尽量保留。"
            ]
            previous_output = None
            continue
        parsed, parse_error = _parse_json_result(result)
        if parsed is None:
            format_failures += 1
            issue = {
                "stage": stage_code,
                "error_type": "invalid_json",
                "field_path": "",
                "message": parse_error,
                "instruction": "只输出单个符合 schema 的 JSON 对象，不要代码围栏、注释或解释。",
            }
            repeated, repeat_count, _ = count_fingerprint([issue])
            repeated_any = repeated_any or repeated
            add_diagnostic(
                validation_result="invalid_structure",
                error_type="invalid_json",
                issues=[issue],
                repeated=repeated,
                repeat_count=repeat_count,
                duration_ms=usage["duration_ms"],
                tokens_in=usage["tokens_in"],
                tokens_out=usage["tokens_out"],
                finish_reason=finish_reason,
                model=usage["model"],
                usage_known=usage["usage_known"],
                feedback_sent=sent_feedback,
            )
            if format_failures > format_retries:
                return _stage_failure(
                    stage_code,
                    [f"模型输出不是合法 JSON 对象: {parse_error}"],
                    "invalid_structure",
                    attempts,
                    retries,
                    format_failures,
                    validation_failures,
                    started,
                    calls,
                    diagnostics=diagnostics,
                    repeat_detected=repeated_any,
                )
            feedback = [f"输出不符合格式：{parse_error}。只输出单个符合 schema 的 JSON 对象，不要代码围栏或解释。"]
            raw_text = getattr(result, "text", "") or ""
            previous_output = _safe_previous_output(raw_text) if raw_text else None
            continue
        try:
            output = schema_cls.model_validate(parsed)
        except ValidationError as exc:
            format_failures += 1
            errors = _model_error_text(exc, root=stage_code)
            issues = _schema_validation_issues(exc, schema=schema, stage_code=stage_code)
            repeated, repeat_count, _ = count_fingerprint(issues)
            repeated_any = repeated_any or repeated
            error_types = list(dict.fromkeys(str(item.get("error_type") or "") for item in issues))
            error_type = error_types[0] if len(error_types) == 1 else "multiple_schema_errors"
            add_diagnostic(
                validation_result="invalid_structure",
                error_type=error_type,
                issues=issues,
                repeated=repeated,
                repeat_count=repeat_count,
                duration_ms=usage["duration_ms"],
                tokens_in=usage["tokens_in"],
                tokens_out=usage["tokens_out"],
                finish_reason=finish_reason,
                model=usage["model"],
                usage_known=usage["usage_known"],
                feedback_sent=sent_feedback,
            )
            if format_failures > format_retries:
                return _stage_failure(
                    stage_code,
                    ["模型输出未通过严格结构校验: " + "；".join(errors[:5])],
                    "invalid_structure",
                    attempts,
                    retries,
                    format_failures,
                    validation_failures,
                    started,
                    calls,
                    diagnostics=diagnostics,
                    repeat_detected=repeated_any,
                )
            repeated_note = _repeat_feedback(last_issues, issues)
            feedback = _limit_feedback(
                [
                    f"上一次输出不符合严格 schema（阶段 {stage_code}），请逐条修正以下字段错误后重新输出完整 JSON：",
                    *([repeated_note] if repeated_note else []),
                    *_schema_feedback_items(stage_code, issues),
                ]
            )
            last_issues = issues
            previous_output = _safe_previous_output(parsed)
            continue
        last_output = output
        validation_errors = validate(output)
        if not validation_errors:
            # Blocked outputs may keep partial valid data and stop downstream;
            # they still pass the stage validator (which only requires concrete
            # blockers) and never trigger future-stage work.
            blocked_output = getattr(output, "status", None) == "blocked"
            add_diagnostic(
                validation_result="blocked" if blocked_output else "passed",
                duration_ms=usage["duration_ms"],
                tokens_in=usage["tokens_in"],
                tokens_out=usage["tokens_out"],
                finish_reason=finish_reason,
                model=usage["model"],
                usage_known=usage["usage_known"],
                feedback_sent=sent_feedback,
            )
            last_errors = []
            last_issues = []
            break
        validation_failures += 1
        issues = _business_issue_rows(stage_code, validation_errors)
        repeated, repeat_count, _ = count_fingerprint(issues)
        repeated_any = repeated_any or repeated
        add_diagnostic(
            validation_result="validation_failed",
            error_type="business_validation",
            issues=issues,
            repeated=repeated,
            repeat_count=repeat_count,
            duration_ms=usage["duration_ms"],
            tokens_in=usage["tokens_in"],
            tokens_out=usage["tokens_out"],
            finish_reason=finish_reason,
            model=usage["model"],
            usage_known=usage["usage_known"],
            feedback_sent=sent_feedback,
        )
        last_errors = validation_errors
        if validation_failures > validation_retries:
            return _stage_failure(
                stage_code,
                ["模型输出未通过程序校验: " + "；".join(validation_errors[:6])],
                "validation_failed",
                attempts,
                retries,
                format_failures,
                validation_failures,
                started,
                calls,
                output=output,
                diagnostics=diagnostics,
                repeat_detected=repeated_any,
            )
        repeated_note = _repeat_feedback(last_issues, issues)
        feedback = _limit_feedback(
            [
                "上一次输出未通过程序校验，请基于 previous_output 做最小修改并逐条修正以下问题：只改动问题涉及的字段，"
                "未在问题列表中提到的已正确字段必须原样保留（例如 depends_on_packages 必须保持 []，"
                "不得在重试时重新引入已修正的问题）；保留已正确编号和内容，不能删除需求、伪造引用或降低标准：",
                *([repeated_note] if repeated_note else []),
                *validation_errors,
            ]
        )
        last_issues = issues
        previous_output = _safe_previous_output(output.model_dump())
    output = last_output
    assert output is not None
    duration_ms = int((time.monotonic() - started) * 1000)
    return {
        "status": "blocked" if getattr(output, "status", None) == "blocked" else "completed",
        "stage": stage_code,
        "output": output.model_dump(),
        "errors": list(last_errors),
        "failed_reason": "",
        "attempts": attempts,
        "retries": retries,
        "format_retries": format_failures,
        "validation_retries": validation_failures,
        "duration_ms": duration_ms,
        "calls": calls,
        "usage": _sum_usage(calls),
        "usage_known": all(item.get("usage_known", True) for item in calls),
        "diagnostics": diagnostics,
        "repeat_detected": repeated_any,
    }


def _sum_usage(calls: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "tokens_in": sum(int(item.get("tokens_in") or 0) for item in calls),
        "tokens_out": sum(int(item.get("tokens_out") or 0) for item in calls),
        "calls": len(calls),
        "usage_known": all(bool(item.get("usage_known", True)) for item in calls),
        "duration_ms": sum(int(item.get("duration_ms") or 0) for item in calls),
    }


def _stage_failure(
    stage_code: str,
    errors: list[str],
    reason: str,
    attempts: int,
    retries: int,
    format_failures: int,
    validation_failures: int,
    started: float,
    calls: list[dict[str, Any]],
    *,
    output: BaseModel | None = None,
    diagnostics: list[dict[str, Any]] | None = None,
    repeat_detected: bool = False,
) -> dict[str, Any]:
    return {
        "status": "failed",
        "stage": stage_code,
        "output": output.model_dump() if output is not None else None,
        "errors": errors,
        "failed_reason": reason,
        "attempts": attempts,
        "retries": retries,
        "format_retries": format_failures,
        "validation_retries": validation_failures,
        "duration_ms": int((time.monotonic() - started) * 1000),
        "calls": calls,
        "usage": _sum_usage(calls),
        "usage_known": all(item.get("usage_known", True) for item in calls),
        "diagnostics": list(diagnostics or []),
        "repeat_detected": repeat_detected,
    }


# ---------------------------------------------------------------------------
# Material builders


def _command_context() -> dict[str, Any]:
    from app.tools.sandbox import command_executable

    profile = load_profile()
    return {
        "available_host_commands": [
            name
            for name in ("node", "npm", "npx", "grep", "test", "python", "pytest")
            if command_executable(name)
        ],
        "allowed_command_prefixes": list(profile.get("whitelist_prefixes") or []),
        "forbidden_command_prefixes": list(profile.get("forbidden_prefixes") or []),
        "shell_metacharacters": [";", "&", "|", "`", "$", "<", ">"],
    }


def _extra_sources(record: Any) -> set[str]:
    scope = adopted_scope(record)
    return {item.item_id for item in scope.items} if scope is not None else set()


def _spec_design_material(spec: SpecDoc, design: DesignDoc, record: Any) -> dict[str, Any]:
    package = getattr(record, "decision_package", None)
    material: dict[str, Any] = {
        "approved_specification": str(getattr(package, "body_md", "") or ""),
        "approved_version": _approved_version(record, spec),
        "spec": spec.model_dump(),
        "design": design.model_dump(),
    }
    scope = adopted_scope(record)
    if scope is not None:
        material["approved_scope"] = scope_prompt_payload(record)
        material["approved_scope_version"] = scope.version
    return material


def _stage_digest(stage_code: str, manifest_digest: str, material: dict[str, Any]) -> str:
    payload = {
        "stage": stage_code,
        "manifest_digest": manifest_digest,
        **{key: value for key, value in material.items() if key not in {"schema", "validation_feedback"}},
        "feedback": material.get("validation_feedback") or [],
    }
    return hash_artifact(payload)


def _review_material(
    *,
    stage_code: str,
    plan_version: int,
    spec: SpecDoc,
    design: DesignDoc,
    record: Any,
    acceptance_index: list[dict[str, Any]],
    packages_output: PackagesOutput,
    graph: TaskGraph,
    meta: dict[str, Any],
    strategy_output: StrategyOutput,
    understanding_output: UnderstandingOutput,
    program_validation: dict[str, Any],
    repository_evidence: dict[str, Any],
    command_context: dict[str, Any],
) -> dict[str, Any]:
    material = {
        **_spec_design_material(spec, design, record),
        "plan_version": plan_version,
        "acceptance_index": acceptance_index,
        "work_packages": [item.model_dump() for item in packages_output.work_packages],
        "assignments": [item.model_dump() for item in packages_output.assignments],
        "task_graph": graph.model_dump(),
        "handoffs": copy.deepcopy(meta.get("handoffs") or []),
        "cross_package_dependencies": copy.deepcopy(meta.get("cross_package_dependencies") or []),
        "local_to_global": copy.deepcopy(meta.get("local_to_global") or {}),
        "program_validation": program_validation,
        "understanding": understanding_output.model_dump() if hasattr(understanding_output, "model_dump") else understanding_output,
        "strategy": strategy_output.model_dump() if hasattr(strategy_output, "model_dump") else strategy_output,
        "repository_evidence": repository_evidence,
    }
    if stage_code == "07":
        material["execution_constraints"] = command_context
    return material


def _looks_test_like_path(path: str) -> bool:
    value = str(path or "").strip().replace("\\", "/").lower()
    if not value or "/" not in value and "." not in value:
        return False
    parts = [part for part in value.split("/") if part]
    name = parts[-1] if parts else value
    if any(part in {"test", "tests", "__tests__", "spec", "specs"} for part in parts[:-1]):
        return True
    return bool(
        name.startswith("test_")
        or name.endswith("_test.py")
        or ".test." in name
        or ".spec." in name
        or name.endswith(".test.js")
        or name.endswith(".test.ts")
    )


def _cross_package_handoff_contracts(
    packages_output: PackagesOutput,
    strategy_output: StrategyOutput,
) -> list[dict[str, Any]]:
    module_packages: dict[str, list[str]] = {}
    assignments = {str(item.package_code or ""): item for item in packages_output.assignments}
    test_only_packages: set[str] = set()
    for package in packages_output.work_packages:
        code = str(package.code or "")
        module_packages.setdefault(str(package.module or ""), []).append(code)
        assignment = assignments.get(code)
        owned = [
            str(path)
            for path in (assignment.write_ownership if assignment else [])
            if str(path or "").strip()
        ]
        if owned and all(_looks_test_like_path(path) for path in owned):
            test_only_packages.add(code)
    rows: list[dict[str, Any]] = []
    for contract in strategy_output.contracts:
        module_codes = module_packages.get(str(contract.provider_module or ""), [])
        implementation_codes = [code for code in module_codes if code not in test_only_packages]
        provider_packages = implementation_codes or module_codes
        consumer_packages: list[str] = []
        for module in contract.consumer_modules:
            for code in module_packages.get(str(module or ""), []):
                if code not in consumer_packages and code not in provider_packages:
                    consumer_packages.append(code)
        if not provider_packages or not consumer_packages:
            continue
        rows.append(
            {
                "artifact": str(contract.interface_code or ""),
                "provider_packages": provider_packages,
                "consumer_packages": consumer_packages,
                "module_packages": module_codes,
                "provider_module": contract.provider_module,
                "consumer_modules": list(contract.consumer_modules),
                "integration_evidence": contract.integration_evidence,
            }
        )
    return rows


def _repair_material(
    *,
    plan_version: int,
    spec: SpecDoc,
    design: DesignDoc,
    record: Any,
    acceptance_index: list[dict[str, Any]],
    understanding_output: Any,
    strategy_output: Any,
    packages_output: Any,
    graph: Any,
    meta: dict[str, Any],
    program_validation: dict[str, Any],
    reviews: dict[str, Any],
    allowed_scope: dict[str, Any],
) -> dict[str, Any]:
    return {
        **_spec_design_material(spec, design, record),
        "plan_version": plan_version,
        "base_version": plan_version,
        "acceptance_index": acceptance_index,
        "prior_analysis": {
            "understanding": _dump(understanding_output),
            "strategy": _dump(strategy_output),
            "packages": _dump(packages_output),
        },
        "plan": graph.model_dump() if graph is not None else {},
        "handoffs": copy.deepcopy(meta.get("handoffs") or []),
        "cross_package_dependencies": copy.deepcopy(meta.get("cross_package_dependencies") or []),
        "program_validation": {
            **(program_validation or {}),
            "findings": _program_findings((program_validation or {}).get("errors") or []),
        },
        "product_review": _dump((reviews.get("product") or {}).get("output")),
        "technical_review": _dump((reviews.get("technical") or {}).get("output")),
        "review_opinions": _all_review_finding_ids(
            reviews, (program_validation or {}).get("errors") or []
        ),
        "allowed_modification_scope": allowed_scope,
    }


def _dump(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump()
    return copy.deepcopy(value)


# ---------------------------------------------------------------------------
# Diff


def _diff_versions(previous: dict[str, Any], current: dict[str, Any], repair_output: dict[str, Any]) -> dict[str, Any]:
    prev_tasks = {
        str(task.get("code")): task
        for task in ((previous.get("task_graph") or {}).get("tasks") or [])
    }
    cur_tasks = {
        str(task.get("code")): task
        for task in ((current.get("task_graph") or {}).get("tasks") or [])
    }
    changed = []
    for code in sorted(set(prev_tasks) & set(cur_tasks)):
        before, after = prev_tasks[code], cur_tasks[code]
        if before == after:
            continue
        fields = sorted(
            key
            for key in set(before) | set(after)
            if before.get(key) != after.get(key)
        )
        changed.append({"task_code": code, "fields": fields, "before": before, "after": after})
    return {
        "from_version": int(previous.get("plan_version") or 0),
        "to_version": int(current.get("plan_version") or 0),
        "restart_stage": repair_output.get("restart_stage") or "",
        "changes": copy.deepcopy(repair_output.get("changes") or []),
        "resolutions": copy.deepcopy(repair_output.get("resolutions") or []),
        "rechecks": copy.deepcopy(repair_output.get("rechecks") or []),
        "added_tasks": sorted(set(cur_tasks) - set(prev_tasks)),
        "removed_tasks": sorted(set(prev_tasks) - set(cur_tasks)),
        "modified_tasks": changed,
        "added_packages": sorted(
            {str(item.get("code")) for item in (current.get("work_packages") or [])}
            - {str(item.get("code")) for item in (previous.get("work_packages") or [])}
        ),
        "removed_packages": sorted(
            {str(item.get("code")) for item in (previous.get("work_packages") or [])}
            - {str(item.get("code")) for item in (current.get("work_packages") or [])}
        ),
    }


# ---------------------------------------------------------------------------
# Concurrency helper


@dataclass
class ConcurrentOutcome:
    results: dict[str, Any]
    cancelled: list[str]
    error: Exception | None = None
    failure: Any | None = None


async def _run_concurrent(
    coroutines: dict[str, Any],
    *,
    concurrency: int,
    is_blocked: Callable[[Any], bool],
) -> ConcurrentOutcome:
    if not coroutines:
        return ConcurrentOutcome({}, [])
    semaphore = asyncio.Semaphore(max(1, int(concurrency or 1)))
    results: dict[str, Any] = {}
    cancelled: list[str] = []
    failure: Any | None = None
    error: Exception | None = None
    tasks: dict[asyncio.Task[Any], str] = {}

    async def run_one(key: str, coro: Any) -> Any:
        async with semaphore:
            return await coro

    for key, coro in coroutines.items():
        tasks[asyncio.create_task(run_one(key, coro))] = key
    pending = set(tasks)
    try:
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            stop_after = False
            for task in done:
                key = tasks[task]
                try:
                    value = task.result()
                except asyncio.CancelledError:
                    cancelled.append(key)
                    continue
                except Exception as exc:  # noqa: BLE001
                    error = error or exc
                    failure = failure or key
                    stop_after = True
                    continue
                results[key] = value
                if is_blocked(value):
                    failure = failure or key
                    stop_after = True
            if stop_after and pending:
                cancelled.extend(tasks[item] for item in pending)
                for item in pending:
                    item.cancel()
                pending = set()
    finally:
        for task in list(pending):
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    return ConcurrentOutcome(results=results, cancelled=cancelled, error=error, failure=failure)


# ---------------------------------------------------------------------------
# Pipeline orchestration


def _artifact_path_like(value: str) -> bool:
    return "/" in str(value) or bool(re.search(r"\.[A-Za-z0-9]{1,8}$", str(value)))


def _current_version_state(state: dict[str, Any]) -> dict[str, Any]:
    key = str(int(state.get("current_plan_version") or 1))
    versions = state.setdefault("versions", {})
    if key not in versions:
        versions[key] = {
            "plan_version": int(key),
            "created_at": _now_iso(),
            "acceptance_index": copy.deepcopy(state.get("acceptance_index") or []),
            "stages": {},
            "work_packages": [],
            "assignments": [],
            "handoffs": [],
            "task_mapping": {},
            "cross_package_dependencies": [],
            "program_validation": {"ok": False, "errors": [], "warnings": []},
            "reviews": {},
            "repair_diff": {},
        }
    return versions[key]


def _sync_stage_state(state: dict[str, Any]) -> None:
    version_state = _current_version_state(state)
    version_state["stages"] = copy.deepcopy(state.get("stages") or {})
    version_state["acceptance_index"] = copy.deepcopy(state.get("acceptance_index") or [])
    version_state["packages"] = copy.deepcopy(state.get("packages") or {})
    version_state["program_validation"] = copy.deepcopy(state.get("program_validation") or {})
    version_state["reviews"] = copy.deepcopy(state.get("reviews") or {})
    version_state["repair"] = copy.deepcopy(state.get("repair") or {})
    version_state["blockers"] = copy.deepcopy(state.get("blockers") or [])


async def _run_analysis_stage(
    *,
    bench: Any,
    run: Any,
    record: Any,
    state: dict[str, Any],
    stage_code: str,
    prompts: PromptBundle,
    leader: RoleContext,
    material: dict[str, Any],
    validate: Callable[[Any], list[str]],
    limits: dict[str, Any],
    feedback: list[str] | None = None,
    reuse: bool = True,
) -> dict[str, Any]:
    stages = state.setdefault("stages", {})
    input_version = int(state.get("current_plan_version") or 1)
    digest = _stage_digest(stage_code, state["manifest_digest"], material | {"validation_feedback": list(feedback or [])})
    cached = stages.get(stage_code)
    if (
        reuse
        and isinstance(cached, dict)
        and cached.get("status") in {"completed", "blocked"}
        and cached.get("input_digest") == digest
        and int(cached.get("input_version") or input_version) == input_version
        and not feedback
    ):
        return cached
    stages[stage_code] = {
        "status": "running",
        "stage": stage_code,
        "input_version": input_version,
        "input_digest": digest,
        "started_at": _now_iso(),
    }
    _emit(bench, run, "planning.stage_started", stage_code, {"stage": stage_code, "plan_version": input_version})
    _sync_stage_state(state)
    _save_progress(bench, run, state)
    result = await _call_stage(
        bench=bench,
        session_id=record.session_id,
        role_ctx=leader,
        stage_code=stage_code,
        prompts=prompts,
        material={**material, "plan_version": input_version},
        schema_cls=STAGE_MODELS[stage_code],
        validate=validate,
        format_retries=int(limits.get("format_retries") or 2),
        validation_retries=int(limits.get("validation_retries") or 2),
        timeout=float(limits.get("planning_stage_timeout_s") or DEFAULT_TIMEOUT_SECONDS),
        operation=f"planning_v2_{STAGE_OPERATIONS.get(stage_code, stage_code)}",
        initial_feedback=feedback,
    )
    result["input_version"] = input_version
    result["input_digest"] = digest
    result["finished_at"] = _now_iso()
    # A stale/old attempt cannot overwrite a newer plan version.
    if int(state.get("current_plan_version") or 1) != input_version:
        result["stale"] = True
        return result
    stages[stage_code] = result
    _sync_stage_state(state)
    _save_progress(bench, run, state)
    _emit(
        bench,
        run,
        "planning.stage_finished",
        stage_code,
        {
            "stage": stage_code,
            "status": result.get("status"),
            "plan_version": state["current_plan_version"],
            "duration_ms": result.get("duration_ms", 0),
            "retries": result.get("retries", 0),
        },
    )
    return result


def _stale_stage_result(state: dict[str, Any], stage: str) -> dict[str, Any]:
    """Stop an old run when its input version changes mid-stage without touching new state."""
    message = f"规划版本在阶段 {stage} 执行期间发生变化，已丢弃旧版本结果，请基于当前版本重新规划"
    return {
        "status": "interrupted",
        "stage": stage,
        "errors": [message],
        "blockers": [],
        "summary": _summary(state),
        "plan_version": int(state.get("current_plan_version") or 1),
        "manifest_digest": state.get("manifest_digest") or "",
        "stale": True,
    }


def _block_result(
    *,
    state: dict[str, Any],
    bench: Any,
    run: Any,
    status: str,
    stage: str,
    blockers: list[dict[str, Any]],
    errors: list[str],
    message: str,
    user_decisions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    state["status"] = status
    state["blocked_stage"] = stage
    state["blockers"] = copy.deepcopy(blockers)
    state["user_decisions"] = copy.deepcopy(user_decisions or state.get("user_decisions") or [])
    state["message"] = message
    state.setdefault("errors", [])
    state["errors"] = list(dict.fromkeys([*(state.get("errors") or []), *errors]))
    final_version = _current_version_state(state)
    final_version["blockers"] = copy.deepcopy(blockers)
    final_version["status"] = status
    final_version["message"] = message
    final_version["storage_path"] = _persist_version_file(bench, run, state, int(state["current_plan_version"]))
    _sync_stage_state(state)
    _save_progress(bench, run, state)
    _emit(bench, run, "planning.blocked", stage, {"status": status, "errors": errors[:8], "plan_version": state["current_plan_version"]})
    return {
        "status": status,
        "stage": stage,
        "errors": errors,
        "blockers": blockers,
        "summary": _summary(state),
        "plan_version": int(state["current_plan_version"]),
        "manifest_digest": state["manifest_digest"],
    }


def _blocked_from_stage(stage: str, result: dict[str, Any]) -> list[dict[str, Any]]:
    output = result.get("output") or {}
    blockers = list(output.get("blockers") or []) if isinstance(output, dict) else []
    if blockers:
        for item in blockers:
            item.setdefault("stage", stage)
            item.setdefault("resolution", "请补充所需资料/决定后在对应阶段重试；不会静默降级为旧版规划")
        return blockers
    return blockers_from_errors(stage, result.get("errors") or ["阶段未完成"])


async def run_planning_v2(
    bench: Any,
    run: Any,
    record: Any,
    *,
    spec: SpecDoc,
    design: DesignDoc,
    rewrite: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute (or resume) the v2 discussion planning pipeline for ``run``."""
    if effective_planning_protocol(record, run) == "2.1":
        from app.discussion.planning_v2_1 import run_planning_v2_1

        return await run_planning_v2_1(bench, run, record, spec=spec, design=design, rewrite=rewrite)
    snapshot = await _build_planning_manifest_snapshot(
        bench, run, record, spec=spec, design=design
    )
    limits = snapshot["limits"]
    prompts = snapshot["prompts"]
    leader = snapshot["leader"]
    reviewers = snapshot["reviewers"]
    repository_evidence = snapshot["repository_evidence"]
    acceptance_index = build_acceptance_index(spec, record)
    manifest = snapshot["manifest"]
    manifest_digest = snapshot["manifest_digest"]
    existing = run.artifacts.get("planning_v2") if isinstance(run.artifacts.get("planning_v2"), dict) else None
    replan_requested = bool((rewrite or {}).get("replan_current_config"))
    if existing and existing.get("planning_version") == 2:
        stored_digest = existing.get("manifest_digest") or _manifest_digest(existing.get("manifest") or {})
        if stored_digest != manifest_digest:
            # Never silently reuse/downgrade when frozen inputs changed.
            state = existing
            conflict = _freeze_conflict_payload(
                state.get("manifest") or {},
                manifest,
                manifest_digest,
                stored_digest=stored_digest,
                previous_status=str(state.get("status") or ""),
            )
            if replan_requested:
                old_version = int(state.get("current_plan_version") or 1)
                old_round = int(state.get("planning_round") or 1)
                _sync_stage_state(state)
                old_version_state = _current_version_state(state)
                old_version_state["reviews"] = copy.deepcopy(state.get("reviews") or {})
                old_version_state["invalidated_reviews"] = True
                old_version_state["storage_path"] = _persist_version_file(bench, run, state, old_version)
                new_version = old_version + 1
                new_round = old_round + 1
                state.setdefault("history", []).append({
                    "event": "replan_current_config",
                    "from_version": old_version,
                    "to_version": new_version,
                    "from_round": old_round,
                    "to_round": new_round,
                    "old_manifest_digest": stored_digest,
                    "new_manifest_digest": manifest_digest,
                    "invalidated_reviews": True,
                    "changed_fields": list(conflict.get("changed_fields") or []),
                    "changed_sections": list(conflict.get("changed_sections") or []),
                    "at": _now_iso(),
                })
                state["planning_round"] = new_round
                state["current_plan_version"] = new_version
                state["final_plan_version"] = None
                state["repair_round"] = 0
                state["manifest"] = manifest
                state["manifest_digest"] = manifest_digest
                state["acceptance_index"] = acceptance_index
                state["stages"] = {}
                state["packages"] = {}
                state["program_validation"] = {"ok": False, "errors": [], "warnings": []}
                state["reviews"] = {}
                state["repair"] = {}
                state["blockers"] = []
                state["user_decisions"] = []
                state["errors"] = []
                state["blocked_stage"] = ""
                state["status"] = "running"
                state["message"] = "已按当前配置重新冻结并开始新一轮规划"
                for key in ("freeze_conflict", "resume_conflict", "active_repair"):
                    state.pop(key, None)
                _current_version_state(state)
                rewrite = None
            else:
                errors = [_freeze_conflict_message(conflict)]
                state["status"] = "blocked"
                state["blocked_stage"] = str(state.get("blocked_stage") or "02")
                state["errors"] = errors
                state["blockers"] = blockers_from_errors("02", errors)
                state["message"] = errors[0]
                state["freeze_conflict"] = conflict
                state["resume_conflict"] = {
                    "stored_manifest_digest": stored_digest,
                    "current_manifest_digest": manifest_digest,
                }
                _save_progress(bench, run, state)
                return {
                    "status": "blocked",
                    "stage": state["blocked_stage"],
                    "errors": errors,
                    "blockers": state["blockers"],
                    "summary": _summary(state),
                    "plan_version": int(state.get("current_plan_version") or 1),
                    "manifest_digest": stored_digest,
                }
        state = existing
    else:
        state = _empty_state(manifest, acceptance_index, limits)
        state.setdefault("versions", {})[str(state["current_plan_version"])] = {
            "plan_version": 1,
            "created_at": _now_iso(),
            "acceptance_index": copy.deepcopy(acceptance_index),
            "stages": {},
            "program_validation": {"ok": False, "errors": [], "warnings": []},
            "reviews": {},
            "repair_diff": {},
        }
    # Make sure normalised limits match the frozen manifest snapshot.
    effective_limits = state.get("manifest", {}).get("policy_limits") or limits
    extra_sources = _extra_sources(record)
    command_context = _command_context()
    human_feedback: list[str] = []
    retry_feedback: dict[str, list[str]] = {}
    manual_restart_stage = ""
    if rewrite:
        reason = str(rewrite.get("reason") or "").strip()
        rewrite_errors = [str(item) for item in (rewrite.get("errors") or []) if str(item).strip()]
        retry_after_failure = bool(rewrite.get("retry_after_failure")) and state.get(
            "status"
        ) in {"blocked", "needs_human", "failed", "interrupted"}
        if retry_after_failure:
            # A retry from a blocked/failed gate resumes the same plan version:
            # completed results with unchanged inputs are reused, while the
            # failed stage/review is cleared and rerun with the gate's feedback.
            blocked_stage = str(state.get("blocked_stage") or "")
            if blocked_stage in {"02", "03", "04"}:
                stages = state.setdefault("stages", {})
                current = stages.get(blocked_stage) or {}
                if current.get("status") != "completed":
                    stages.pop(blocked_stage, None)
                retry_feedback[blocked_stage] = rewrite_errors or ([reason] if reason else [])
                manual_restart_stage = blocked_stage
            elif blocked_stage == "05":
                packages = state.get("packages") or {}
                all_completed = packages and all(
                    item.get("status") == "completed" for item in packages.values()
                )
                if all_completed:
                    state["packages"] = {}
                else:
                    state["packages"] = {
                        code: item for code, item in packages.items() if item.get("status") == "completed"
                    }
                state["program_validation"] = {"ok": False, "errors": [], "warnings": []}
                retry_feedback["05"] = rewrite_errors or ([reason] if reason else [])
                manual_restart_stage = "05"
            else:
                reviews = state.get("reviews") or {}
                for role in ("product", "technical"):
                    if (reviews.get(role) or {}).get("status") != "completed":
                        reviews.pop(role, None)
                reviews.pop("combined", None)
                state["reviews"] = reviews
                state["repair"] = {}
                # If no plan version was ever assembled, start from the first
                # missing/incomplete stage; otherwise only missing reviews run.
                if not state.get("task_graph"):
                    manual_restart_stage = "02"
            state["status"] = "running"
            state["errors"] = []
            state["blockers"] = []
            state["user_decisions"] = []
            state["message"] = "根据失败反馈重试规划，已完成且输入一致的结果已保留"
        else:
            human_feedback = ([reason] if reason else []) + rewrite_errors
            manual_restart_stage = "02"
            if state.get("status") in {"passed", "blocked", "needs_human", "failed", "interrupted"}:
                # Human rejection/regenerate creates a new plan version so old
                # reviews can never be counted for the regenerated plan.
                previous_version = int(state.get("current_plan_version") or 1)
                new_version = previous_version + 1
                state["current_plan_version"] = new_version
                state["repair_round"] = 0
                state["final_plan_version"] = None
                state["blockers"] = []
                state["user_decisions"] = []
                state["errors"] = []
                state["blocked_stage"] = ""
                state["stages"] = {}
                state["packages"] = {}
                state["reviews"] = {}
                state["program_validation"] = {"ok": False, "errors": [], "warnings": []}
                state["repair"] = {}
                state.pop("active_repair", None)
                _current_version_state(state)
                state["history"].append(
                    {
                        "event": "manual_regenerate",
                        "from_version": previous_version,
                        "to_version": new_version,
                        "feedback": human_feedback,
                        "at": _now_iso(),
                    }
                )
                manual_restart_stage = str(rewrite.get("restart_stage") or "02")
    # Resume logic: only reuse completed results with matching input digests.
    state["status"] = "running"
    state["message"] = "Leader 正在按 v2 流程生成任务计划"
    state["planning_version"] = 2
    state["manifest"] = manifest if state.get("manifest") is None else state.get("manifest")
    state["acceptance_index"] = acceptance_index
    _emit(bench, run, "planning.started", run.id, {"plan_version": state["current_plan_version"], "planning_version": 2})
    _save_progress(bench, run, state)

    try:
        # Preflight design coverage: missing design capability blocks before
        # downstream model calls and never invents a provider.
        gaps = design_gap_errors(spec, design)
        if gaps:
            return _block_result(
                state=state,
                bench=bench,
                run=run,
                status="blocked",
                stage="02",
                blockers=gaps,
                errors=[f"设计缺少需求承接: {gap['requirement_code']}" for gap in gaps],
                message="设计规格缺少对应能力，规划已暂停且未生成可确认计划",
            )
        restart_stage = manual_restart_stage or str(state.get("restart_stage") or "")
        while True:
            plan_version = int(state["current_plan_version"])
            active_repair = state.get("active_repair")
            if not (
                isinstance(active_repair, dict)
                and int(active_repair.get("plan_version") or 0) == plan_version
            ):
                active_repair = None

            def repair_for(stage_code: str) -> dict[str, Any] | None:
                if not active_repair:
                    return None
                try:
                    if int(active_repair.get("restart_stage") or 0) > int(stage_code):
                        return None
                except (TypeError, ValueError):
                    return None
                return copy.deepcopy(active_repair.get("output") or {})

            # ---- 02 understanding ----
            if "02" not in (state.get("stages") or {}) or restart_stage and int(restart_stage) <= 2:
                material_02 = {
                    **_spec_design_material(spec, design, record),
                    "acceptance_index": acceptance_index,
                    "issues": copy.deepcopy((getattr(run, "artifacts", None) or {}).get("issues") or []),
                    "unknowns_note": "未授权仓库时仓库状态未知，不得声称仓库为空或已有实现",
                    "repository_evidence": repository_evidence,
                }
                if human_feedback and int(restart_stage) <= 2:
                    material_02["human_feedback"] = human_feedback
                if repair_for("02"):
                    material_02["repair_instruction"] = repair_for("02")
                result_02 = await _run_analysis_stage(
                    bench=bench,
                    run=run,
                    record=record,
                    state=state,
                    stage_code="02",
                    prompts=prompts,
                    leader=leader,
                    material=material_02,
                    validate=lambda output: validate_understanding(
                        output,
                        acceptance_index=acceptance_index,
                        spec=spec,
                        design=design,
                    ),
                    limits=effective_limits,
                    feedback=(
                        retry_feedback.get("02")
                        or (human_feedback if human_feedback and int(restart_stage) <= 2 else None)
                    ),
                )
                if result_02.get("stale"):
                    return _stale_stage_result(state, "02")
                if result_02.get("status") == "blocked":
                    return _block_result(
                        state=state,
                        bench=bench,
                        run=run,
                        status="blocked",
                        stage="02",
                        blockers=_blocked_from_stage("02", result_02),
                        errors=["项目理解与需求核对返回 blocked"],
                        message="Leader 在项目理解阶段发现阻塞问题，已停止后续规划",
                    )
                if result_02.get("status") != "completed":
                    return _block_result(
                        state=state,
                        bench=bench,
                        run=run,
                        status="failed",
                        stage="02",
                        blockers=blockers_from_errors("02", result_02.get("errors") or ["阶段失败"]),
                        errors=list(result_02.get("errors") or ["阶段失败"]),
                        message="项目理解与需求核对未通过",
                    )
            # ---- 03 strategy ----
            if "03" not in (state.get("stages") or {}) or restart_stage and int(restart_stage) <= 3:
                understanding_output = UnderstandingOutput.model_validate(state["stages"]["02"]["output"])
                material_03 = {
                    **_spec_design_material(spec, design, record),
                    "acceptance_index": acceptance_index,
                    "understanding": understanding_output.model_dump(),
                    "repository_evidence": repository_evidence,
                    "execution_constraints": command_context,
                    "capacity_points": int(effective_limits.get("capacity_points") or 600),
                }
                if human_feedback and int(restart_stage) <= 3:
                    material_03["human_feedback"] = human_feedback
                if repair_for("03"):
                    material_03["repair_instruction"] = repair_for("03")
                result_03 = await _run_analysis_stage(
                    bench=bench,
                    run=run,
                    record=record,
                    state=state,
                    stage_code="03",
                    prompts=prompts,
                    leader=leader,
                    material=material_03,
                    validate=lambda output: validate_strategy(
                        output,
                        acceptance_index=acceptance_index,
                        spec=spec,
                        design=design,
                        repository_evidence=repository_evidence,
                    ),
                    limits=effective_limits,
                    feedback=(
                        retry_feedback.get("03")
                        or (human_feedback if human_feedback and int(restart_stage) <= 3 else None)
                    ),
                )
                if result_03.get("stale"):
                    return _stale_stage_result(state, "03")
                if result_03.get("status") == "blocked":
                    return _block_result(
                        state=state,
                        bench=bench,
                        run=run,
                        status="blocked",
                        stage="03",
                        blockers=_blocked_from_stage("03", result_03),
                        errors=["技术分析与协作策略返回 blocked"],
                        message="Leader 在技术策略阶段发现阻塞问题，已停止后续规划",
                    )
                if result_03.get("status") != "completed":
                    return _block_result(
                        state=state,
                        bench=bench,
                        run=run,
                        status="failed",
                        stage="03",
                        blockers=blockers_from_errors("03", result_03.get("errors") or ["阶段失败"]),
                        errors=list(result_03.get("errors") or ["阶段失败"]),
                        message="技术分析与协作策略未通过",
                    )
            # ---- 04 packages ----
            if "04" not in (state.get("stages") or {}) or restart_stage and int(restart_stage) <= 4:
                strategy_output = StrategyOutput.model_validate(state["stages"]["03"]["output"])
                understanding_output = UnderstandingOutput.model_validate(state["stages"]["02"]["output"])
                material_04 = {
                    **_spec_design_material(spec, design, record),
                    "acceptance_index": acceptance_index,
                    "understanding": understanding_output.model_dump(),
                    "strategy": strategy_output.model_dump(),
                    "repository_evidence": repository_evidence,
                    "package_count_limits": {
                        "min": int(effective_limits.get("min_work_packages") or 3),
                        "max": int(effective_limits.get("max_work_packages") or 10),
                        "note": "遵守本次传入的包数上下限；若无法自然划分，请返回 blocked 说明调整需要，禁止添加空包凑数。",
                    },
                    "capacity_points": int(effective_limits.get("capacity_points") or 600),
                    "acceptance_ownership_rule": (
                        "assignments[].acceptance_indexes 表示该工作包作为最终负责包的验收项：每个 AC 在所有 assignments 中"
                        "只能出现一次；协作包可以 acceptance_indexes=[] 并用 collaborators/dependencies/scope 表达参与，"
                        "禁止为了每个包都列 AC 而重复归属；最终负责包应选择直接交付该验收端到端行为或核心结果的包。"
                    ),
                }
                if human_feedback and int(restart_stage) <= 4:
                    material_04["human_feedback"] = human_feedback
                if repair_for("04"):
                    material_04["repair_instruction"] = repair_for("04")
                result_04 = await _run_analysis_stage(
                    bench=bench,
                    run=run,
                    record=record,
                    state=state,
                    stage_code="04",
                    prompts=prompts,
                    leader=leader,
                    material=material_04,
                    validate=lambda output: validate_packages(
                        output,
                        acceptance_index=acceptance_index,
                        spec=spec,
                        design=design,
                        extra_sources=extra_sources,
                        min_packages=int(effective_limits.get("min_work_packages") or 3),
                        max_packages=int(effective_limits.get("max_work_packages") or 10),
                    ),
                    limits=effective_limits,
                    feedback=(
                        retry_feedback.get("04")
                        or (human_feedback if human_feedback and int(restart_stage) <= 4 else None)
                    ),
                )
                if result_04.get("stale"):
                    return _stale_stage_result(state, "04")
                if result_04.get("status") == "blocked":
                    return _block_result(
                        state=state,
                        bench=bench,
                        run=run,
                        status="blocked",
                        stage="04",
                        blockers=_blocked_from_stage("04", result_04),
                        errors=["划分工作包返回 blocked"],
                        message="Leader 在划分工作包阶段发现阻塞问题，已停止后续规划",
                    )
                if result_04.get("status") != "completed":
                    return _block_result(
                        state=state,
                        bench=bench,
                        run=run,
                        status="failed",
                        stage="04",
                        blockers=blockers_from_errors("04", result_04.get("errors") or ["阶段失败"]),
                        errors=list(result_04.get("errors") or ["阶段失败"]),
                        message="划分工作包未通过",
                    )
            understanding_output = UnderstandingOutput.model_validate(state["stages"]["02"]["output"])
            strategy_output = StrategyOutput.model_validate(state["stages"]["03"]["output"])
            packages_output = PackagesOutput.model_validate(state["stages"]["04"]["output"])
            # ---- 05 tasks per package (parallel, bounded concurrency) ----
            package_codes = [item.code for item in packages_output.work_packages]
            active_targeted = (
                set(active_repair.get("targeted_packages") or []) if isinstance(active_repair, dict) else set()
            )
            package_records: dict[str, Any] = {
                code: record_
                for code, record_ in (state.get("packages") or {}).items()
                if record_.get("plan_version") == plan_version
            }
            handoff_contracts = _cross_package_handoff_contracts(packages_output, strategy_output)
            package_write_ownerships = {
                str(item.package_code or ""): list(item.write_ownership)
                for item in packages_output.assignments
            }
            to_run: dict[str, Any] = {}
            for package in packages_output.work_packages:
                assignment = next(
                    item for item in packages_output.assignments if item.package_code == package.code
                )
                package_index = [row for row in acceptance_index if row["index"] in assignment.acceptance_indexes]
                material_05 = {
                    **_spec_design_material(spec, design, record),
                    "acceptance_index": package_index,
                    "all_acceptance_index": acceptance_index,
                    "understanding": understanding_output.model_dump(),
                    "strategy": strategy_output.model_dump(),
                    "work_packages": [item.model_dump() for item in packages_output.work_packages],
                    "assignment": assignment.model_dump(),
                    "package": package.model_dump(),
                    "cross_package_handoff_contracts": handoff_contracts,
                    "handoff_artifact_rule": (
                        "跨包接口交接的 handoff.artifact 必须逐字使用对应设计接口编号"
                        "（见 cross_package_handoff_contracts 中的 artifact，例如 C1），"
                        "不能改写成描述句、函数名或带括号/冒号的名称；纯文件交接的 artifact "
                        "必须逐字等于生产任务 outputs 中的真实相对文件路径，消费任务 inputs 也使用同一路径。"
                        "只有实际实现并交付该接口/文件的生产任务才声明 provide；同一模块有多个工作包时，"
                        "请按 assignment 分工选择实际生产包，测试包如只验证可仅声明 consume。"
                    ),
                    "package_task_boundary_rule": (
                        f"你当前只为工作包 {package.code} 生成 tasks 和 handoffs：tasks[].code 必须使用本包本地编号（如 L1、L2 或 T1），"
                        f"禁止使用 W1-01 等全局编号，也不要生成其他工作包的任务（例如 W2-02、W3-02）；"
                        f"tasks 只能实现 {package.code} 的 assignment 写集范围，其他工作包通过 handoffs 交接。"
                        "repair_instruction 可能同时列出多个工作包的问题，只处理与本包相关且属于本包写集/任务的修改，不要照抄其他包的编号或任务。"
                    ),
                    **(
                        {
                            "existing_repository_rule": (
                                "repository_evidence.authorized 为 true：files 中列出的文件是已存在的仓库文件，不是新建文件。"
                                "每个既有文件只能由一个工作包的一个任务修改并出现在其 write_set/outputs 中；其他包通过设计接口编号（如 C1）"
                                "或该生产任务的 outputs 相对路径进行 handoff/inputs，禁止多个包/任务都输出同一个既有文件。"
                                "仅读取既有配置文件、既有测试文件、既有函数/常量时请在 description 说明，不要把它们写入 inputs/outputs/write_set，"
                                "也不要作为生产依赖；跨包必须通过 handoff 使用接口编号或精确的生产 outputs 路径。"
                            ),
                        }
                        if (repository_evidence or {}).get("authorized")
                        else {}
                    ),
                    "task_sizing_rule": (
                        "每个任务必须是可独立验收的交付单元，按实际工作自然拆分（没有固定最低任务数，也不要为凑数创建文档/重复任务）。"
                        "不要把同一文件的连续实现按字段、方法或错误分支拆成多个共享写入的任务；若确实分阶段写同一文件必须有 depends_on 顺序。"
                        "实现任务应交付行为并携带任务自身的最小行为测试文件（纳入本任务 write_set/outputs），"
                        "测试任务只测试上游任务已交付的行为或自己产出的测试文件，不能用后续任务才创建的测试文件作为验收。"
                    ),
                    "acceptance_command_rule": {
                        "simple_argv_only": (
                            "acceptance[].cmd 必须是简单 argv 数组，可执行文件与子命令前缀须属于 allowed_command_prefixes；"
                            "任何参数（包括正则、引号内文本、内联脚本）都不得出现 shell 元字符 ; & | ` $ < >。"
                        ),
                        "forbidden_examples": [
                            "node -e '...; ...'",
                            "python -c '...'",
                            "grep -q 'a|b' file",
                        ],
                        "allowed_examples": [
                            ["node", "--check", "src/storage/index.js"],
                            ["node", "--test", "tests/storage.test.js"],
                            ["python", "-m", "pytest", "-q", "tests/test_record.py"],
                        ],
                        "runnable_at_completion": (
                            "验收命令必须在任务完成时即可运行，只能引用本任务 write_set/outputs 的文件或上游任务 outputs 中的既有文件；"
                            "不能引用本包后续测试任务才创建的文件。实现任务需要行为验证时，把最小测试文件纳入本任务自己的 "
                            "write_set/outputs 并用 node --test 或 python -m pytest 运行；不要用 node --check 宣称覆盖业务行为，"
                            "也不要写内联 node -e/python -c 测试。测试任务的验收只运行自己产出的测试文件或其上游已交付文件。"
                        ),
                    },
                    "available_host_commands": command_context["available_host_commands"],
                    "allowed_command_prefixes": command_context["allowed_command_prefixes"],
                    "forbidden_command_prefixes": command_context["forbidden_command_prefixes"],
                    "shell_metacharacters": command_context["shell_metacharacters"],
                    "capacity_points": int(effective_limits.get("capacity_points") or 600),
                    "max_tasks_per_package": int(effective_limits.get("max_tasks_per_package") or 25),
                    "repository_evidence": repository_evidence,
                    "plan_version": plan_version,
                }
                if human_feedback and int(restart_stage) <= 5:
                    material_05["human_feedback"] = human_feedback
                if repair_for("05") and (
                    not isinstance(active_repair, dict) or package.code in active_targeted
                ):
                    material_05["repair_instruction"] = repair_for("05")
                digest = _stage_digest(
                    f"05:{package.code}",
                    state["manifest_digest"],
                    material_05
                    | {"validation_feedback": list(retry_feedback.get("05") or [])},
                )
                cached = package_records.get(package.code)
                if (
                    isinstance(active_repair, dict)
                    and isinstance(cached, dict)
                    and cached.get("reused") is True
                    and package.code not in active_targeted
                ):
                    continue
                if (
                    not human_feedback
                    and not retry_feedback.get("05")
                    and isinstance(cached, dict)
                    and cached.get("status") == "completed"
                    and cached.get("input_digest") == digest
                    and cached.get("plan_version") == plan_version
                ):
                    continue
                # Rebuild closure values correctly inside the loop.
                def make_coro(pkg=package, assign=assignment, mat=dict(material_05), dg=digest):
                    async def run_it() -> dict[str, Any]:
                        package_records[pkg.code] = {
                            "status": "running",
                            "stage": "05",
                            "package": pkg.code,
                            "plan_version": plan_version,
                            "input_version": plan_version,
                            "input_digest": dg,
                            "started_at": _now_iso(),
                        }
                        _emit(bench, run, "planning.package_started", pkg.code, {"package": pkg.code, "plan_version": plan_version})
                        _sync_stage_state(state)
                        _save_progress(bench, run, state)
                        result = await _call_stage(
                            bench=bench,
                            session_id=record.session_id,
                            role_ctx=leader,
                            stage_code="05",
                            prompts=prompts,
                            material={**mat, "plan_version": plan_version},
                            schema_cls=PackageTasksOutput,
                            validate=lambda output: validate_package_tasks(
                                pkg,
                                output,
                                all_packages=packages_output.work_packages,
                                spec=spec,
                                design=design,
                                acceptance_index=acceptance_index,
                                extra_sources=extra_sources,
                                min_tasks=1,
                                max_tasks=int(effective_limits.get("max_tasks_per_package") or 25),
                                max_write_files=int(effective_limits.get("max_write_files") or 8),
                                repository_evidence=repository_evidence,
                                package_write_ownerships=package_write_ownerships,
                                handoff_contracts=handoff_contracts,
                            ),
                            format_retries=int(effective_limits.get("format_retries") or 2),
                            validation_retries=int(effective_limits.get("validation_retries") or 2),
                            timeout=float(effective_limits.get("planning_stage_timeout_s") or DEFAULT_TIMEOUT_SECONDS),
                            operation=f"planning_v2_{STAGE_OPERATIONS['05']}",
                            initial_feedback=retry_feedback.get("05"),
                        )
                        result.update(
                            {
                                "package": pkg.code,
                                "plan_version": plan_version,
                                "input_version": plan_version,
                                "input_digest": dg,
                                "finished_at": _now_iso(),
                            }
                        )
                        if int(state.get("current_plan_version") or 1) != plan_version:
                            return result
                        package_records[pkg.code] = result
                        state["packages"] = package_records
                        _sync_stage_state(state)
                        _save_progress(bench, run, state)
                        _emit(
                            bench,
                            run,
                            "planning.package_finished",
                            pkg.code,
                            {
                                "package": pkg.code,
                                "status": result.get("status"),
                                "plan_version": plan_version,
                                "duration_ms": result.get("duration_ms", 0),
                                "retries": result.get("retries", 0),
                            },
                        )
                        return result
                    return run_it()
                to_run[package.code] = make_coro()
            if to_run:
                outcome = await _run_concurrent(
                    to_run,
                    concurrency=int(effective_limits.get("parallel_packages") or 4),
                    is_blocked=lambda item: item.get("status") != "completed",
                )
                for code in outcome.cancelled:
                    if code not in package_records or package_records[code].get("status") == "running":
                        package_records[code] = {
                            "status": "cancelled",
                            "stage": "05",
                            "package": code,
                            "plan_version": plan_version,
                            "input_version": plan_version,
                            "failed_reason": "已取消（其他工作包失败或被阻塞）",
                            "errors": ["已取消（其他工作包失败或被阻塞）"],
                            "duration_ms": 0,
                            "usage": {},
                            "retries": 0,
                            "attempts": 0,
                        }
                state["packages"] = package_records
                _sync_stage_state(state)
                _save_progress(bench, run, state)
                if outcome.error is not None:
                    return _block_result(
                        state=state,
                        bench=bench,
                        run=run,
                        status="failed",
                        stage="05",
                        blockers=blockers_from_errors("05", [str(outcome.error)]),
                        errors=[f"任务拆解调用失败: {outcome.error}"],
                        message="任务拆解调用失败",
                    )
                if outcome.failure is not None:
                    failed = package_records.get(str(outcome.failure)) or {}
                    stage_errors = list(failed.get("errors") or ["任务拆解未完成"])
                    blockers = _blocked_from_stage("05", failed)
                    return _block_result(
                        state=state,
                        bench=bench,
                        run=run,
                        status="blocked" if failed.get("status") == "blocked" else "failed",
                        stage="05",
                        blockers=blockers,
                        errors=stage_errors,
                        message=f"工作包 {outcome.failure} 任务拆解未通过，已停止并取消其他调用",
                    )
            # Record combined 05 stage metadata.
            packages_result = {
                "status": "completed",
                "stage": "05",
                "input_version": plan_version,
                "plan_version": plan_version,
                "output": {
                    "packages": {
                        code: record_.get("output") for code, record_ in package_records.items()
                    }
                },
                "duration_ms": sum(int(record_.get("duration_ms") or 0) for record_ in package_records.values()),
                "usage": {
                    "tokens_in": sum(int((record_.get("usage") or {}).get("tokens_in") or 0) for record_ in package_records.values()),
                    "tokens_out": sum(int((record_.get("usage") or {}).get("tokens_out") or 0) for record_ in package_records.values()),
                    "calls": sum(int((record_.get("usage") or {}).get("calls") or 0) for record_ in package_records.values()),
                },
                "retries": sum(int(record_.get("retries") or 0) for record_ in package_records.values()),
                "attempts": sum(int(record_.get("attempts") or 0) for record_ in package_records.values()),
                "failed_reason": "",
                "errors": [],
            }
            state["stages"]["05"] = packages_result
            package_outputs = {
                code: PackageTasksOutput.model_validate((record_.get("output") or {}))
                for code, record_ in package_records.items()
                if record_.get("status") == "completed"
            }
            if len(package_outputs) != len(package_codes):
                missing = [code for code in package_codes if code not in package_outputs]
                return _block_result(
                    state=state,
                    bench=bench,
                    run=run,
                    status="failed",
                    stage="05",
                    blockers=blockers_from_errors("05", [f"工作包任务缺少: {missing}"]),
                    errors=[f"工作包任务缺少: {missing}"],
                    message="任务拆解结果不完整",
                )
            graph, meta, program_errors = assemble_plan(
                packages_output=packages_output,
                package_outputs=package_outputs,
                spec=spec,
                design=design,
                acceptance_index=acceptance_index,
                extra_sources=extra_sources,
                capacity_points=int(effective_limits.get("capacity_points") or 600),
                max_points_per_task=int(effective_limits.get("max_points_per_task") or 8),
                repository_evidence=repository_evidence,
            )
            unique_program_errors = list(dict.fromkeys(program_errors))
            program_validation = {
                "ok": not unique_program_errors,
                "errors": unique_program_errors,
                "findings": _program_findings(unique_program_errors),
                "warnings": [],
            }
            state["program_validation"] = program_validation
            state["task_graph"] = graph.model_dump() if graph is not None else {}
            state["handoffs"] = copy.deepcopy(meta.get("handoffs") or [])
            state["cross_package_dependencies"] = copy.deepcopy(meta.get("cross_package_dependencies") or [])
            state["local_to_global"] = copy.deepcopy(meta.get("local_to_global") or {})
            version_state = _current_version_state(state)
            version_state.update(
                {
                    "work_packages": [item.model_dump() for item in packages_output.work_packages],
                    "assignments": [item.model_dump() for item in packages_output.assignments],
                    "handoffs": copy.deepcopy(meta.get("handoffs") or []),
                    "task_mapping": copy.deepcopy(meta.get("local_to_global") or {}),
                    "cross_package_dependencies": copy.deepcopy(meta.get("cross_package_dependencies") or []),
                    "task_graph": graph.model_dump() if graph is not None else {},
                }
            )
            if active_repair and str(active_repair.get("base_version") or "") in {
                str(key) for key in (state.get("versions") or {})
            }:
                previous_state = (state.get("versions") or {}).get(str(active_repair.get("base_version")))
                if isinstance(previous_state, dict):
                    version_state["repair_diff"] = _diff_versions(
                        previous_state,
                        version_state,
                        active_repair.get("output") or {},
                    )
                    version_state["restart_stage"] = active_repair.get("restart_stage")
            _sync_stage_state(state)
            _save_progress(bench, run, state)
            if program_errors:
                # Program validation feedback can be repaired via 08 (counts as
                # an automatic repair round) when budget remains.
                if int(state.get("repair_round") or 0) >= int(effective_limits.get("max_repair_rounds") or 2):
                    return _block_result(
                        state=state,
                        bench=bench,
                        run=run,
                        status="needs_human",
                        stage="05",
                        blockers=blockers_from_errors("05", program_errors),
                        errors=list(program_errors),
                        message="任务计划程序校验未通过，自动返修已达上限，需人工处理",
                    )
                repair_outcome = await _run_repair_cycle(
                    bench=bench,
                    run=run,
                    record=record,
                    state=state,
                    prompts=prompts,
                    leader=leader,
                    spec=spec,
                    design=design,
                    acceptance_index=acceptance_index,
                    understanding_output=understanding_output,
                    strategy_output=strategy_output,
                    packages_output=packages_output,
                    graph=graph,
                    meta=meta,
                    program_validation=program_validation,
                    reviews={},
                    limits=effective_limits,
                    extra_sources=extra_sources,
                    repository_evidence=repository_evidence,
                    command_context=command_context,
                    program_errors=list(dict.fromkeys(program_errors)),
                )
                if repair_outcome.get("return"):
                    return repair_outcome["return"]
                restart_stage = repair_outcome.get("restart_stage") or "02"
                continue
            # ---- 06 & 07 parallel independent reviews ----
            task_by_code = {task.code: task for task in graph.tasks}
            review_results: dict[str, Any] = dict(state.get("reviews") or {})
            review_coros: dict[str, Any] = {}
            for role_key, stage_code, schema_cls, validator in (
                ("product", "06", ProductReviewOutput, validate_product_review),
                ("technical", "07", TechnicalReviewOutput, validate_technical_review),
            ):
                role_ctx = reviewers[role_key]
                material_review = _review_material(
                    stage_code=stage_code,
                    plan_version=plan_version,
                    spec=spec,
                    design=design,
                    record=record,
                    acceptance_index=acceptance_index,
                    packages_output=packages_output,
                    graph=graph,
                    meta=meta,
                    strategy_output=strategy_output,
                    understanding_output=understanding_output,
                    program_validation=program_validation,
                    repository_evidence=repository_evidence,
                    command_context=command_context,
                )
                digest = _stage_digest(
                    stage_code,
                    state["manifest_digest"],
                    material_review | {"validation_feedback": []},
                )
                existing_review = review_results.get(role_key)
                if (
                    isinstance(existing_review, dict)
                    and existing_review.get("status") == "completed"
                    and existing_review.get("plan_version") == plan_version
                    and existing_review.get("input_digest") == digest
                ):
                    continue

                def make_review(
                    rk=role_key,
                    sc=stage_code,
                    rc=role_ctx,
                    mat=dict(material_review),
                    cls=schema_cls,
                    val=validator,
                    dg=digest,
                ):
                    async def run_review() -> dict[str, Any]:
                        _emit(bench, run, "planning.review_started", sc, {"review": rk, "plan_version": plan_version})
                        result = await _call_stage(
                            bench=bench,
                            session_id=record.session_id,
                            role_ctx=rc,
                            stage_code=sc,
                            prompts=prompts,
                            material={**mat, "plan_version": plan_version},
                            schema_cls=cls,
                            validate=lambda output: val(
                                output,
                                plan_version=plan_version,
                                **(
                                    {"task_by_code": task_by_code}
                                    if sc == "07"
                                    else {
                                        "acceptance_index": acceptance_index,
                                        "task_by_code": task_by_code,
                                    }
                                ),
                            ),
                            format_retries=int(effective_limits.get("format_retries") or 2),
                            validation_retries=int(effective_limits.get("validation_retries") or 2),
                            timeout=float(effective_limits.get("planning_review_timeout_s") or DEFAULT_TIMEOUT_SECONDS),
                            operation=f"planning_v2_{sc}_{rk}",
                            initial_feedback=None,
                        )
                        _normalize_review_finding_ids((result or {}).get("output"), rk)
                        result.update(
                            {
                                "reviewer_role": rk,
                                "reviewer_bot_id": rc.bot.bot_id,
                                "reviewer_name": rc.bot.display_name,
                                "plan_version": plan_version,
                                "input_digest": dg,
                                "finished_at": _now_iso(),
                            }
                        )
                        if int(state.get("current_plan_version") or 1) != plan_version:
                            return result
                        review_results[rk] = result
                        state["reviews"] = review_results
                        _sync_stage_state(state)
                        _save_progress(bench, run, state)
                        _emit(
                            bench,
                            run,
                            "planning.review_finished",
                            sc,
                            {
                                "review": rk,
                                "status": result.get("status"),
                                "verdict": (result.get("output") or {}).get("verdict") if isinstance(result.get("output"), dict) else "",
                                "plan_version": plan_version,
                                "duration_ms": result.get("duration_ms", 0),
                            },
                        )
                        return result
                    return run_review()
                review_coros[role_key] = make_review()
            if review_coros:
                outcome = await _run_concurrent(
                    review_coros,
                    concurrency=2,
                    is_blocked=lambda item: item.get("status") != "completed",
                )
                for key in outcome.cancelled:
                    if key not in review_results or review_results[key].get("status") not in {"completed", "failed"}:
                        review_results[key] = {
                            "status": "failed",
                            "stage": "07" if key == "technical" else "06",
                            "reviewer_role": key,
                            "plan_version": plan_version,
                            "failed_reason": "cancelled",
                            "errors": ["已取消（另一位评审失败或被阻塞）"],
                            "duration_ms": 0,
                            "usage": {},
                            "retries": 0,
                            "attempts": 0,
                        }
                state["reviews"] = review_results
                _sync_stage_state(state)
                _save_progress(bench, run, state)
                if outcome.error is not None:
                    return _block_result(
                        state=state,
                        bench=bench,
                        run=run,
                        status="failed",
                        stage="06",
                        blockers=blockers_from_errors("06", [str(outcome.error)]),
                        errors=[f"评审调用失败: {outcome.error}"],
                        message="计划评审调用失败，未进入确认",
                    )
            product_review = review_results.get("product") or {}
            technical_review = review_results.get("technical") or {}
            combined = combine_review_verdicts(product_review, technical_review)
            state["reviews"] = review_results
            state["reviews"]["combined"] = {
                "verdict": combined,
                "plan_version": plan_version,
                "product_verdict": (product_review.get("output") or {}).get("verdict") if isinstance(product_review.get("output"), dict) else "",
                "technical_verdict": (technical_review.get("output") or {}).get("verdict") if isinstance(technical_review.get("output"), dict) else "",
                "completed": combined in {"pass", "revise", "escalate"},
            }
            _sync_stage_state(state)
            _save_progress(bench, run, state)
            if combined == "incomplete":
                errors = []
                for key, label in (("product", "产品评审"), ("technical", "技术评审")):
                    review = review_results.get(key) or {}
                    if review.get("status") != "completed":
                        reason = review.get("failed_reason") or (review.get("output") or {}).get("verdict") or "未完成"
                        errors.append(f"{label}未完成或失效: {reason}")
                return _block_result(
                    state=state,
                    bench=bench,
                    run=run,
                    status="blocked",
                    stage="06",
                    blockers=blockers_from_errors("06", errors or ["评审未完成"]),
                    errors=errors or ["评审未完成"],
                    message="两份评审未同时有效完成，不能确认计划",
                )
            if combined == "escalate":
                decisions = _escalation_decisions(product_review, technical_review)
                errors = [item["detail"] for item in decisions] or ["评审要求人工裁决"]
                return _block_result(
                    state=state,
                    bench=bench,
                    run=run,
                    status="needs_human",
                    stage="08",
                    blockers=blockers_from_errors("08", errors),
                    errors=errors,
                    message="评审提出需要人工裁决的问题，已停止自动返修并等待人工处理",
                    user_decisions=decisions,
                )
            if combined == "pass":
                state["status"] = "passed"
                state["blocked_stage"] = ""
                state["blockers"] = []
                state["errors"] = []
                state["message"] = "双评审通过同一计划版本，等待人工确认 PLAN"
                state["final_plan_version"] = plan_version
                version_state = _current_version_state(state)
                version_state["status"] = "passed"
                version_state["task_graph"] = graph.model_dump()
                version_state["reviews"] = copy.deepcopy(state["reviews"])
                version_state["program_validation"] = copy.deepcopy(program_validation)
                version_state["storage_path"] = _persist_version_file(bench, run, state, plan_version)
                _sync_stage_state(state)
                _save_progress(bench, run, state)
                _emit(bench, run, "planning.passed", run.id, {"plan_version": plan_version})
                return {
                    "status": "passed",
                    "stage": "",
                    "graph": graph,
                    "plan_version": plan_version,
                    "summary": _summary(state),
                    "manifest_digest": state["manifest_digest"],
                    "meta": meta,
                    "state": state,
                }
            # combined == revise -> 08 repair (auto repair capped).
            if int(state.get("repair_round") or 0) >= int(effective_limits.get("max_repair_rounds") or 2):
                findings = _all_review_finding_ids(review_results)
                return _block_result(
                    state=state,
                    bench=bench,
                    run=run,
                    status="needs_human",
                    stage="08",
                    blockers=blockers_from_errors(
                        "08",
                        [f"自动返修已达 {effective_limits.get('max_repair_rounds')} 轮上限，仍需修改"] + [
                            f"{row['id']}: {row.get('impact') or row.get('counterexample') or ''}"
                            for row in findings.values()
                        ],
                    ),
                    errors=[f"自动返修已达 {effective_limits.get('max_repair_rounds')} 轮上限，仍需人工处理"],
                    message="两轮自动返修后评审仍未通过，需人工处理",
                    user_decisions=[
                        {
                            "kind": "repair_rounds_exhausted",
                            "finding_id": row["id"],
                            "source": row.get("source") or "",
                            "detail": row.get("counterexample") or row.get("impact") or "",
                            "minimal_fix": row.get("minimal_fix") or "",
                        }
                        for row in findings.values()
                    ],
                )
            repair_outcome = await _run_repair_cycle(
                bench=bench,
                run=run,
                record=record,
                state=state,
                prompts=prompts,
                leader=leader,
                spec=spec,
                design=design,
                acceptance_index=acceptance_index,
                understanding_output=understanding_output,
                strategy_output=strategy_output,
                packages_output=packages_output,
                graph=graph,
                meta=meta,
                program_validation=program_validation,
                reviews=review_results,
                limits=effective_limits,
                extra_sources=extra_sources,
                repository_evidence=repository_evidence,
                command_context=command_context,
                program_errors=[],
            )
            if repair_outcome.get("return"):
                return repair_outcome["return"]
            restart_stage = repair_outcome.get("restart_stage") or "02"
            continue
    except asyncio.CancelledError:
        state["status"] = "interrupted"
        state["message"] = "任务计划生成已取消或中断"
        _save_progress(bench, run, state)
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("planning v2 failed")
        errors = [str(exc) if isinstance(exc, ValidationFailed) else f"规划生成失败（{type(exc).__name__}）"]
        return _block_result(
            state=state,
            bench=bench,
            run=run,
            status="failed",
            stage=state.get("blocked_stage") or _current_stage(state) or "02",
            blockers=blockers_from_errors(state.get("blocked_stage") or "02", errors),
            errors=errors,
            message="任务计划生成失败",
        )


def _escalation_decisions(product: dict[str, Any], technical: dict[str, Any]) -> list[dict[str, Any]]:
    decisions: list[dict[str, Any]] = []
    for role, label, review in (
        ("product", "产品评审", product),
        ("technical", "技术评审", technical),
    ):
        output = review.get("output") if isinstance(review.get("output"), dict) else {}
        if output.get("verdict") != "escalate":
            continue
        for finding in output.get("findings") or []:
            if not isinstance(finding, dict):
                continue
            detail = finding.get("counterexample") or finding.get("failure_condition") or finding.get("minimal_fix") or "需要人工裁决"
            decisions.append(
                {
                    "kind": "review_escalation",
                    "review": role,
                    "label": label,
                    "finding_id": finding.get("id") or "",
                    "detail": str(detail),
                    "impact": str(finding.get("impact") or ""),
                    "minimal_fix": str(finding.get("minimal_fix") or ""),
                    "recheck": str(finding.get("recheck") or ""),
                    "plan_version": output.get("plan_version"),
                }
            )
    if not decisions:
        decisions.append(
            {
                "kind": "review_escalation",
                "detail": "评审要求人工裁决，需补充证据或修改批准决定",
            }
        )
    return decisions


async def _run_repair_cycle(
    *,
    bench: Any,
    run: Any,
    record: Any,
    state: dict[str, Any],
    prompts: PromptBundle,
    leader: RoleContext,
    spec: SpecDoc,
    design: DesignDoc,
    acceptance_index: list[dict[str, Any]],
    understanding_output: UnderstandingOutput,
    strategy_output: StrategyOutput,
    packages_output: PackagesOutput,
    graph: TaskGraph | None,
    meta: dict[str, Any],
    program_validation: dict[str, Any],
    reviews: dict[str, Any],
    limits: dict[str, Any],
    extra_sources: set[str],
    repository_evidence: dict[str, Any],
    command_context: dict[str, Any],
    program_errors: list[str],
) -> dict[str, Any]:
    plan_version = int(state["current_plan_version"])
    package_codes = [item.code for item in packages_output.work_packages]
    task_codes = [task.code for task in (graph.tasks if graph is not None else [])]
    material_repair = _repair_material(
        plan_version=plan_version,
        spec=spec,
        design=design,
        record=record,
        acceptance_index=acceptance_index,
        understanding_output=understanding_output,
        strategy_output=strategy_output,
        packages_output=packages_output,
        graph=graph,
        meta=meta,
        program_validation=program_validation,
        reviews=reviews,
        allowed_scope={
            "restart_stages": ["02", "03", "04", "05", "06", "07"],
            "packages": package_codes,
            "can_change_acceptance_decisions": False,
            "can_delete_requirements": False,
            "fixable_without_human": [
                "05 阶段任务拆解、write_set/outputs/inputs、验收命令、handoff 产物编号与路径、任务依赖、重复生产方与写入顺序、测试断言补充",
                "在已批准设计接口契约下重新生成 03/04/05 等允许阶段的内容",
            ],
            "must_escalate_when": [
                "批准需求或批准设计本身互相矛盾且无法从批准材料中得到唯一业务决定",
                "需要改变已批准业务规则、接口职责归属、权限边界、资金/数据迁移策略或扩大授权范围",
            ],
            "status_rule": (
                "只要所有意见都能在批准材料和允许修改范围内修复，必须输出 status=ready、resolutions 使用 拟修复/已有证据，"
                "并给出 changes 与 rechecks；只有确实需要人工决定时才输出 status=blocked 且对应 disposition=需裁决。"
                "不得用 blocked 逃避可修复的字段、命令、任务拆分或 handoff 校验问题。restart_stage 按真正需要重新生成的最早阶段填写。"
            ),
            "note": "只提交返修指令；每条评审意见必须保留编号并给出处理结果；由对应阶段重新生成后重新校验与双评。",
        },
    )
    digest = _stage_digest("08", state["manifest_digest"], material_repair | {"validation_feedback": program_errors})
    cached = (state.get("repair") or {}).get("result")
    if (
        isinstance(cached, dict)
        and cached.get("status") == "completed"
        and cached.get("input_digest") == digest
        and cached.get("plan_version") == plan_version
    ):
        repair_result = cached
    else:
        state["repair"] = {
            "round": int(state.get("repair_round") or 0) + 1,
            "plan_version": plan_version,
            "status": "running",
        }
        _emit(bench, run, "planning.repair_started", "08", {"plan_version": plan_version})
        _save_progress(bench, run, state)
        repair_result = await _call_stage(
            bench=bench,
            session_id=record.session_id,
            role_ctx=leader,
            stage_code="08",
            prompts=prompts,
            material={**material_repair, "plan_version": plan_version},
            schema_cls=RepairOutput,
            validate=lambda output: validate_repair(
                output,
                plan_version=plan_version,
                reviews=reviews,
                package_codes=package_codes,
                task_codes=task_codes,
                acceptance_index=acceptance_index,
                program_errors=program_errors,
            ),
            format_retries=int(limits.get("format_retries") or 2),
            validation_retries=int(limits.get("validation_retries") or 2),
            timeout=float(limits.get("planning_stage_timeout_s") or DEFAULT_TIMEOUT_SECONDS),
            operation=f"planning_v2_{STAGE_OPERATIONS['08']}",
            initial_feedback=program_errors or None,
        )
        repair_result.update(
            {
                "plan_version": plan_version,
                "input_digest": digest,
                "finished_at": _now_iso(),
            }
        )
        state["repair"] = {
            "round": int(state.get("repair_round") or 0) + 1,
            "plan_version": plan_version,
            "result": repair_result,
        }
        _save_progress(bench, run, state)
        _emit(
            bench,
            run,
            "planning.repair_finished",
            "08",
            {
                "plan_version": plan_version,
                "status": repair_result.get("status"),
                "duration_ms": repair_result.get("duration_ms", 0),
            },
        )
    if repair_result.get("status") == "blocked":
        blockers = _blocked_from_stage("08", repair_result)
        return {
            "return": _block_result(
                state=state,
                bench=bench,
                run=run,
                status="needs_human",
                stage="08",
                blockers=blockers,
                errors=["计划返修返回 blocked"],
                message="计划返修发现需要人工裁决或补充证据的问题",
                user_decisions=[
                    {
                        "kind": "repair_blocked",
                        "detail": json.dumps(item, ensure_ascii=False),
                    }
                    for item in blockers
                ],
            )
        }
    if repair_result.get("status") != "completed":
        return {
            "return": _block_result(
                state=state,
                bench=bench,
                run=run,
                status="failed",
                stage="08",
                blockers=blockers_from_errors("08", repair_result.get("errors") or ["返修指令生成失败"]),
                errors=list(repair_result.get("errors") or ["返修指令生成失败"]),
                message="计划返修指令生成失败",
            )
        }
    repair_output = RepairOutput.model_validate(repair_result.get("output") or {})
    if repair_output.status == "blocked" or any(
        item.disposition == "需裁决" for item in repair_output.resolutions
    ):
        blockers = list(getattr(repair_output, "blockers", []) or [])
        blocker_dicts = [item.model_dump() for item in blockers] or blockers_from_errors(
            "08", ["计划返修需要人工裁决"]
        )
        decisions = [
            {
                "kind": "repair_needs_decision",
                "opinion_id": item.opinion_id,
                "rationale": item.rationale,
                "evidence": item.evidence,
            }
            for item in repair_output.resolutions
            if item.disposition == "需裁决"
        ]
        return {
            "return": _block_result(
                state=state,
                bench=bench,
                run=run,
                status="needs_human",
                stage="08",
                blockers=blocker_dicts,
                errors=["计划返修需要人工裁决或补充证据"],
                message="计划返修需要人工裁决，未自动重新生成",
                user_decisions=decisions,
            )
        }
    new_version = plan_version + 1
    restart_stage = repair_output.restart_stage
    # Validate affected packages exist (already checked by validator).
    state["current_plan_version"] = new_version
    state["repair_round"] = int(state.get("repair_round") or 0) + 1
    state["final_plan_version"] = None
    targeted_packages = _targeted_repair_packages(
        repair_output, packages_output, strategy_output, restart_stage=restart_stage
    )
    # Preserve completed stages strictly before the restart stage; all
    # downstream stages/packages/reviews are invalidated, while unaffected
    # package task outputs are reused without another model call.
    kept_stages = {
        code: copy.deepcopy(record_)
        for code, record_ in (state.get("stages") or {}).items()
        if code in {"02", "03", "04"} and int(code) < int(restart_stage)
    }
    kept_packages: dict[str, Any] = {}
    if int(restart_stage) >= 5:
        for code, record_ in (state.get("packages") or {}).items():
            if (
                code in targeted_packages
                or not isinstance(record_, dict)
                or record_.get("status") != "completed"
            ):
                continue
            reused = copy.deepcopy(record_)
            reused["reused"] = True
            reused["reused_from_version"] = int(record_.get("plan_version") or plan_version)
            reused["plan_version"] = new_version
            reused["input_version"] = new_version
            kept_packages[code] = reused
    state["stages"] = kept_stages
    state["packages"] = kept_packages
    state["program_validation"] = {"ok": False, "errors": [], "findings": [], "warnings": []}
    state["reviews"] = {}
    state["repair"] = {
        "round": int(state.get("repair_round") or 0),
        "plan_version": plan_version,
        "result": repair_result,
        "restart_stage": restart_stage,
        "targeted_packages": sorted(targeted_packages),
    }
    state["restart_stage"] = restart_stage
    state["active_repair"] = {
        "base_version": plan_version,
        "plan_version": new_version,
        "restart_stage": restart_stage,
        "targeted_packages": sorted(targeted_packages),
        "output": repair_output.model_dump(),
    }
    # Prepare version snapshot; diff is filled after the new version's graph is
    # assembled so before/after accurately reflects the regenerated plan.
    new_version_state = _current_version_state(state)
    new_version_state["plan_version"] = new_version
    new_version_state["reused_stages"] = sorted(kept_stages.keys())
    new_version_state["reused_packages"] = sorted(kept_packages.keys())
    new_version_state["restart_stage"] = restart_stage
    new_version_state["storage_path"] = _persist_version_file(bench, run, state, new_version)
    state["history"].append(
        {
            "event": "repair_restart",
            "from_version": plan_version,
            "to_version": new_version,
            "restart_stage": restart_stage,
            "affected_packages": repair_output.affected_packages,
            "targeted_packages": sorted(targeted_packages),
            "at": _now_iso(),
        }
    )
    _sync_stage_state(state)
    _save_progress(bench, run, state)
    return {"restart_stage": restart_stage}


# ---------------------------------------------------------------------------
# Approval and recovery helpers


async def validate_plan_gate_context(
    bench: Any, run: Any, gate: dict[str, Any]
) -> None:
    """Recompute the frozen v2 manifest at approval time and fail closed."""
    payload = gate.get("payload") or {}
    state = (getattr(run, "artifacts", None) or {}).get("planning_v2")
    is_v2 = payload.get("planning_version") == 2 or (
        isinstance(state, dict) and state.get("planning_version") == 2
    )
    if not is_v2:
        return
    if not isinstance(state, dict):
        raise ValidationFailed("规划 v2 状态缺失，不能确认计划")
    discussion_id = str((getattr(run, "artifacts", None) or {}).get("discussion_session_id") or "")
    if not discussion_id:
        raise ValidationFailed("规划 v2 缺少讨论会话信息，不能确认计划")
    async with bench.db_session() as session:
        record = await DiscussionSessionStore(session).get(discussion_id)
    if record is None:
        raise ValidationFailed("讨论会话不存在，不能确认计划")
    artifacts = getattr(run, "artifacts", None) or {}
    if artifacts.get("spec") is None or artifacts.get("design") is None:
        raise ValidationFailed("批准材料不完整，不能确认计划")
    try:
        spec = SpecDoc.model_validate(artifacts["spec"])
        design = DesignDoc.model_validate(artifacts["design"])
    except Exception as exc:  # noqa: BLE001
        raise ValidationFailed("批准材料格式无效，不能确认计划") from exc
    try:
        snapshot = await _build_planning_manifest_snapshot(
            bench, run, record, spec=spec, design=design
        )
    except PlanningSetupError as exc:
        raise ValidationFailed(f"规划上下文校验失败：{exc}") from exc
    stored_digest = str(
        state.get("manifest_digest") or _manifest_digest(state.get("manifest") or {})
    )
    if snapshot["manifest_digest"] != stored_digest:
        conflict = _freeze_conflict_payload(
            state.get("manifest") or {},
            snapshot["manifest"],
            snapshot["manifest_digest"],
            stored_digest=stored_digest,
            previous_status=str(state.get("status") or ""),
        )
        message = _freeze_conflict_message(conflict)
        state["status"] = "blocked"
        state["blocked_stage"] = str(state.get("blocked_stage") or "02")
        state["errors"] = [message]
        state["blockers"] = blockers_from_errors("02", [message])
        state["message"] = message
        state["freeze_conflict"] = conflict
        state["resume_conflict"] = {
            "stored_manifest_digest": stored_digest,
            "current_manifest_digest": snapshot["manifest_digest"],
        }
        gate_payload = gate.setdefault("payload", {})
        gate_payload["freeze_conflict"] = copy.deepcopy(conflict)
        _save_progress(bench, run, state)
        raise ValidationFailed(message)


async def restore_freeze_environment(bench: Any, run: Any, gate: dict[str, Any]) -> None:
    state = (getattr(run, "artifacts", None) or {}).get("planning_v2")
    if not isinstance(state, dict):
        raise ValidationFailed("规划 v2 状态缺失，不能恢复规划环境")
    discussion_id = str((getattr(run, "artifacts", None) or {}).get("discussion_session_id") or "")
    if not discussion_id:
        raise ValidationFailed("规划 v2 缺少讨论会话信息，不能恢复规划环境")
    async with bench.db_session() as session:
        record = await DiscussionSessionStore(session).get(discussion_id)
    if record is None:
        raise ValidationFailed("讨论会话不存在，不能恢复规划环境")
    artifacts = getattr(run, "artifacts", None) or {}
    if artifacts.get("spec") is None or artifacts.get("design") is None:
        raise ValidationFailed("批准材料不完整，不能恢复规划环境")
    try:
        spec = SpecDoc.model_validate(artifacts["spec"])
        design = DesignDoc.model_validate(artifacts["design"])
    except Exception as exc:  # noqa: BLE001
        raise ValidationFailed("批准材料格式无效，不能恢复规划环境") from exc
    try:
        snapshot = await _build_planning_manifest_snapshot(
            bench, run, record, spec=spec, design=design
        )
    except PlanningSetupError as exc:
        raise ValidationFailed(f"规划上下文校验失败：{exc}") from exc
    stored_digest = str(
        state.get("manifest_digest") or _manifest_digest(state.get("manifest") or {})
    )
    if snapshot["manifest_digest"] != stored_digest:
        existing_conflict = state.get("freeze_conflict") if isinstance(state.get("freeze_conflict"), dict) else {}
        conflict = _freeze_conflict_payload(
            state.get("manifest") or {},
            snapshot["manifest"],
            snapshot["manifest_digest"],
            stored_digest=stored_digest,
            previous_status=str(existing_conflict.get("previous_status") or state.get("status") or ""),
        )
        sections = "、".join(conflict.get("changed_sections") or ["规划环境"])
        message = f"规划冻结输入尚未恢复（{sections}）：请恢复原规划环境后再继续，仍不能确认旧计划"
        state["status"] = "blocked"
        state["blocked_stage"] = str(state.get("blocked_stage") or "02")
        state["errors"] = [message]
        state["blockers"] = blockers_from_errors("02", [message])
        state["message"] = message
        state["freeze_conflict"] = conflict
        gate_payload = gate.setdefault("payload", {})
        gate_payload["freeze_conflict"] = copy.deepcopy(conflict)
        _save_progress(bench, run, state)
        raise ValidationFailed(message)
    conflict = state.get("freeze_conflict") if isinstance(state.get("freeze_conflict"), dict) else {}
    previous_status = str(conflict.get("previous_status") or state.get("status") or "passed")
    state.pop("freeze_conflict", None)
    state.pop("resume_conflict", None)
    state["errors"] = []
    state["blockers"] = []
    state["status"] = previous_status
    if previous_status == "passed":
        state["message"] = "规划环境已恢复，可继续确认原计划"
        state["blocked_stage"] = ""
    gate_payload = gate.setdefault("payload", {})
    gate_payload.pop("freeze_conflict", None)
    _save_progress(bench, run, state)


def validate_plan_gate_for_approval(run: Any, gate: dict[str, Any]) -> None:
    payload = gate.get("payload") or {}
    state = (getattr(run, "artifacts", None) or {}).get("planning_v2")
    is_v2 = payload.get("planning_version") == 2 or (
        isinstance(state, dict) and state.get("planning_version") == 2
    )
    if not is_v2:
        return
    if not isinstance(state, dict):
        raise ValidationFailed("规划 v2 状态缺失，不能确认计划")
    if state.get("status") != "passed":
        raise ValidationFailed("计划尚未通过程序校验与双评审，不能确认")
    plan_version = payload.get("plan_version")
    try:
        plan_version_int = int(plan_version)
    except (TypeError, ValueError):
        raise ValidationFailed("计划关卡缺少有效计划版本")
    if int(state.get("final_plan_version") or 0) != plan_version_int:
        raise ValidationFailed("计划关卡版本与已通过评审的计划版本不一致")
    reviews = state.get("reviews") or {}
    for role, label in (("product", "产品评审"), ("technical", "技术评审")):
        review = reviews.get(role) or {}
        output = review.get("output") if isinstance(review.get("output"), dict) else {}
        if review.get("status") != "completed" or output.get("verdict") != "pass":
            raise ValidationFailed(f"{label}未通过或缺失，不能确认计划")
        if int(output.get("plan_version") or 0) != plan_version_int:
            raise ValidationFailed(f"{label}针对的是旧计划版本，不能确认当前计划")
    if int((reviews.get("combined") or {}).get("plan_version") or 0) != plan_version_int:
        raise ValidationFailed("双评审组合版本与计划版本不一致")
    plan = (getattr(run, "artifacts", None) or {}).get("plan")
    if payload.get("plan") != plan:
        raise ValidationFailed("计划关卡对象与当前计划版本不一致")
    if payload.get("manifest_digest") and payload.get("manifest_digest") != state.get("manifest_digest"):
        raise ValidationFailed("计划关卡冻结的规划上下文与当前计划不一致")
    manifest = state.get("manifest") or {}
    frozen = manifest.get("approved_document_sha256") or {}
    artifacts = getattr(run, "artifacts", None) or {}
    spec = artifacts.get("spec")
    design = artifacts.get("design")
    if spec is not None and frozen.get("spec") and hash_artifact(spec) != frozen.get("spec"):
        raise ValidationFailed("批准 SPEC 已变化，不能确认旧计划")
    if design is not None and frozen.get("design") and hash_artifact(design) != frozen.get("design"):
        raise ValidationFailed("批准 DESIGN 已变化，不能确认旧计划")
    approved_spec = str(artifacts.get("approved_specification") or "")
    if approved_spec and frozen.get("approved_specification") and hashlib.sha256(approved_spec.encode("utf-8")).hexdigest() != frozen.get("approved_specification"):
        raise ValidationFailed("批准需求正文已变化，不能确认旧计划")
    limits = _limits_from_run(run)
    frozen_protocol = str(manifest.get("planning_protocol") or "2")
    if frozen_protocol == "2.1":
        from app.discussion.planning_v2_1 import load_prompt_bundle_v21

        prompts = load_prompt_bundle_v21()
    else:
        prompts = load_prompt_bundle()
    frozen_limits = (manifest.get("policy_limits") or {})
    compared_keys = (
        "capacity_points",
        "max_write_files",
        "max_points_per_task",
        "min_work_packages",
        "max_work_packages",
        "max_tasks_per_package",
        "max_repair_rounds",
    )
    for key in compared_keys:
        if frozen_limits.get(key) is not None and limits.get(key) != frozen_limits.get(key):
            raise ValidationFailed(f"策略限制 {key} 已变化，请重新生成计划后再确认")
    frozen_prompts = manifest.get("prompt_versions") or {}
    for code, meta in prompts.versions.items():
        if frozen_protocol == "2.1" and (
            frozen_prompts.get(code, {}).get("supplement_sha256") != meta.get("supplement_sha256")
        ):
            raise ValidationFailed(f"评审补充提示词 {code} 已变化，请重新生成计划后再确认")
        if frozen_prompts.get(code, {}).get("sha256") not in {None, meta.get("sha256")}:
            raise ValidationFailed(f"提示词版本 {code} 已变化，不能确认旧计划")


def _limits_from_run(run: Any) -> dict[str, Any]:
    plan = copy.deepcopy((getattr(run, "limits", None) or {}).get("plan") or {})
    defaults = {
        "capacity_points": 600,
        "max_write_files": 8,
        "max_points_per_task": 8,
        "min_work_packages": 3,
        "max_work_packages": 10,
        "max_tasks_per_package": 25,
        "max_repair_rounds": 2,
    }
    for key, value in defaults.items():
        plan.setdefault(key, value)
    return plan


def recover_interrupted_planning(run: Any) -> dict[str, Any] | None:
    """Mark persisted in-flight v2 planning as interrupted, preserving stages."""
    state = (getattr(run, "artifacts", None) or {}).get("planning_v2")
    if not isinstance(state, dict) or state.get("planning_version") != 2:
        return None
    if state.get("status") != "running":
        return None
    state["status"] = "interrupted"
    state["message"] = "服务重启中断了任务计划生成；已完成且输入一致的阶段结果已保留，请确认重试"
    state["blocked_stage"] = state.get("blocked_stage") or ""
    run.artifacts["planning_v2"] = state
    return state


def interrupted_planning_message() -> str:
    return "服务重启中断了任务计划生成；已完成且输入一致的阶段结果已保留，未自动生成或执行计划；请人工重试"


__all__ = [
    "PlanningSetupError",
    "PromptBundle",
    "RoleContext",
    "assemble_plan",
    "blockers_from_errors",
    "build_acceptance_index",
    "collect_repository_evidence",
    "combine_review_verdicts",
    "design_gap_errors",
    "effective_planning_protocol",
    "effective_planning_version",
    "load_prompt_bundle",
    "planning_summary",
    "recover_interrupted_planning",
    "resolve_reviewers",
    "run_planning_v2",
    "validate_package_tasks",
    "validate_packages",
    "validate_plan_gate_context",
    "validate_plan_gate_for_approval",
    "validate_product_review",
    "validate_repair",
    "validate_strategy",
    "validate_technical_review",
    "validate_understanding",
]

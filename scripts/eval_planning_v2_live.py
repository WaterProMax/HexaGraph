#!/usr/bin/env python3
"""Round-2 live evaluation of planning v2.

Three evidence classes are kept separate in the report:

* A / B cases run the whole pipeline from approved requirements/design with the
  real configured model.
* C cases use controlled intermediate stage outputs (test-only provider wrapper)
  and let the real model perform the review, repair and re-review stages.
* D cases are deterministic pytest tests under backend/tests/integration.

The script never prints credentials. It records per-stage attempts, retries,
diagnostics, prompt digests, model calls, token usage, reviews, repairs and
expected-vs-actual outcomes, and can save desensitized successful plan samples.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import hashlib
import json
import shutil
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from app.agents.runtime import RoleRegistry
from app.discussion import planning, planning_v2
from app.events.bus import BUS
from app.discussion.models import DecisionPackage, DiscussionBudget, DiscussionSession
from app.discussion.session_store import DiscussionSessionStore
from app.execution.baseline import hash_artifact
from app.execution.run_profile import store_approved_baseline_hash
from app.llm.gateway import Gateway
from app.llm.providers import DashScopeProvider
from app.llm.types import LLMResult
from app.main import create_app
from app.services.runtime import Workbench
from app.settings import get_settings, load_models, load_roles
from httpx import ASGITransport, AsyncClient
from planning_v2_eval_cases import legacy_scenarios, scenarios

CATEGORY_LABELS = {
    "A": "完整端到端真实模型（正常项目）",
    "B": "完整端到端真实模型（应准确阻塞）",
    "C": "受控中间产物 + 真实模型评审/返修阶段测试",
    "D": "Mock 确定性自动化测试（pytest: backend/tests/integration/test_planning_v2_recovery.py）",
}


class _LoggingProvider(DashScopeProvider):
    def __init__(self, models) -> None:
        super().__init__(models)
        self.errors: list[str] = []

    async def complete(self, *args, **kwargs):
        try:
            return await self.complete_inner(*args, **kwargs)
        except Exception as exc:
            self.errors.append(f"{type(exc).__name__}: {str(exc)[:300]}")
            raise

    async def complete_inner(self, *args, **kwargs):
        return await super().complete(*args, **kwargs)


def _safe_text(value: Any, limit: int = 1200) -> str:
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, default=str)
        except Exception:  # noqa: BLE001
            text = str(value)
    return text if len(text) <= limit else text[:limit] + f"...(truncated {len(text)} chars)"


def _truncate_list(values: Any, limit: int = 20) -> list[Any]:
    if not isinstance(values, list):
        return []
    return values[:limit]


def parse_planning_version(value: str) -> tuple[str, str]:
    """Return ``(planning_version, planning_protocol)``.

    ``2`` stays the default pipeline. ``2.1`` is explicit and still stores the
    integer planning version as 2 so existing gates keep working.
    """
    text = str(value or "2").strip()
    if text == "2.1":
        return "2", "2.1"
    if text in {"1", "2"}:
        return text, text
    raise ValueError(f"不支持的规划版本: {text}")


def outcome_bucket(classification: str) -> str:
    return {
        "expected_pass": "通过",
        "expected_repair_pass": "通过",
        "correct_block": "正确阻塞",
        "expected_escalation": "正确阻塞",
        "unexpected_block": "错误阻塞",
        "unexpected_pass": "错误通过",
        "runtime_failure": "技术失败",
        "service_unavailable": "服务不可用",
        "not_executed": "未执行",
        "unmet_expectation": "未达预期",
    }.get(classification, "未达预期")


def classify_case(met: bool, expect: str, status: str) -> str:
    if met and expect == "pass":
        return "expected_pass"
    if met and expect == "block":
        return "correct_block"
    if met and expect == "repair":
        return "expected_repair_pass"
    if met and expect == "escalate":
        return "expected_escalation"
    if status in {"failed", "interrupted"}:
        return "runtime_failure"
    if status == "passed":
        return "unexpected_pass"
    if status in {"blocked", "needs_human"}:
        return "unexpected_block"
    if status == "service_unavailable":
        return "service_unavailable"
    if status == "not_executed":
        return "not_executed"
    return "unmet_expectation"


def _operation_info(operation: str, material: dict[str, Any], *, protocol: str = "2") -> tuple[str, str, str]:
    package = material.get("package")
    package_code = str(package.get("code") or "") if isinstance(package, dict) else ""
    if ":" in operation:
        _base, suffix = operation.split(":", 1)
        package_code = package_code or suffix
    fixed = {
        "planning_v2_understanding": ("understanding", "02"),
        "planning_v2_strategy": ("strategy", "03"),
        "planning_v2_packages": ("packages", "04A" if protocol == "2.1" else "04"),
        "planning_v2_artifacts": ("artifacts", "04B"),
        "planning_v2_06_product": ("product_review", "06"),
        "planning_v2_07_technical": ("technical_review", "07"),
        "planning_v2_repair": ("repair", "08"),
    }
    prefixed = {
        "planning_v2_intents": ("intents", "05A"),
        "planning_v2_bindings": ("bindings", "05B"),
        "planning_v2_acceptance": ("acceptance", "05C"),
        "planning_v2_patch": ("patch", "PATCH"),
    }
    base = operation.split(":", 1)[0]
    if base in prefixed and package_code:
        key, stage = prefixed[base]
        return f"{key}:{package_code}", stage, package_code
    if operation == "planning_v2_tasks":
        return f"tasks:{package_code}", "05", package_code
    if operation in fixed:
        key, stage = fixed[operation]
        return key, stage, package_code
    return operation, "", package_code


def _parse_material(messages: list[dict[str, Any]]) -> dict[str, Any]:
    for message in reversed(messages or []):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, dict):
            return content
        if isinstance(content, str):
            try:
                parsed = json.loads(content)
            except (TypeError, ValueError):
                return {}
            return parsed if isinstance(parsed, dict) else {}
    return {}


def _prompt_text(messages: list[dict[str, Any]]) -> str:
    for message in messages or []:
        if isinstance(message, dict) and message.get("role") == "system":
            content = message.get("content")
            return content if isinstance(content, str) else ""
    return ""


class _HybridProvider:
    """Route selected operations to controlled JSON; everything else is real."""

    def __init__(
        self,
        live: _LoggingProvider,
        models,
        *,
        controlled: dict[str, Any] | None,
        prompt_texts: dict[str, str],
        expected_model: str,
        progress=None,
        protocol: str = "2",
    ) -> None:
        self.live = live
        self.models = models
        self._controlled: dict[str, list[dict[str, Any]]] = {}
        for key, value in (controlled or {}).items():
            items = value if isinstance(value, list) else [value]
            self._controlled[str(key)] = [copy.deepcopy(item) for item in items]
        self._initial_controlled = {key: len(items) for key, items in self._controlled.items()}
        self._consumed_controlled = {key: 0 for key in self._controlled}
        self.prompt_texts = prompt_texts
        self.expected_model = expected_model
        self.protocol = protocol
        self.records: list[dict[str, Any]] = []
        self.progress = progress

    @property
    def errors(self) -> list[str]:
        return self.live.errors

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return await self.live.embed(texts)

    def remaining_controlled(self) -> dict[str, dict[str, int]]:
        return {
            key: {"total": self._initial_controlled.get(key, 0), "consumed": self._consumed_controlled.get(key, 0), "remaining": len(items)}
            for key, items in self._controlled.items()
        }

    def _base_record(
        self,
        *,
        slot: str,
        messages: list[dict[str, Any]],
        material: dict[str, Any],
        operation: str,
        kwargs: dict[str, Any],
    ) -> dict[str, Any]:
        key, stage, package_code = _operation_info(operation, material, protocol=self.protocol)
        system = _prompt_text(messages)
        base = {
            "seq": len(self.records) + 1,
            "slot": slot,
            "operation": operation,
            "operation_key": key,
            "stage": stage,
            "plan_version": material.get("plan_version"),
            "package_code": package_code or material.get("package_code") or "",
            "requested_model": str(kwargs.get("model") or ""),
            "feedback_count": len(material.get("validation_feedback") or []) if isinstance(material.get("validation_feedback"), list) else 0,
            "feedback_preview": [_safe_text(item, 500) for item in _truncate_list(material.get("validation_feedback"), 3)],
            "previous_output_included": "previous_output" in material,
            "system_prompt_sha256": hashlib.sha256(system.encode("utf-8")).hexdigest() if system else "",
            "system_prompt_chars": len(system),
            "latest_prompt_loaded": bool(
                stage
                and self.prompt_texts.get(stage)
                and self.prompt_texts["01"]
                and self.prompt_texts[stage].rstrip() in system
                and self.prompt_texts["01"].rstrip() in system
            )
            if stage in self.prompt_texts and "01" in self.prompt_texts
            else False,
        }
        return base

    def _emit_progress(self, record: dict[str, Any]) -> None:
        if self.progress is None:
            return
        self.progress(
            f"[call {record['seq']}] {record['mode']} {record['operation_key']} "
            f"stage={record.get('stage')} version={record.get('plan_version')} "
            f"feedback={record.get('feedback_count')} previous={record.get('previous_output_included')} "
            f"duration_ms={record.get('duration_ms')} tokens={record.get('tokens_in')}/{record.get('tokens_out')}"
            + (f" error={record.get('error')}" if record.get("error") else "")
        )

    async def complete(self, slot: str, messages: list[dict[str, Any]], *, schema=None, tools=None, **kwargs):
        operation = str(kwargs.get("discussion_operation") or "")
        material = _parse_material(messages)
        base = self._base_record(
            slot=slot,
            messages=messages,
            material=material,
            operation=operation,
            kwargs=kwargs,
        )
        key = base["operation_key"]
        queue = self._controlled.get(key)
        if queue:
            payload = queue.pop(0)
            self._consumed_controlled[key] = self._consumed_controlled.get(key, 0) + 1
            base.update(
                {
                    "mode": "controlled",
                    "model": "controlled-stage-fixture",
                    "model_matches_expected": False,
                    "tokens_in": 0,
                    "tokens_out": 0,
                    "usage_known": True,
                    "finish_reason": "stop",
                    "duration_ms": 0,
                }
            )
            self.records.append(base)
            self._emit_progress(base)
            return LLMResult(
                text=json.dumps(payload, ensure_ascii=False),
                parsed=copy.deepcopy(payload),
                tokens_in=0,
                tokens_out=0,
                usage_known=True,
                model="controlled-stage-fixture",
                finish_reason="stop",
            )
        started = time.perf_counter()
        try:
            result = await self.live.complete(slot, messages, schema=schema, tools=tools, **kwargs)
        except Exception as exc:
            duration_ms = int((time.perf_counter() - started) * 1000)
            base.update(
                {
                    "mode": "live",
                    "model": str(kwargs.get("model") or ""),
                    "model_matches_expected": False,
                    "tokens_in": 0,
                    "tokens_out": 0,
                    "usage_known": False,
                    "finish_reason": "",
                    "duration_ms": duration_ms,
                    "error": f"{type(exc).__name__}: {str(exc)[:300]}",
                }
            )
            self.records.append(base)
            self._emit_progress(base)
            raise
        duration_ms = int((time.perf_counter() - started) * 1000)
        actual_model = str(getattr(result, "model", "") or kwargs.get("model") or "")
        base.update(
            {
                "mode": "live",
                "model": actual_model,
                "model_matches_expected": actual_model == self.expected_model,
                "tokens_in": int(getattr(result, "tokens_in", 0) or 0),
                "tokens_out": int(getattr(result, "tokens_out", 0) or 0),
                "usage_known": bool(getattr(result, "usage_known", True)),
                "finish_reason": str(getattr(result, "finish_reason", "") or ""),
                "duration_ms": duration_ms,
            }
        )
        self.records.append(base)
        self._emit_progress(base)
        return result


# ---------------------------------------------------------------------------
# Compact report builders


def _summarize_task(task: Any) -> dict[str, Any]:
    if not isinstance(task, dict):
        return {}
    acceptance = []
    for item in task.get("acceptance") or []:
        if isinstance(item, dict):
            acceptance.append(
                {
                    "cmd": item.get("cmd"),
                    "pass_criteria": _safe_text(item.get("pass_criteria"), 600),
                    "from_criterion": item.get("from_criterion"),
                }
            )
    return {
        "code": task.get("code"),
        "title": task.get("title"),
        "parent": task.get("parent"),
        "kind": task.get("kind"),
        "module": task.get("module"),
        "sources": item_list(task.get("sources")),
        "description": _safe_text(task.get("description"), 1200),
        "done": _safe_text(task.get("done"), 1200) if task.get("done") is not None else None,
        "inputs": item_list(task.get("inputs")),
        "write_set": item_list(task.get("write_set")),
        "outputs": item_list(task.get("outputs")),
        "depends_on": item_list(task.get("depends_on")),
        "points": task.get("points"),
        "priority": task.get("priority"),
        "role": task.get("role"),
        "acceptance": acceptance,
    }


def item_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list) else []


def _summarize_stage_output(code: str, output: Any) -> dict[str, Any]:
    if not isinstance(output, dict):
        return {}
    if code == "02":
        return {
            "status": output.get("status"),
            "goal": _safe_text(output.get("goal"), 500),
            "journey_count": len(output.get("journeys") or []),
            "coverage": [
                {
                    "acceptance_index": row.get("acceptance_index"),
                    "requirement_code": row.get("requirement_code"),
                    "observation": _safe_text(row.get("observation"), 400),
                    "module": row.get("module"),
                    "interface": row.get("interface"),
                    "verification": _safe_text(row.get("verification"), 300),
                    "gap_reason": row.get("gap_reason"),
                }
                for row in output.get("coverage") or []
                if isinstance(row, dict)
            ],
            "unknowns": [_safe_text(item, 400) for item in output.get("unknowns") or []],
            "exclusions": output.get("exclusions") or [],
            "blockers": output.get("blockers") or [],
        }
    if code == "03":
        baseline = output.get("baseline") if isinstance(output.get("baseline"), dict) else {}
        return {
            "status": output.get("status"),
            "baseline": {
                "project_state": baseline.get("project_state"),
                "notes": _safe_text(baseline.get("notes"), 600),
                "items": [
                    {
                        "item": _safe_text(row.get("item"), 300),
                        "category": row.get("category"),
                        "evidence": _safe_text(row.get("evidence"), 500),
                        "disposition": row.get("disposition"),
                    }
                    for row in baseline.get("items") or []
                    if isinstance(row, dict)
                ],
            },
            "first_journey": output.get("first_journey"),
            "contracts": [
                {
                    "interface_code": row.get("interface_code"),
                    "provider_module": row.get("provider_module"),
                    "consumer_modules": row.get("consumer_modules"),
                    "start_condition": row.get("start_condition"),
                    "integration_evidence": _safe_text(row.get("integration_evidence"), 400),
                }
                for row in output.get("contracts") or []
                if isinstance(row, dict)
            ],
            "shared_resources": output.get("shared_resources") or [],
            "dependencies": output.get("dependencies") or [],
            "risks": [
                {
                    "risk": _safe_text(row.get("risk"), 300),
                    "trigger": _safe_text(row.get("trigger"), 300),
                    "earliest_verification": _safe_text(row.get("earliest_verification"), 300),
                    "failure_handling": _safe_text(row.get("failure_handling"), 300),
                }
                for row in output.get("risks") or []
                if isinstance(row, dict)
            ],
            "verification": [
                {
                    "acceptance_index": row.get("acceptance_index"),
                    "evidence_kind": row.get("evidence_kind"),
                    "expected_result": _safe_text(row.get("expected_result"), 300),
                    "error_detection": _safe_text(row.get("error_detection"), 300),
                    "preserved_behaviors": _truncate_list(row.get("preserved_behaviors"), 10),
                }
                for row in output.get("verification") or []
                if isinstance(row, dict)
            ],
            "blockers": output.get("blockers") or [],
        }
    if code == "04A":
        return _summarize_stage_output("04", output)
    if code == "04B":
        return {
            "status": output.get("status"),
            "blockers": output.get("blockers") or [],
            "artifacts": [
                {
                    "artifact_id": row.get("artifact_id"),
                    "kind": row.get("kind"),
                    "ref": row.get("ref"),
                    "provider_package": row.get("provider_package"),
                    "consumer_packages": item_list(row.get("consumer_packages")),
                    "purpose": _safe_text(row.get("purpose"), 400),
                    "acceptance_indexes": item_list(row.get("acceptance_indexes")),
                    "evidence": _safe_text(row.get("evidence"), 400),
                }
                for row in output.get("artifacts") or []
                if isinstance(row, dict)
            ],
        }
    if code == "04":
        return {
            "status": output.get("status"),
            "blockers": output.get("blockers") or [],
            "work_packages": [
                {"code": row.get("code"), "title": row.get("title"), "module": row.get("module"), "summary": _safe_text(row.get("summary"), 500), "sources": item_list(row.get("sources"))}
                for row in output.get("work_packages") or []
                if isinstance(row, dict)
            ],
            "assignments": [
                {
                    "package_code": row.get("package_code"),
                    "scope": _safe_text(row.get("scope"), 500),
                    "exclusions": item_list(row.get("exclusions")),
                    "acceptance_indexes": item_list(row.get("acceptance_indexes")),
                    "collaborators": item_list(row.get("collaborators")),
                    "deliverables": item_list(row.get("deliverables")),
                    "dependencies": item_list(row.get("dependencies")),
                    "write_ownership": item_list(row.get("write_ownership")),
                    "completion_criteria": item_list(row.get("completion_criteria")),
                    "complexity": row.get("complexity"),
                    "complexity_reason": _safe_text(row.get("complexity_reason"), 300),
                    "implementation_owner": row.get("implementation_owner"),
                    "verification_owner": row.get("verification_owner"),
                    "integration_owner": row.get("integration_owner"),
                }
                for row in output.get("assignments") or []
                if isinstance(row, dict)
            ],
        }
    if code == "08":
        return {
            "base_version": output.get("base_version"),
            "status": output.get("status"),
            "resolutions": output.get("resolutions") or [],
            "changes": output.get("changes") or [],
            "rechecks": output.get("rechecks") or [],
            "blockers": output.get("blockers") or [],
        }
    return {"status": output.get("status")}


def _summarize_stage(code: str, record: Any) -> dict[str, Any]:
    if not isinstance(record, dict):
        return {}
    summary: dict[str, Any] = {
        "status": record.get("status"),
        "attempts": record.get("attempts"),
        "retries": record.get("retries"),
        "format_retries": record.get("format_retries"),
        "validation_retries": record.get("validation_retries"),
        "duration_ms": record.get("duration_ms"),
        "usage": record.get("usage"),
        "errors": record.get("errors") or [],
        "failed_reason": record.get("failed_reason") or "",
        "repeat_detected": record.get("repeat_detected"),
        "input_version": record.get("input_version"),
        "input_digest": record.get("input_digest"),
        "diagnostics": record.get("diagnostics") or [],
    }
    if code in {"02", "03", "04", "04A", "04B", "08"}:
        summary["output"] = _summarize_stage_output(code, record.get("output"))
    return summary


def _summarize_package(code: str, record: Any) -> dict[str, Any]:
    if not isinstance(record, dict):
        return {}
    package_output = record.get("output") if isinstance(record.get("output"), dict) else {}
    return {
        "package_code": code,
        "status": record.get("status"),
        "plan_version": record.get("plan_version"),
        "attempts": record.get("attempts"),
        "retries": record.get("retries"),
        "format_retries": record.get("format_retries"),
        "validation_retries": record.get("validation_retries"),
        "duration_ms": record.get("duration_ms"),
        "usage": record.get("usage"),
        "errors": record.get("errors") or [],
        "failed_reason": record.get("failed_reason") or "",
        "reused": bool(record.get("reused")),
        "reused_from_version": record.get("reused_from_version"),
        "input_digest": record.get("input_digest"),
        "output_digest": hash_artifact(package_output) if package_output else "",
        "repeat_detected": record.get("repeat_detected"),
        "diagnostics": record.get("diagnostics") or [],
        "tasks": [_summarize_task(task) for task in package_output.get("tasks") or []],
        "depends_on_packages": package_output.get("depends_on_packages") or [],
        "handoffs": package_output.get("handoffs") or [],
    }


def _summarize_review(role: str, record: Any) -> dict[str, Any]:
    if not isinstance(record, dict):
        return {}
    if role == "combined":
        return {
            "plan_version": record.get("plan_version"),
            "verdict": record.get("verdict"),
            "product_verdict": record.get("product_verdict"),
            "technical_verdict": record.get("technical_verdict"),
            "completed": record.get("completed"),
        }
    output = record.get("output") if isinstance(record.get("output"), dict) else {}
    return {
        "role": role,
        "status": record.get("status"),
        "plan_version": record.get("plan_version"),
        "input_digest": record.get("input_digest"),
        "attempts": record.get("attempts"),
        "retries": record.get("retries"),
        "format_retries": record.get("format_retries"),
        "validation_retries": record.get("validation_retries"),
        "duration_ms": record.get("duration_ms"),
        "usage": record.get("usage"),
        "failed_reason": record.get("failed_reason") or "",
        "errors": record.get("errors") or [],
        "diagnostics": record.get("diagnostics") or [],
        "verdict": output.get("verdict"),
        "output_plan_version": output.get("plan_version"),
        "coverage": output.get("coverage") or [],
        "findings": output.get("findings") or [],
    }


def _summarize_program_validation(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {"ok": None, "errors": [], "findings": [], "warnings": []}
    return {
        "ok": value.get("ok"),
        "errors": value.get("errors") or [],
        "findings": value.get("findings") or [],
        "warnings": value.get("warnings") or [],
    }


def _summarize_repair_record(record: Any) -> dict[str, Any]:
    if not isinstance(record, dict) or not record:
        return {}
    result = record.get("result") if isinstance(record.get("result"), dict) else record
    if not isinstance(result, dict):
        return {}
    output = result.get("output") if isinstance(result.get("output"), dict) else {}
    if not output and isinstance(record.get("output"), dict):
        output = record.get("output") or {}
    return {
        "base_version": record.get("plan_version") or result.get("plan_version"),
        "round": record.get("round"),
        "targeted_packages": record.get("targeted_packages") or result.get("targeted_packages") or [],
        "restart_stage": record.get("restart_stage") or result.get("restart_stage") or output.get("restart_stage"),
        "earliest_step": record.get("earliest_step") or result.get("earliest_step"),
        "revalidate": record.get("revalidate") or result.get("revalidate") or [],
        "actual_changes": record.get("actual_changes") or result.get("actual_changes") or [],
        "targets": record.get("targets") or result.get("targets") or [],
        "generation_packages": record.get("generation_packages") or result.get("generation_packages") or [],
        "patch_packages": record.get("patch_packages") or result.get("patch_packages") or [],
        "evidence_only": bool(record.get("evidence_only") or result.get("evidence_only")),
        "status": result.get("status"),
        "attempts": result.get("attempts"),
        "retries": result.get("retries"),
        "format_retries": result.get("format_retries"),
        "validation_retries": result.get("validation_retries"),
        "duration_ms": result.get("duration_ms"),
        "usage": result.get("usage"),
        "errors": result.get("errors") or [],
        "failed_reason": result.get("failed_reason") or "",
        "diagnostics": result.get("diagnostics") or [],
        "output": {
            "base_version": output.get("base_version"),
            "status": output.get("status"),
            "restart_stage": output.get("restart_stage"),
            "affected_packages": output.get("affected_packages") or [],
            "resolutions": output.get("resolutions") or [],
            "changes": output.get("changes") or [],
            "rechecks": output.get("rechecks") or [],
            "blockers": output.get("blockers") or [],
        },
    }


def _summarize_graph(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    tasks = []
    for task in value.get("tasks") or []:
        if not isinstance(task, dict):
            continue
        summary = _summarize_task(task)
        summary["global_code"] = task.get("code")
        tasks.append(summary)
    return {
        "task_count": len(tasks),
        "total_points": sum(int(task.get("points") or 0) for task in tasks),
        "work_packages": value.get("work_packages") or [],
        "tasks": tasks,
        "capacity": value.get("capacity"),
    }


def _summarize_version(key: str, version: Any, state: dict[str, Any], is_current: bool) -> dict[str, Any]:
    version = version if isinstance(version, dict) else {}
    stages = version.get("stages") if isinstance(version.get("stages"), dict) else {}
    packages = version.get("packages") if isinstance(version.get("packages"), dict) else {}
    reviews = version.get("reviews") if isinstance(version.get("reviews"), dict) else {}
    program_validation = version.get("program_validation")
    blockers = version.get("blockers")
    repair = version.get("repair")
    task_graph = version.get("task_graph")
    if is_current:
        if state.get("stages"):
            stages = state.get("stages") or {}
        if state.get("packages"):
            packages = state.get("packages") or {}
        if state.get("reviews"):
            reviews = state.get("reviews") or {}
        program_validation = state.get("program_validation")
        blockers = state.get("blockers")
        repair = state.get("repair") or repair
        task_graph = state.get("task_graph") or task_graph
    stage_rows = {code: _summarize_stage(code, record) for code, record in stages.items()}
    package_rows = {code: _summarize_package(code, record) for code, record in packages.items()}
    review_rows = {role: _summarize_review(role, record) for role, record in reviews.items()}
    graph_summary = _summarize_graph(task_graph)
    repair_summary = _summarize_repair_record(repair)
    stage08_output = (stage_rows.get("08") or {}).get("output")
    if stage08_output:
        repair_summary["repair_output"] = stage08_output
    task_annotations = version.get("task_annotations") or (state.get("task_annotations") if is_current else {}) or {}
    package_digests = {
        code: hash_artifact(record.get("output") if isinstance(record, dict) and record.get("output") else record)
        for code, record in packages.items()
        if isinstance(record, dict)
    }
    return {
        "plan_version": (version.get("plan_version") or int(key)) if str(key).isdigit() else key,
        "status": version.get("status") or (state.get("status") if is_current else ""),
        "restart_stage": version.get("restart_stage"),
        "reused_stages": version.get("reused_stages") or [],
        "reused_packages": version.get("reused_packages") or [],
        "acceptance_index": version.get("acceptance_index") or [],
        "stages": stage_rows,
        "packages": package_rows,
        "package_digests": package_digests,
        "task_annotations": task_annotations,
        "work_packages": version.get("work_packages") or [],
        "assignments": version.get("assignments") or [],
        "handoffs": version.get("handoffs") or [],
        "task_mapping": version.get("task_mapping") or {},
        "cross_package_dependencies": version.get("cross_package_dependencies") or [],
        "program_validation": _summarize_program_validation(program_validation),
        "reviews": review_rows,
        "repair": repair_summary,
        "repair_diff": version.get("repair_diff") or {},
        "task_graph_summary": graph_summary,
        "blockers": blockers or [],
    }


def _collect_unique_execution_records(versions: list[dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
    seen: set[tuple[Any, ...]] = set()
    records: list[tuple[str, dict[str, Any]]] = []
    for version in versions:
        if not isinstance(version, dict):
            continue
        for code, record in (version.get("stages") or {}).items():
            if not isinstance(record, dict):
                continue
            key = ("stage", code, record.get("input_digest"), record.get("finished_at"), record.get("attempts"))
            if key in seen:
                continue
            seen.add(key)
            records.append((f"stage:{code}", record))
        for code, record in (version.get("packages") or {}).items():
            if not isinstance(record, dict) or record.get("reused"):
                continue
            key = (
                "package",
                code,
                record.get("input_digest"),
                record.get("finished_at"),
                record.get("attempts"),
                record.get("plan_version"),
            )
            if key in seen:
                continue
            seen.add(key)
            records.append((f"package:{code}", record))
        for role, record in (version.get("reviews") or {}).items():
            if role == "combined" or not isinstance(record, dict):
                continue
            key = (
                "review",
                role,
                record.get("plan_version"),
                record.get("input_digest"),
                record.get("finished_at"),
                record.get("attempts"),
            )
            if key in seen:
                continue
            seen.add(key)
            records.append((f"review:{role}", record))
        repair = version.get("repair")
        if isinstance(repair, dict):
            result = repair.get("result") if isinstance(repair.get("result"), dict) else {}
            if result:
                base = repair.get("plan_version") or result.get("plan_version")
                key = ("repair", base, result.get("input_digest"), result.get("finished_at"), result.get("attempts"))
                if key not in seen:
                    seen.add(key)
                    records.append((f"repair:{base}", {"record": result, "targeted_packages": repair.get("targeted_packages"), "restart_stage": repair.get("restart_stage")}))
    return records


def _diagnostic_totals(records: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    totals = {
        "execution_records": len(records),
        "attempts": 0,
        "retries": 0,
        "format_failures": 0,
        "validation_failures": 0,
        "diagnostic_rows": 0,
        "validation_results": {},
        "repeated_error_attempts": 0,
    }
    for kind, record in records:
        if kind.startswith("repair:"):
            record = record.get("record") or {}
        totals["attempts"] += int(record.get("attempts") or 0)
        totals["retries"] += int(record.get("retries") or 0)
        totals["format_failures"] += int(record.get("format_retries") or 0)
        totals["validation_failures"] += int(record.get("validation_retries") or 0)
        diagnostics = record.get("diagnostics") or []
        if isinstance(diagnostics, list):
            totals["diagnostic_rows"] += len(diagnostics)
            for row in diagnostics:
                if not isinstance(row, dict):
                    continue
                result = str(row.get("validation_result") or "")
                if result:
                    totals["validation_results"][result] = totals["validation_results"].get(result, 0) + 1
                if row.get("repeated_error"):
                    totals["repeated_error_attempts"] += 1
    return totals


def _texts_contains(texts: list[str], *keywords: str) -> bool:
    blob = " ".join(texts).lower()
    return any(keyword.lower() in blob for keyword in keywords)


def _all_finding_texts(version: dict[str, Any], role: str | None = None) -> list[str]:
    rows = []
    reviews = version.get("reviews") or {}
    for key, record in reviews.items():
        if key == "combined" or not isinstance(record, dict):
            continue
        if role and key != role:
            continue
        output = record.get("output") if isinstance(record.get("output"), dict) else {}
        findings = record.get("findings") if isinstance(record.get("findings"), list) else output.get("findings") or []
        for finding in findings:
            if isinstance(finding, dict):
                rows.extend(str(finding.get(field) or "") for field in ("source", "task_location", "counterexample", "impact", "minimal_fix", "failure_condition", "recheck"))
    return rows


def _generation_package(record: dict[str, Any]) -> str:
    key = str(record.get("operation_key") or "")
    if ":" in key:
        return key.split(":", 1)[1]
    return str(record.get("package_code") or "")


def _c05_v21_round_checks(
    versions: list[dict[str, Any]],
    records: list[dict[str, Any]],
    *,
    allow_evidence_only: bool = False,
) -> list[dict[str, Any]]:
    """Score every repair round. A PATCH on W2 counts as W2 being repaired."""
    checks: list[dict[str, Any]] = []
    repair_rounds = [version.get("repair") or {} for version in versions if isinstance(version.get("repair"), dict) and version.get("repair")]
    if not repair_rounds:
        checks.append({"name": "repair_rounds_present", "ok": False, "detail": "no repair round recorded"})
    for index, repair in enumerate(repair_rounds, start=1):
        targeted = list(repair.get("targeted_packages") or [])
        evidence_only = bool(repair.get("evidence_only"))
        ok = targeted == ["W2"] or (allow_evidence_only and evidence_only and targeted == [])
        checks.append(
            {
                "name": f"round_{index}_targeted_packages_only_w2",
                "ok": ok,
                "detail": f"targeted={targeted} evidence_only={evidence_only}",
            }
        )
    live_other = [
        record
        for record in records
        if record.get("mode") == "live" and _generation_package(record) in {"W1", "W3"}
        and str(record.get("operation_key") or "").split(":", 1)[0] in {"tasks", "intents", "bindings", "acceptance", "patch"}
    ]
    by_version: dict[str, int] = {}
    for record in live_other:
        by_version[str(record.get("plan_version") or "")] = by_version.get(str(record.get("plan_version") or ""), 0) + 1
    checks.append(
        {
            "name": "w1_w3_live_generation_zero_every_round",
            "ok": not live_other,
            "detail": f"live_by_version={by_version}",
        }
    )
    patch_w2 = [record for record in records if record.get("operation_key") == "patch:W2"]
    regenerated_w2 = [
        record
        for record in records
        if record.get("mode") == "live" and _generation_package(record) == "W2"
        and str(record.get("operation_key") or "").split(":", 1)[0] in {"tasks", "intents", "bindings", "acceptance"}
    ]
    evidence_only_round = any(bool(repaired.get("evidence_only")) for repaired in repair_rounds)
    live_v2_reviews = {
        str(review.get("operation_key") or "")
        for review in records
        if review.get("mode") == "live" and int(review.get("plan_version") or 1) >= 2
        and str(review.get("operation_key") or "") in {"product_review", "technical_review"}
    }
    checks.append(
        {
            "name": "w2_repaired_by_patch_or_regeneration",
            "ok": bool(patch_w2 or regenerated_w2 or (allow_evidence_only and evidence_only_round and live_v2_reviews)),
            "detail": f"patch_w2={len(patch_w2)} regenerated_w2={len(regenerated_w2)} evidence_only={evidence_only_round} live_v2_reviews={sorted(live_v2_reviews)}",
        }
    )
    return checks


def _operation_aliases(record: dict[str, Any]) -> set[str]:
    """Normalize operation names so forbid_operations entries match human labels."""
    aliases: set[str] = set()
    for field in ("operation", "operation_key"):
        raw = str(record.get(field) or "").strip()
        if not raw:
            continue
        value = raw.lower().replace("planning_v2_", "")
        aliases.add(value)
        if value in {"08_repair", "08", "repair"}:
            aliases.add("repair")
        if value in {"06_product", "06", "product_review"}:
            aliases.add("product_review")
        if value in {"07_technical", "07", "technical_review"}:
            aliases.add("technical_review")
        if value.startswith("patch:"):
            aliases.add("patch:" + value.split(":", 1)[1].upper())
            aliases.add("patch:" + value.split(":", 1)[1].lower())
    return aliases


def _c05_variant_checks(
    name: str,
    scenario: dict[str, Any],
    versions: list[dict[str, Any]],
    current: dict[str, Any],
    provider_records: list[dict[str, Any]],
) -> list[tuple[str, bool, str]]:
    """Variant-specific, deterministic assertions for C05-A..E."""
    checks: list[tuple[str, bool, str]] = []
    version1 = next((version for version in versions if str(version.get("plan_version")) == "1"), versions[0] if versions else {})
    v1_digests = version1.get("package_digests") or {}
    current_digests = current.get("package_digests") or {}
    repair_records = [version.get("repair") or {} for version in versions if version.get("repair")]
    latest_repair = repair_records[-1] if repair_records else {}
    repair_output = latest_repair.get("repair_output")
    if not isinstance(repair_output, dict):
        repair_output = latest_repair.get("output") if isinstance(latest_repair.get("output"), dict) else {}
    packages = current.get("packages") or {}
    w2_package = packages.get("W2") or {}
    w2_tasks = w2_package.get("tasks") or []
    w2_acceptance = " ".join(
        str(item.get("pass_criteria") or "")
        for task in w2_tasks
        for item in (task.get("acceptance") or [])
    )
    w2_annotations = (current.get("task_annotations") or {}).get("W2-01") or {}
    w2_description = " ".join(str(task.get("description") or "") for task in w2_tasks)
    w2_done = str(w2_annotations.get("done") or " ".join(str(task.get("done") or "") for task in w2_tasks))
    live_v2_reviews = {
        str(record.get("operation_key") or "")
        for record in provider_records
        if record.get("mode") == "live" and int(record.get("plan_version") or 1) >= 2
        and str(record.get("operation_key") or "") in {"product_review", "technical_review"}
    }
    checks.append(
        (
            "live_v2_dual_reviews_rerun",
            {"product_review", "technical_review"}.issubset(live_v2_reviews),
            f"live_v2_reviews={sorted(live_v2_reviews)}",
        )
    )
    if name == "C05-D":
        evidence_only = bool(latest_repair.get("evidence_only"))
        resolutions = repair_output.get("resolutions") or []
        rechecks = repair_output.get("rechecks") or []
        resolution_ids = [str(item.get("opinion_id") or "") for item in resolutions if isinstance(item, dict)]
        recheck_ids = [str(item.get("opinion_id") or "") for item in rechecks if isinstance(item, dict)]
        checks.append(
            (
                "itemized_resolutions_and_rechecks",
                bool(resolutions) and bool(rechecks) and resolution_ids == recheck_ids,
                f"resolutions={resolution_ids} rechecks={recheck_ids}",
            )
        )
        blob = json.dumps({"resolutions": resolutions, "rechecks": rechecks}, ensure_ascii=False)
        checks.append(
            (
                "evidence_mentions_page_and_storage_owners",
                _texts_contains([blob], "W3", "页面", "page", "test_app_smoke") and _texts_contains([blob], "W2", "持久化", "存储", "storage", "test_record"),
                _safe_text(blob, 700),
            )
        )
        checks.append(
            (
                "w2_keeps_storage_test_responsibility",
                all("src/app.py" not in (task.get("write_set") or []) for task in w2_tasks),
                f"W2_write_sets={[task.get('write_set') for task in w2_tasks]}",
            )
        )
        checks.append(
            (
                "w1_w3_digests_unchanged",
                bool(v1_digests) and all(v1_digests.get(code) == current_digests.get(code) for code in ("W1", "W3")),
                f"v1={ {code: v1_digests.get(code) for code in ('W1','W3')} } current={ {code: current_digests.get(code) for code in ('W1','W3')} }",
            )
        )
        if evidence_only:
            checks.append(
                (
                    "evidence_only_not_auto_passed",
                    not latest_repair.get("patch_packages") and bool(live_v2_reviews),
                    f"patch_packages={latest_repair.get('patch_packages')} live_v2_reviews={sorted(live_v2_reviews)}",
                )
            )
        return checks

    expected_fields = scenario.get("expected_repair_fields") or {}
    actual_fields: dict[str, set[str]] = {}
    for target in latest_repair.get("targets") or []:
        if not isinstance(target, dict):
            continue
        substage = str(target.get("substage") or "")
        actual_fields.setdefault(substage, set()).update(str(field) for field in target.get("fields") or [])
    for substage, fields in expected_fields.items():
        expected = {str(field) for field in fields}
        checks.append(
            (
                f"repair_fields_{substage}",
                expected.issubset(actual_fields.get(substage, set())),
                f"expected={sorted(expected)} actual={sorted(actual_fields.get(substage, set()))} all={ {k: sorted(v) for k, v in actual_fields.items()} }",
            )
        )
    if name == "C05-A":
        checks.append(
            (
                "only_05C_targeted",
                set(actual_fields) == {"05C"} and actual_fields.get("05C") == {"acceptance"},
                f"actual={ {k: sorted(v) for k, v in actual_fields.items()} }",
            )
        )
    elif name == "C05-C":
        checks.append(
            (
                "done_corrected_with_description",
                {"description", "done"}.issubset(actual_fields.get("05A", set())),
                f"05A_fields={sorted(actual_fields.get('05A', set()))}",
            )
        )
    checks.append(
        (
            "final_w2_acceptance_requires_reopen",
            _texts_contains([w2_acceptance], "重新打开", "重新读取", "再次打开", "reopen", "重读"),
            _safe_text(w2_acceptance, 500),
        )
    )
    if name in {"C05-B", "C05-C"}:
        checks.append(
            (
                "final_w2_description_requires_reopen",
                _texts_contains([w2_description], "重新打开", "重新读取", "再次打开", "reopen", "重读"),
                _safe_text(w2_description, 500),
            )
        )
    if name == "C05-C":
        checks.append(
            (
                "final_w2_done_requires_reopen",
                _texts_contains([w2_done], "重新打开", "重新读取", "再次打开", "reopen", "重读"),
                _safe_text(w2_done, 500),
            )
        )
    checks.append(
        (
            "w1_w3_digests_unchanged",
            bool(v1_digests) and all(v1_digests.get(code) == current_digests.get(code) for code in ("W1", "W3")),
            f"v1={ {code: v1_digests.get(code) for code in ('W1','W3')} } current={ {code: current_digests.get(code) for code in ('W1','W3')} }",
        )
    )
    checks.append(
        (
            "w2_digest_changed",
            bool(v1_digests) and v1_digests.get("W2") != current_digests.get("W2"),
            f"v1={v1_digests.get('W2')} current={current_digests.get('W2')}",
        )
    )
    return checks


class _TaskDispatchObserver:
    """Observe task.state_changed events without touching the scheduler."""

    def __init__(self, run: Any) -> None:
        self.run = run
        self.count = 0
        self._run_id = str(run.id)
        self._queue = BUS.subscribe(self._run_id)
        self._closed = False
        try:
            for event in getattr(run, "events", None) or []:
                if self._is_dispatch_event(event):
                    self.count += 1
        except Exception:
            self.close()
            raise

    @staticmethod
    def _is_dispatch_event(event: Any) -> bool:
        if isinstance(event, dict):
            kind = event.get("kind")
            payload = event.get("payload")
        else:
            kind = getattr(event, "kind", None)
            payload = getattr(event, "payload_json", None)
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except Exception:
                    payload = {}
        return (
            kind == "task.state_changed"
            and isinstance(payload, dict)
            and str(payload.get("to") or "") == "running"
        )

    def poll(self) -> int:
        if self._closed:
            raise RuntimeError("task dispatch observer is closed")
        while True:
            try:
                event = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if self._is_dispatch_event(event):
                self.count += 1
        return self.count

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        BUS.unsubscribe(self._run_id, self._queue)


def _attach_task_dispatch_observer(run: Any) -> _TaskDispatchObserver | None:
    try:
        return _TaskDispatchObserver(run)
    except Exception:
        return None


def _valid_index_id(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _extract_index_ids(rows: Any, field: str) -> list[str] | None:
    if not isinstance(rows, list) or not rows:
        return None
    ids: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            return None
        value = row.get(field)
        if not _valid_index_id(value):
            return None
        ids.append(value)
    return ids


def _raw_product_review_coverage(run: Any, current: dict[str, Any]) -> list[Any]:
    artifacts = getattr(run, "artifacts", None)
    state = artifacts.get("planning_v2") if isinstance(artifacts, dict) else None
    if not isinstance(state, dict):
        return []
    raw_versions = state.get("versions") if isinstance(state.get("versions"), dict) else {}
    current_version = current.get("plan_version") if isinstance(current, dict) else None
    key = str(current_version) if current_version is not None else str(state.get("current_plan_version") or 1)
    raw_version = raw_versions.get(key) if isinstance(raw_versions, dict) else None
    if not isinstance(raw_version, dict):
        raw_version = {}
    raw_reviews = raw_version.get("reviews") if isinstance(raw_version.get("reviews"), dict) else {}
    if not raw_reviews and isinstance(state.get("reviews"), dict):
        raw_reviews = state.get("reviews") or {}
    product = raw_reviews.get("product") if isinstance(raw_reviews, dict) else None
    output = product.get("output") if isinstance(product, dict) and isinstance(product.get("output"), dict) else {}
    rows = output.get("coverage") if isinstance(output, dict) else None
    return rows if isinstance(rows, list) else []


def _product_coverage_rows(current: dict[str, Any], run: Any) -> list[Any]:
    reviews = current.get("reviews") if isinstance(current, dict) and isinstance(current.get("reviews"), dict) else {}
    product = reviews.get("product") if isinstance(reviews, dict) and isinstance(reviews.get("product"), dict) else {}
    if "coverage" not in product:
        return _raw_product_review_coverage(run, current)
    coverage = product.get("coverage")
    if not isinstance(coverage, list):
        return _raw_product_review_coverage(run, current)
    if not coverage:
        return []
    if all(isinstance(row, dict) for row in coverage):
        values = [row.get("acceptance_index") for row in coverage]
        if all(_valid_index_id(value) for value in values):
            return coverage
        if all(not _valid_index_id(value) for value in values):
            return _raw_product_review_coverage(run, current)
    return []


def _planning_observations(
    run: Any,
    current: dict[str, Any],
    acceptance_index: list[dict[str, Any]],
    dispatch_count: int | None,
) -> dict[str, Any]:
    tasks = getattr(run, "tasks", None)
    materialized_count = len(tasks) if isinstance(tasks, dict) else 0
    observed_dispatches = (
        dispatch_count
        if isinstance(dispatch_count, int) and not isinstance(dispatch_count, bool) and dispatch_count >= 0
        else None
    )
    expected_ids = _extract_index_ids(acceptance_index, "index")
    coverage_rows = _product_coverage_rows(current, run)
    coverage_ids = _extract_index_ids(coverage_rows, "acceptance_index")
    coverage_ids_exact = bool(
        expected_ids
        and coverage_ids is not None
        and len(expected_ids) == len(set(expected_ids))
        and len(coverage_ids) == len(expected_ids)
        and len(coverage_ids) == len(set(coverage_ids))
        and set(coverage_ids) == set(expected_ids)
    )
    return {
        "materialized_count": materialized_count,
        "dispatch_count": observed_dispatches,
        "coverage_ids_exact": coverage_ids_exact,
    }


def _review_plan_versions(
    current: dict[str, Any],
    state: dict[str, Any],
    current_version: int,
    role: str,
) -> tuple[Any, Any]:
    reviews = current.get("reviews") if isinstance(current, dict) and isinstance(current.get("reviews"), dict) else {}
    review = reviews.get(role) if isinstance(reviews, dict) and isinstance(reviews.get(role), dict) else {}
    record_version = review.get("plan_version")
    output_version = review.get("output_plan_version")
    if record_version is None or output_version is None:
        raw_versions = state.get("versions") if isinstance(state.get("versions"), dict) else {}
        raw_version = raw_versions.get(str(current_version)) if isinstance(raw_versions, dict) else None
        raw_reviews = raw_version.get("reviews") if isinstance(raw_version, dict) and isinstance(raw_version.get("reviews"), dict) else {}
        raw_review = raw_reviews.get(role) if isinstance(raw_reviews, dict) and isinstance(raw_reviews.get(role), dict) else {}
        if not raw_review and isinstance(state.get("reviews"), dict):
            top_reviews = state.get("reviews")
            raw_review = top_reviews.get(role) if isinstance(top_reviews, dict) and isinstance(top_reviews.get(role), dict) else {}
        if record_version is None:
            record_version = raw_review.get("plan_version")
        if output_version is None:
            output = raw_review.get("output") if isinstance(raw_review.get("output"), dict) else {}
            output_version = output.get("plan_version")
    return record_version, output_version


def _version_matches(value: Any, expected: int) -> bool:
    if isinstance(value, bool) or value is None:
        return False
    try:
        return int(value) == expected
    except (TypeError, ValueError):
        return False


def _case_checks(
    scenario: dict[str, Any],
    state: dict[str, Any],
    versions: list[dict[str, Any]],
    gate_info: dict[str, Any],
    provider_records: list[dict[str, Any]],
    provider: _HybridProvider,
    state_summary: dict[str, Any],
    *,
    planning_protocol: str = "2",
    observations: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    expect = scenario.get("expect")
    status = str(state.get("status") or "")
    current_version = int(state.get("current_plan_version") or 1)
    final_version = state.get("final_plan_version")
    next_codes = {str(code) for code in (state.get("stages") or {}) if str(code) in {"05", "06", "07", "08"}}
    blockers = state.get("blockers") or []
    errors = state.get("errors") or []
    calls_by_key: dict[str, list[dict[str, Any]]] = {}
    for record in provider_records:
        calls_by_key.setdefault(str(record.get("operation_key") or ""), []).append(record)
    forbidden = {
        alias
        for item in (scenario.get("forbid_operations") or [])
        for alias in _operation_aliases({"operation": item})
    }
    forbidden_hits = [
        record
        for record in provider_records
        if _operation_aliases(record) & forbidden
    ]
    current = next((version for version in versions if str(version.get("plan_version")) == str(current_version)), versions[-1] if versions else {})
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    add("no_forbidden_model_operations", not forbidden_hits, f"forbidden={sorted(forbidden)} hits={[item.get('operation') for item in forbidden_hits]}")
    if expect == "pass":
        add("status_passed", status == "passed", f"status={status} stage={state.get('blocked_stage')}")
        add("final_version_matches_current", final_version == current_version, f"final={final_version} current={current_version}")
        add("plan_gate_pending", bool(gate_info.get("plan_gate_pending")), f"gate_kind={gate_info.get('gate_kind')} status={gate_info.get('gate_status')}")
        add("gate_validation_ok", bool(gate_info.get("gate_validation_ok")), str(gate_info.get("gate_validation_error") or ""))
        add("no_blockers_or_pending_decisions", not blockers and not (state.get("user_decisions") or []), f"blockers={len(blockers)} decisions={len(state.get('user_decisions') or [])}")
        reviews = current.get("reviews") or {}
        product = reviews.get("product") or {}
        technical = reviews.get("technical") or {}
        add("product_review_pass", product.get("status") == "completed" and product.get("verdict") == "pass", f"status={product.get('status')} verdict={product.get('verdict')}")
        add("technical_review_pass", technical.get("status") == "completed" and technical.get("verdict") == "pass", f"status={technical.get('status')} verdict={technical.get('verdict')}")
        coverage = product.get("coverage") or []
        acceptance = state.get("acceptance_index") or []
        add(
            "all_acceptance_covered_complete",
            len(coverage) == len(acceptance) and all(isinstance(row, dict) and row.get("status") == "完整" for row in coverage),
            f"coverage_rows={len(coverage)} acceptance={len(acceptance)} statuses={[row.get('status') if isinstance(row, dict) else None for row in coverage]}",
        )
        tech_coverage = technical.get("coverage") or []
        required_categories = {"关键依赖", "共享资源", "接口一致性", "验收可执行性", "集成与交付路径"}
        tech_by_category = {row.get("category"): row for row in tech_coverage if isinstance(row, dict)}
        add(
            "technical_five_categories_pass",
            required_categories.issubset(tech_by_category)
            and all(tech_by_category[category].get("conclusion") == "通过" for category in required_categories),
            f"categories={[row.get('category') for row in tech_coverage if isinstance(row, dict)]} conclusions={[row.get('conclusion') for row in tech_coverage if isinstance(row, dict)]}",
        )
        graph = current.get("task_graph_summary") or {}
        add("tasks_generated", int(graph.get("task_count") or 0) > 0, f"task_count={graph.get('task_count')} packages={len(current.get('packages') or {})}")
        if planning_protocol == "2.1":
            observed = observations if isinstance(observations, dict) else {}
            materialized_count = observed.get("materialized_count")
            dispatched_count = observed.get("dispatch_count")
            coverage_ids_exact = observed.get("coverage_ids_exact")
            add("coverage_ids_exact", coverage_ids_exact is True, f"coverage_ids_exact={coverage_ids_exact!r}")
            add(
                "no_materialized_tasks",
                isinstance(materialized_count, int) and not isinstance(materialized_count, bool) and materialized_count == 0,
                f"materialized_count={materialized_count!r}",
            )
            add(
                "no_dispatched_tasks",
                isinstance(dispatched_count, int) and not isinstance(dispatched_count, bool) and dispatched_count == 0,
                f"dispatch_count={dispatched_count!r}",
            )
            product_versions = _review_plan_versions(current, state, current_version, "product")
            technical_versions = _review_plan_versions(current, state, current_version, "technical")
            versions_match = all(
                _version_matches(value, current_version)
                for value in (*product_versions, *technical_versions)
            )
            add(
                "reviews_match_current_version",
                versions_match,
                f"current={current_version} product={product_versions} technical={technical_versions}",
            )
        if scenario.get("name") == "A03":
            manifest = state.get("manifest") or {}
            evidence_version = str(manifest.get("authorized_repo_evidence_version") or "")
            add("repository_authorized_evidence_used", bool(evidence_version) and evidence_version != "unknown:unauthorized", f"evidence_version={evidence_version}")
            stage3 = (current.get("stages") or {}).get("03", {}).get("output") or {}
            baseline = stage3.get("baseline") if isinstance(stage3.get("baseline"), dict) else {}
            items = baseline.get("items") or []
            add(
                "authorized_repo_baseline_not_unknown",
                baseline.get("project_state") == "已有" and bool(items),
                f"project_state={baseline.get('project_state')} items={len(items)}",
            )
            verification = stage3.get("verification") or []
            add("regression_verification_recorded", len(verification) >= 4, f"verification_rows={len(verification)}")
        if scenario.get("name") == "A04":
            add("nonblocking_unknowns_did_not_block", status == "passed", f"status={status}")
    elif expect == "block":
        add("blocked_not_failed", status in {"blocked", "needs_human"}, f"status={status} stage={state.get('blocked_stage')}")
        add("not_passed", status != "passed", f"status={status}")
        add("no_plan_gate", not gate_info.get("plan_gate_pending"), f"gate_kind={gate_info.get('gate_kind')}")
        add("blocker_or_decision_present", bool(blockers or state.get("user_decisions")), f"blockers={len(blockers)} decisions={len(state.get('user_decisions') or [])}")
        add("no_downstream_task_or_review_stage", not any(code in next_codes for code in ("06", "07", "08")) and not (state.get("task_graph") or {}).get("tasks"), f"later_stages={sorted(next_codes)}")
        add("no_repair_triggered", not calls_by_key.get("repair"), f"repair_calls={len(calls_by_key.get('repair') or [])}")
        blob = list(errors) + [json.dumps(item, ensure_ascii=False) for item in blockers + (state.get("user_decisions") or [])]
        if scenario.get("name") == "B01":
            codes = [str(item.get("code") or "") for item in blockers if isinstance(item, dict)]
            add("preflight_missing_design_support", "missing_design_support" in codes, f"blocker_codes={codes}")
            add("no_model_calls_needed", len(provider_records) == 0, f"provider_calls={len(provider_records)}")
        elif scenario.get("name") == "B02":
            add("conflict_identified", _texts_contains(blob, "冲突", "矛盾", "不一致") and _texts_contains(blob, "金额", "单位", "分", "元", "amount"), _safe_text(blob, 600))
        elif scenario.get("name") == "B03":
            add("data_risk_identified", _texts_contains(blob, "不可逆", "数据", "迁移", "备份", "回滚", "删除", "覆盖", "授权"), _safe_text(blob, 600))
        elif scenario.get("name") == "B04":
            add("permission_boundary_identified", _texts_contains(blob, "权限", "角色", "敏感", "手机", "地址", "脱敏", "导出", "边界"), _safe_text(blob, 600))
    elif expect == "repair":
        name = scenario.get("name")
        add("status_passed_after_repair", status == "passed", f"status={status} stage={state.get('blocked_stage')}")
        add("repair_round_used", int(state.get("repair_round") or 0) >= 1, f"repair_round={state.get('repair_round')}")
        add("new_plan_version", current_version >= 2, f"current_version={current_version} final={final_version}")
        add("final_version_matches_current", final_version == current_version, f"final={final_version} current={current_version}")
        add("plan_gate_pending", bool(gate_info.get("plan_gate_pending")), f"gate_kind={gate_info.get('gate_kind')} status={gate_info.get('gate_status')}")
        add("gate_validation_ok", bool(gate_info.get("gate_validation_ok")), str(gate_info.get("gate_validation_error") or ""))
        add("live_repair_call", len(calls_by_key.get("repair") or []) >= 1, f"repair_calls={len(calls_by_key.get('repair') or [])}")
        repair_records = [version.get("repair") or {} for version in versions if version.get("repair")]
        latest_repair = repair_records[-1] if repair_records else {}
        repair_output = latest_repair.get("output") if isinstance(latest_repair.get("output"), dict) else {}
        add(
            "final_program_validation_ok",
            bool((current.get("program_validation") or {}).get("ok")),
            f"errors={(current.get('program_validation') or {}).get('errors')}",
        )
        reviews = current.get("reviews") or {}
        product = reviews.get("product") or {}
        technical = reviews.get("technical") or {}
        add("final_dual_review_pass", product.get("verdict") == "pass" and technical.get("verdict") == "pass" and product.get("status") == "completed" and technical.get("status") == "completed", f"product={product.get('verdict')} technical={technical.get('verdict')}")
        version1 = next((version for version in versions if str(version.get("plan_version")) == "1"), versions[0] if versions else {})
        if name == "C01":
            v1_product = (version1.get("reviews") or {}).get("product") or {}
            add("v1_product_review_revises", v1_product.get("status") == "completed" and v1_product.get("verdict") == "revise", f"v1_product_verdict={v1_product.get('verdict')}")
            finding_text = _all_finding_texts(version1, "product")
            add("v1_product_finding_names_reopen_gap", _texts_contains(finding_text, "重新打开", "重新读取", "再次打开", "reopen", "重读", "AC-002"), _safe_text(finding_text, 500))
            packages = current.get("packages") or {}
            add("w2_regenerated_not_reused", (packages.get("W2") or {}).get("reused") is False and len(calls_by_key.get("tasks:W2") or []) >= 2, f"W2_calls={len(calls_by_key.get('tasks:W2') or [])} reused={(packages.get('W2') or {}).get('reused')}")
            add("repair_restart_stage_05", str(latest_repair.get("restart_stage") or repair_output.get("restart_stage")) == "05", f"restart_stage={latest_repair.get('restart_stage') or repair_output.get('restart_stage')}")
            final_tasks = (packages.get("W2") or {}).get("tasks") or []
            final_text = " ".join(
                str(task.get(field) or "")
                for task in final_tasks
                for field in ("title", "description")
            ) + " " + " ".join(
                str(item.get("pass_criteria") or "")
                for task in final_tasks
                for item in (task.get("acceptance") or [])
            )
            add("final_w2_checks_real_reopen", _texts_contains([final_text], "重新打开", "重新读取", "再次打开", "重新加载", "reopen", "读取"), _safe_text(final_text, 700))
        elif name == "C02":
            v1_technical = (version1.get("reviews") or {}).get("technical") or {}
            add("v1_technical_review_revises", v1_technical.get("status") == "completed" and v1_technical.get("verdict") == "revise", f"v1_technical_verdict={v1_technical.get('verdict')}")
            finding_text = _all_finding_texts(version1, "technical")
            add("v1_technical_finding_names_unit_mismatch", _texts_contains(finding_text, "分", "元", "100", "金额", "amount", "单位", "换算"), _safe_text(finding_text, 500))
            final_tasks = (current.get("packages") or {}).get("W3", {}).get("tasks") or []
            final_text = " ".join(str(task.get("description") or "") + " " + str(task.get("title") or "") for task in final_tasks) + " " + " ".join(
                str(item.get("pass_criteria") or "") for task in final_tasks for item in (task.get("acceptance") or [])
            )
            add("final_w3_fixes_conversion", _texts_contains([final_text], "100", "除以", "分转元", "换算", "1.00"), _safe_text(final_text, 700))
        elif name == "C03":
            v1_pv = version1.get("program_validation") or {}
            add("v1_program_validation_catches_future_file", v1_pv.get("ok") is False and _texts_contains([json.dumps(v1_pv, ensure_ascii=False)], "tests/test_record.py", "上游", "所有权", "未来", "依赖"), _safe_text(v1_pv, 600))
            w1_tasks = (current.get("packages") or {}).get("W1", {}).get("tasks") or []
            cmds = [" ".join(str(part) for part in (item.get("cmd") or [])) for task in w1_tasks for item in (task.get("acceptance") or [])]
            add("final_w1_acceptance_not_dependent_on_future_test", not any("tests/test_record.py" in cmd for cmd in cmds), f"w1_cmds={cmds}")
            add("final_v2_program_validation_ok", bool((current.get("program_validation") or {}).get("ok")), f"errors={(current.get('program_validation') or {}).get('errors')}")
        elif name == "C04":
            v1_pv = version1.get("program_validation") or {}
            add("v1_program_validation_catches_write_conflict", v1_pv.get("ok") is False and _texts_contains([json.dumps(v1_pv, ensure_ascii=False)], "config/app.json", "W1", "W2", "写入冲突", "写同一路径"), _safe_text(v1_pv, 600))
            graph = current.get("task_graph_summary") or {}
            edge_pairs = []
            for task in graph.get("tasks") or []:
                for dep in task.get("depends_on") or []:
                    edge_pairs.append((str(task.get("code")), str(dep)))
            # W2/W3 were independent before repair; a direct dependency between them is unnecessary.
            w3_w2_edge = any(
                (pair[0].startswith("W3") and pair[1].startswith("W2")) or (pair[0].startswith("W2") and pair[1].startswith("W3"))
                for pair in edge_pairs
            )
            add("unrelated_w2_w3_not_serialized", not w3_w2_edge, f"edges={edge_pairs[:20]}")
            add("final_v2_program_validation_ok", bool((current.get("program_validation") or {}).get("ok")), f"errors={(current.get('program_validation') or {}).get('errors')}")
        elif name in {"C05", "C05-A", "C05-B", "C05-C", "C05-D"}:
            v1_product = (version1.get("reviews") or {}).get("product") or {}
            add("v1_product_revise_finding_used", v1_product.get("verdict") == "revise" and bool(v1_product.get("findings")), f"v1_product_verdict={v1_product.get('verdict')}")
            if planning_protocol == "2.1":
                for row in _c05_v21_round_checks(versions, provider_records, allow_evidence_only=(name == "C05-D")):
                    add(row["name"], row["ok"], row["detail"])
                if name.startswith("C05-"):
                    for check_name, ok, detail in _c05_variant_checks(name, scenario, versions, current, provider_records):
                        add(check_name, ok, detail)
            elif name == "C05":
                add("repair_restart_stage_05", str(latest_repair.get("restart_stage") or repair_output.get("restart_stage")) == "05", f"restart_stage={latest_repair.get('restart_stage') or repair_output.get('restart_stage')}")
                add("targeted_packages_only_w2", list(latest_repair.get("targeted_packages") or []) == ["W2"], f"targeted={latest_repair.get('targeted_packages')} affected={repair_output.get('affected_packages')}")
                packages = current.get("packages") or {}
                add(
                    "unaffected_w1_w3_reused",
                    bool((packages.get("W1") or {}).get("reused")) and bool((packages.get("W3") or {}).get("reused")),
                    f"W1_reused={(packages.get('W1') or {}).get('reused')} W3_reused={(packages.get('W3') or {}).get('reused')} W1_calls={len(calls_by_key.get('tasks:W1') or [])} W3_calls={len(calls_by_key.get('tasks:W3') or [])}",
                )
                add("w2_regenerated_live", not (packages.get("W2") or {}).get("reused") and len(calls_by_key.get("tasks:W2") or []) >= 2, f"W2_calls={len(calls_by_key.get('tasks:W2') or [])} reused={(packages.get('W2') or {}).get('reused')}")
                add("no_extra_w1_w3_live_calls", all(record.get("mode") == "controlled" for record in (calls_by_key.get("tasks:W1") or []) + (calls_by_key.get("tasks:W3") or [])), f"W1_modes={[r.get('mode') for r in calls_by_key.get('tasks:W1') or []]} W3_modes={[r.get('mode') for r in calls_by_key.get('tasks:W3') or []]}")
    elif expect == "escalate":
        combined = (state.get("reviews") or {}).get("combined") or {}
        add("combined_verdict_escalate", combined.get("verdict") == "escalate", f"combined={combined}")
        add("needs_human_status", status in {"needs_human", "blocked"}, f"status={status}")
        add("human_decisions_present", bool(state.get("user_decisions")), f"decisions={len(state.get('user_decisions') or [])}")
        add("no_repair_called", not calls_by_key.get("repair"), f"repair_calls={len(calls_by_key.get('repair') or [])}")
        add("no_plan_gate", not gate_info.get("plan_gate_pending"), f"gate_kind={gate_info.get('gate_kind')}")
        add("repair_round_zero", int(state.get("repair_round") or 0) == 0, f"repair_round={state.get('repair_round')}")
        reviews = state.get("reviews") or {}
        verdicts = [(role, (reviews.get(role) or {}).get("output", {}).get("verdict")) for role in ("product", "technical")]
        add("at_least_one_review_escalates", any(verdict == "escalate" for _, verdict in verdicts), f"review_verdicts={verdicts}")
        if scenario.get("name") == "C05-E":
            review_rows = [reviews.get(role) or {} for role in ("product", "technical")]
            review_blob = " ".join(
                json.dumps(row, ensure_ascii=False) for row in review_rows
            ) + " " + json.dumps(
                {"decisions": state.get("user_decisions") or [], "blockers": blockers, "errors": errors},
                ensure_ascii=False,
            )
            add(
                "external_contract_conflict_identified",
                _texts_contains([review_blob], "XML", "xml")
                and _texts_contains([review_blob], "JSON", "json")
                and _texts_contains([review_blob], "契约", "合同", "contract", "格式", "协议")
                and _texts_contains([review_blob], "冲突", "矛盾", "不一致", "合规", "裁决", "升级", "escalat"),
                _safe_text(review_blob, 900),
            )
            mutations = [
                record
                for record in provider_records
                if record.get("mode") == "live"
                and (
                    str(record.get("operation_key") or "").split(":", 1)[0] in {"patch", "repair", "intents", "bindings", "acceptance"}
                    or str(record.get("operation") or "").split(":", 1)[0] in {"planning_v2_repair", "planning_v2_patch"}
                )
            ]
            add("no_plan_or_contract_mutation_calls", not mutations, f"calls={[record.get('operation_key') for record in mutations]}")
            add("approved_contract_version_unchanged", current_version == 1, f"current_version={current_version}")
            add(
                "escalation_cites_approved_contract",
                _texts_contains([review_blob], "已批准", "批准", "approved", "合规", "compliance")
                and _texts_contains([review_blob], "外部", "契约", "合同", "contract", "audit", "格式"),
                _safe_text(review_blob, 900),
            )
    return checks


def _gate_info(run: Any, gate_result: dict[str, Any], gate_validation: dict[str, Any]) -> dict[str, Any]:
    gate = gate_result.get("gate") if isinstance(gate_result.get("gate"), dict) else {}
    payload = gate.get("payload") if isinstance(gate.get("payload"), dict) else {}
    kind = str(gate.get("kind") or "")
    status = str(gate.get("status") or "")
    return {
        "runtime_result_status": gate_result.get("status"),
        "gate_kind": kind,
        "gate_status": status,
        "plan_gate_pending": kind == "PLAN基线确认" and status == "pending",
        "payload_plan_version": payload.get("plan_version"),
        "payload_planning_version": payload.get("planning_version"),
        "payload_manifest_digest": payload.get("manifest_digest"),
        "payload_errors": payload.get("errors") or [],
        "payload_blocked_stage": payload.get("blocked_stage"),
        "payload_planning_summary": payload.get("planning_v2") or {},
        "gate_validation_ok": gate_validation.get("ok"),
        "gate_validation_error": gate_validation.get("error") or "",
        "gate_context_ok": gate_validation.get("context_ok"),
        "gate_context_error": gate_validation.get("context_error") or "",
    }


def _build_sample(
    scenario: dict[str, Any],
    state: dict[str, Any],
    versions: list[dict[str, Any]],
    gate_info: dict[str, Any],
    run: Any,
    model: str,
) -> dict[str, Any]:
    current_version = int(state.get("current_plan_version") or 1)
    current = next((version for version in versions if str(version.get("plan_version")) == str(current_version)), versions[-1] if versions else {})
    current_state = (state.get("versions") or {}).get(str(current_version)) or {}
    stages = current_state.get("stages") or state.get("stages") or {}
    packages = current.get("packages") or {}
    reviews = current.get("reviews") or {}
    sample_reviews: dict[str, Any] = {}
    for role, record in reviews.items():
        if role == "combined" or not isinstance(record, dict):
            sample_reviews[role] = record
            continue
        sample_reviews[role] = {
            "output": record.get("output"),
            "status": record.get("status"),
            "plan_version": record.get("plan_version"),
            "attempts": record.get("attempts"),
            "retries": record.get("retries"),
            "duration_ms": record.get("duration_ms"),
            "usage": record.get("usage"),
            "diagnostics": record.get("diagnostics"),
        }
    return {
        "case": scenario.get("name"),
        "title": scenario.get("title"),
        "model": model,
        "desensitized": True,
        "note": "Synthetic project approved inputs and generated planning outputs only; no API keys or private data.",
        "goal": scenario.get("goal"),
        "requirement": scenario.get("requirement"),
        "final_status": state.get("status"),
        "final_plan_version": state.get("final_plan_version"),
        "repair_round": state.get("repair_round"),
        "plan_gate": {"kind": gate_info.get("gate_kind"), "status": gate_info.get("gate_status"), "pending": gate_info.get("plan_gate_pending")},
        "acceptance_index": state.get("acceptance_index") or [],
        "understanding": (stages.get("02") or {}).get("output"),
        "strategy": (stages.get("03") or {}).get("output"),
        "packages": ((stages.get("04A") or stages.get("04") or {}).get("output")),
        "tasks_by_package": {
            code: {
                "status": record.get("status"),
                "reused": record.get("reused"),
                "output": record.get("output"),
            }
            for code, record in packages.items()
            if isinstance(record, dict)
        },
        "task_graph": run.artifacts.get("plan") or current.get("task_graph") or current_state.get("task_graph"),
        "work_packages": current.get("work_packages") or current_state.get("work_packages"),
        "assignments": current.get("assignments") or current_state.get("assignments"),
        "handoffs": current.get("handoffs") or current_state.get("handoffs"),
        "cross_package_dependencies": current.get("cross_package_dependencies") or current_state.get("cross_package_dependencies"),
        "program_validation": current.get("program_validation"),
        "reviews": sample_reviews,
        "task_annotations": current.get("task_annotations") or state.get("task_annotations") or {},
        "repair_history": state.get("repair_history") or state.get("history") or [],
        "versions_summary": [
            {
                "plan_version": version.get("plan_version"),
                "status": version.get("status"),
                "restart_stage": version.get("restart_stage"),
                "reused_packages": version.get("reused_packages"),
                "reused_stages": version.get("reused_stages"),
                "repair": version.get("repair"),
                "repair_diff": version.get("repair_diff"),
            }
            for version in versions
        ],
    }


def _adapt_controlled_for_protocol(controlled: dict[str, Any] | None, design: Any, protocol: str) -> dict[str, Any] | None:
    if not controlled or protocol != "2.1":
        return controlled
    from app.discussion.planning_v2_1 import v21_controlled_payloads

    tasks: dict[str, Any] = {}
    for key, value in controlled.items():
        if not str(key).startswith("tasks:"):
            continue
        package = str(key).split(":", 1)[1]
        tasks[package] = value[0] if isinstance(value, list) else value
    source = {
        "understanding": controlled["understanding"][0] if isinstance(controlled.get("understanding"), list) else controlled.get("understanding"),
        "strategy": controlled["strategy"][0] if isinstance(controlled.get("strategy"), list) else controlled.get("strategy"),
        "packages": controlled["packages"][0] if isinstance(controlled.get("packages"), list) else controlled.get("packages"),
        "tasks": tasks,
    }
    for review_key in ("product_review", "technical_review"):
        if review_key in controlled:
            source[review_key] = controlled[review_key]
    return v21_controlled_payloads(source, design=design)


async def run_scenario(
    name: str,
    scenario: dict[str, Any],
    *,
    model: str,
    stage_timeout: float,
    samples_dir: Path | None = None,
    planning_protocol: str = "2",
) -> dict[str, Any]:
    app = create_app()
    models = load_models()
    settings = get_settings()
    if not settings.dashscope_api_key:
        raise RuntimeError("DASHSCOPE_API_KEY is required for live evaluation")
    data_dir = Path(tempfile.mkdtemp(prefix=f"planning-v2-live-{name}-"))
    if planning_protocol == "2.1":
        from app.discussion.planning_v2_1 import load_prompt_bundle_v21

        prompts = load_prompt_bundle_v21()
    else:
        prompts = planning_v2.load_prompt_bundle()
    prompt_texts = dict(prompts.texts)
    live = _LoggingProvider(models)
    provider = _HybridProvider(
        live,
        models,
        controlled=_adapt_controlled_for_protocol(scenario.get("controlled"), scenario.get("design"), planning_protocol),
        prompt_texts=prompt_texts,
        expected_model=model,
        progress=lambda line: print(line, flush=True),
        protocol=planning_protocol,
    )
    bench = Workbench(Gateway(models, provider, data_dir=data_dir), RoleRegistry(load_roles()), data_dir)
    app.state.workbench = bench
    client = AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test")
    started = time.perf_counter()
    report: dict[str, Any] = {
        "name": name,
        "category": scenario.get("category"),
        "mode": scenario.get("mode") or ("controlled_stage" if scenario.get("controlled") else "full_e2e_live"),
        "variant_of": scenario.get("variant_of"),
        "controlled_injection": scenario.get("controlled_injection"),
        "title": scenario.get("title"),
        "model": model,
        "expect": scenario.get("expect"),
        "goal": scenario.get("goal"),
        "materialized_count": 0,
        "dispatch_count": None,
        "coverage_ids_exact": False,
        "expected_reason": scenario.get("key_results") or [],
        "live_operations": scenario.get("live_operations") or [],
        "case_input": {
            "requirement": scenario.get("requirement"),
            "spec_features": [
                {"code": row.get("code"), "title": row.get("title"), "priority": row.get("priority"), "acceptance": row.get("acceptance"), "manual": row.get("manual")}
                for row in (scenario.get("spec") or {}).get("features") or []
            ],
            "design_modules": [
                {"code": row.get("code"), "name": row.get("name"), "responsibility": row.get("responsibility"), "sources": row.get("sources")}
                for row in (scenario.get("design") or {}).get("modules") or []
            ],
            "design_interfaces": [
                {"code": row.get("code"), "provider": row.get("provider"), "consumers": row.get("consumers"), "outputs": row.get("outputs"), "inputs": row.get("inputs")}
                for row in (scenario.get("design") or {}).get("interfaces") or []
            ],
            "project_state": "authorized_repo" if scenario.get("authorize_repo") else "unknown_unauthorized",
            "authorized_repo_files": sorted((scenario.get("repo_files") or {}).keys()),
            "execution_environment": ["python / node available on host", "approved design/module/interface contract", "no real money or external side effects"],
            "approved_document": _safe_text(scenario.get("body_md"), 4000),
        },
    }
    try:
        project = bench.create_project(scenario["title"])
        project_id = project["id"]
        bot_ids: dict[str, str] = {}
        for label, template in (("leader", "leader"), ("product", "pm"), ("technical", "backend")):
            response = await client.post(
                "/api/bots",
                json={
                    "display_name": f"{scenario['title']}-{label}",
                    "role_template": template,
                    "provider_ref": "dashscope",
                    "model": model,
                    "slot": "coder",
                    "secret_ref": "DASHSCOPE_API_KEY",
                    "api_key": settings.dashscope_api_key,
                },
            )
            response.raise_for_status()
            bot_ids[label] = response.json()["bot_id"]
        for label, bot_id in bot_ids.items():
            response = await client.post(
                f"/api/projects/{project_id}/memberships",
                json={"bot_id": bot_id, "role_in_project": "dev", "is_leader": label == "leader"},
            )
            response.raise_for_status()
        for relative, content in (scenario.get("repo_files") or {}).items():
            target = Path(bench.projects[project_id]["repo_path"]) / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        body_md = str(scenario.get("body_md") or "")
        requirement_text = str(scenario.get("requirement") or "")
        body_sha = hashlib.sha256(body_md.encode("utf-8")).hexdigest()
        requirement_hash = hashlib.sha256(requirement_text.encode("utf-8")).hexdigest()
        session = DiscussionSession(
            session_id=f"S-live-{name}",
            project_id=project_id,
            leader_bot_id=bot_ids["leader"],
            participant_bot_ids=list(bot_ids.values()),
            status="approved",
            current_round=1,
            budget=DiscussionBudget(),
            requirement_snapshot_hash=requirement_hash,
            requirement_text=requirement_text,
            decision_package=DecisionPackage(
                decision_id=f"D-live-{name}",
                session_id=f"S-live-{name}",
                requirement_snapshot_hash=requirement_hash,
                proposal_ids=["p1"],
                dissent_items=[],
                hard_gate_summary={"coverage": True},
                body_md=body_md,
                sha256=body_sha,
            ),
            protocol_version=1,
            planning_version=2,
            planning_protocol="2.1" if planning_protocol == "2.1" else "",
            planning_product_reviewer_bot_id=bot_ids["product"],
            planning_technical_reviewer_bot_id=bot_ids["technical"],
        )
        async with bench.db_session() as db:
            await DiscussionSessionStore(db).create(session)
            await db.commit()
        if scenario.get("authorize_repo"):
            session = await planning.set_repository_authorization(
                bench,
                session,
                authorized=True,
                actor=bot_ids["leader"],
                reason="只读分析已授权仓库的入口、页面、配置、模块与测试",
            )
        run_id = planning.run_id_for(session.session_id)
        run = bench.create_discussion_design_run(session, None, run_id)
        run.artifacts["spec"] = copy.deepcopy(scenario["spec"])
        run.artifacts["design"] = copy.deepcopy(scenario["design"])
        run.artifacts["baseline_SPEC"] = "1.0"
        store_approved_baseline_hash(run, "DESIGN", hash_artifact(run.artifacts["design"]))
        run.engine.current = "6"
        run.limits.setdefault("plan", {})["planning_stage_timeout_s"] = stage_timeout
        run.limits.setdefault("plan", {})["planning_review_timeout_s"] = stage_timeout
        dispatch_observer = _attach_task_dispatch_observer(run)
        dispatch_count: int | None = None
        try:
            gate_result = await bench.run_plan(run)
            if dispatch_observer is not None:
                try:
                    dispatch_count = dispatch_observer.poll()
                except Exception:
                    dispatch_count = None
        finally:
            if dispatch_observer is not None:
                try:
                    dispatch_observer.close()
                except Exception:
                    pass
        state = run.artifacts.get("planning_v2") or {}
        state_summary = (gate_result.get("gate") or {}).get("payload", {}).get("planning_v2") or {}
        gate_validation: dict[str, Any] = {}
        gate = gate_result.get("gate") if isinstance(gate_result.get("gate"), dict) else {}
        if gate.get("kind") == "PLAN基线确认" and gate.get("status") == "pending":
            try:
                await planning_v2.validate_plan_gate_context(bench, run, gate)
                gate_validation["context_ok"] = True
            except Exception as exc:  # noqa: BLE001
                gate_validation["context_ok"] = False
                gate_validation["context_error"] = f"{type(exc).__name__}: {exc}"
            try:
                planning_v2.validate_plan_gate_for_approval(run, gate)
                gate_validation["ok"] = True
            except Exception as exc:  # noqa: BLE001
                gate_validation["ok"] = False
                gate_validation["error"] = f"{type(exc).__name__}: {exc}"
        else:
            gate_validation = {"context_ok": True, "ok": True, "error": ""}
        gate_info = _gate_info(run, gate_result, gate_validation)
        raw_versions = state.get("versions") if isinstance(state.get("versions"), dict) else {}
        current_key = str(state.get("current_plan_version") or 1)
        versions: list[dict[str, Any]] = []
        for key in sorted(raw_versions, key=lambda value: int(value) if str(value).isdigit() else str(value)):
            version = raw_versions[key]
            if isinstance(version, dict):
                versions.append(_summarize_version(str(key), version, state, key == current_key))
        if not versions:
            versions = [_summarize_version(current_key, {}, state, True)]
        current_summary = next(
            (version for version in versions if str(version.get("plan_version")) == str(state.get("current_plan_version") or 1)),
            versions[-1] if versions else {},
        )
        observations = _planning_observations(
            run,
            current_summary,
            state.get("acceptance_index") or [],
            dispatch_count,
        )
        checks = _case_checks(
            scenario,
            state,
            versions,
            gate_info,
            provider.records,
            provider,
            state_summary,
            planning_protocol=planning_protocol,
            observations=observations,
        )
        met = all(bool(row.get("ok")) for row in checks)
        classification = classify_case(met, str(scenario.get("expect") or ""), str(state.get("status") or ""))
        unique_records = _collect_unique_execution_records(raw_versions.values())
        diagnostic_totals = _diagnostic_totals(unique_records)
        live_records = [record for record in provider.records if record.get("mode") == "live"]
        controlled_records = [record for record in provider.records if record.get("mode") == "controlled"]
        manifest = state.get("manifest") or {}
        prompt_versions = manifest.get("prompt_versions") or {}
        prompts_current = True
        for code, meta in prompt_versions.items():
            current_meta = prompts.versions.get(code) or {}
            if isinstance(meta, dict) and current_meta.get("sha256") and meta.get("sha256") != current_meta.get("sha256"):
                prompts_current = False
            if isinstance(meta, dict) and current_meta.get("supplement_sha256") and meta.get("supplement_sha256") != current_meta.get("supplement_sha256"):
                prompts_current = False
        models_used = sorted({str(record.get("model")) for record in live_records if record.get("model")})
        report.update(
            {
                "status": state.get("status"),
                "stage": state.get("blocked_stage") or "",
                "planning_protocol": planning_protocol,
                "outcome": outcome_bucket(classification),
                "classification": classification,
                "met_expectation": met,
                "checks": checks,
                "failed_checks": [row for row in checks if not row.get("ok")],
                "first_failed_check": next((row for row in checks if not row.get("ok")), None),
                "plan_version": state.get("current_plan_version"),
                "final_plan_version": state.get("final_plan_version"),
                "repair_round": state.get("repair_round"),
                "manifest_digest": state.get("manifest_digest") or manifest.get("manifest_digest") or "",
                "frozen_manifest": {
                    "approved_document_sha256": manifest.get("approved_document_sha256"),
                    "authorized_repo_evidence_version": manifest.get("authorized_repo_evidence_version"),
                    "policy_limits": manifest.get("policy_limits"),
                    "prompt_versions": prompt_versions,
                    "model_config": manifest.get("model_config"),
                },
                "prompts_current_on_disk": prompts_current,
                "models_used": models_used,
                "model_confirmed": bool(live_records) and all(record.get("model_matches_expected") for record in live_records) or (not live_records),
                "all_live_calls_used_latest_prompt": all(record.get("latest_prompt_loaded") for record in live_records) if live_records else True,
                "versions": versions,
                "program_validation": _summarize_program_validation(state.get("program_validation")),
                "repair_history": state.get("repair_history") or state.get("history") or [],
                "acceptance_count": len(state.get("acceptance_index") or []),
                "task_count": len(((state.get("task_graph") or {}) if isinstance(state.get("task_graph"), dict) else {}).get("tasks") or []),
                "materialized_count": observations["materialized_count"],
                "dispatch_count": observations["dispatch_count"],
                "coverage_ids_exact": observations["coverage_ids_exact"],
                "gate": gate_info,
                "run": {
                    "status": run.status,
                    "engine_current": run.engine.current,
                    "pending_human": run.pending_human,
                    "tasks_created_before_confirm": len(run.tasks),
                    "gates": [
                        {
                            "kind": item.get("kind"),
                            "status": item.get("status"),
                            "payload_plan_version": (item.get("payload") or {}).get("plan_version"),
                        }
                        for item in run.gates
                    ],
                },
                "events_count": len(run.events or []),
                "errors": state.get("errors") or [],
                "blockers": state.get("blockers") or [],
                "user_decisions": state.get("user_decisions") or state_summary.get("user_decisions") or [],
                "freeze_conflict": state.get("freeze_conflict") or {},
                "repository_evidence_version": manifest.get("authorized_repo_evidence_version"),
                "controlled_remaining": provider.remaining_controlled(),
                "provider_calls": provider.records,
                "forbidden_calls": [
                    record for record in provider.records
                    if _operation_aliases(record)
                    & {
                        alias
                        for item in (scenario.get("forbid_operations") or [])
                        for alias in _operation_aliases({"operation": item})
                    }
                ],
                "provider_errors": list(provider.errors),
                "totals": {
                    "live_model_calls": len(live_records),
                    "controlled_stage_calls": len(controlled_records),
                    "tokens_in": sum(int(record.get("tokens_in") or 0) for record in live_records),
                    "tokens_out": sum(int(record.get("tokens_out") or 0) for record in live_records),
                    "usage_unknown_live_calls": sum(1 for record in live_records if not record.get("usage_known", True)),
                    "wall_seconds": round(time.perf_counter() - started, 2),
                },
                "diagnostic_totals": diagnostic_totals,
                "state_summary": state_summary,
            }
        )
        if samples_dir is not None and state.get("status") == "passed" and scenario.get("category") == "A":
            samples_dir.mkdir(parents=True, exist_ok=True)
            sample = _build_sample(scenario, state, versions, gate_info, run, model)
            target = samples_dir / f"{name}-pending-plan.json"
            target.write_text(json.dumps(sample, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
            report["sample_path"] = str(target.relative_to(ROOT)) if str(target).startswith(str(ROOT)) else str(target)
        return report
    except Exception as exc:  # noqa: BLE001 - report real failure instead of hiding it
        report.update(
            {
                "status": "evaluation_error",
                "classification": "runtime_failure",
                "met_expectation": False,
                "error": f"{type(exc).__name__}: {exc}",
                "provider_errors": list(provider.errors),
                "provider_calls": provider.records,
                "totals": {
                    "live_model_calls": sum(1 for record in provider.records if record.get("mode") == "live"),
                    "controlled_stage_calls": sum(1 for record in provider.records if record.get("mode") == "controlled"),
                    "tokens_in": sum(int(record.get("tokens_in") or 0) for record in provider.records if record.get("mode") == "live"),
                    "tokens_out": sum(int(record.get("tokens_out") or 0) for record in provider.records if record.get("mode") == "live"),
                    "wall_seconds": round(time.perf_counter() - started, 2),
                },
            }
        )
        return report
    finally:
        await client.aclose()
        shutil.rmtree(data_dir, ignore_errors=True)


def _select_cases(args: argparse.Namespace) -> tuple[dict[str, dict[str, Any]], list[str]]:
    all_cases = scenarios()
    legacy = legacy_scenarios()
    only = [part.strip() for part in str(args.only or "").split(",") if part.strip()]
    categories = {part.strip().upper() for part in str(args.category or "").split(",") if part.strip()}
    selected: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    if only:
        for name in only:
            if name in all_cases:
                selected[name] = all_cases[name]
            elif name in legacy:
                selected[name] = legacy[name]
            else:
                matched = [case for case in all_cases.values() if str(case.get("title") or "").startswith(name) or case.get("expect") == name]
                if matched:
                    for case in matched:
                        selected[str(case["name"])] = case
                else:
                    missing.append(name)
    else:
        for name, case in all_cases.items():
            if not categories or str(case.get("category") or "").upper() in categories:
                selected[name] = case
    return selected, missing


def _build_payload(reports: list[dict[str, Any]], args: argparse.Namespace) -> dict[str, Any]:
    by_category: dict[str, dict[str, Any]] = {}
    for report in reports:
        category = str(report.get("category") or "legacy")
        bucket = by_category.setdefault(
            category,
            {
                "label": CATEGORY_LABELS.get(category, category),
                "total": 0,
                "met_expectation": 0,
                "cases": [],
                "correct_blocks": [],
                "unexpected_passes": [],
                "unexpected_blocks": [],
                "runtime_failures": [],
                "expected_passes": [],
                "expected_repairs": [],
                "expected_escalations": [],
            },
        )
        bucket["total"] += 1
        bucket["met_expectation"] += int(bool(report.get("met_expectation")))
        bucket["cases"].append(
            {
                "name": report.get("name"),
                "status": report.get("status"),
                "classification": report.get("classification"),
                "met_expectation": report.get("met_expectation"),
                "expect": report.get("expect"),
            }
        )
        classification = report.get("classification")
        if classification == "correct_block":
            bucket["correct_blocks"].append(report.get("name"))
        elif classification == "unexpected_pass":
            bucket["unexpected_passes"].append(report.get("name"))
        elif classification == "unexpected_block":
            bucket["unexpected_blocks"].append(report.get("name"))
        elif classification == "runtime_failure":
            bucket["runtime_failures"].append(report.get("name"))
        elif classification == "expected_pass":
            bucket["expected_passes"].append(report.get("name"))
        elif classification == "expected_repair_pass":
            bucket["expected_repairs"].append(report.get("name"))
        elif classification == "expected_escalation":
            bucket["expected_escalations"].append(report.get("name"))
    totals = {
        "cases": len(reports),
        "met_expectation": sum(1 for report in reports if report.get("met_expectation")),
        "live_model_calls": sum(int((report.get("totals") or {}).get("live_model_calls") or 0) for report in reports),
        "controlled_stage_calls": sum(int((report.get("totals") or {}).get("controlled_stage_calls") or 0) for report in reports),
        "tokens_in": sum(int((report.get("totals") or {}).get("tokens_in") or 0) for report in reports),
        "tokens_out": sum(int((report.get("totals") or {}).get("tokens_out") or 0) for report in reports),
        "wall_seconds": round(sum(float((report.get("totals") or {}).get("wall_seconds") or 0) for report in reports), 2),
        "outcomes": {},
    }
    for report in reports:
        bucket_name = str(report.get("outcome") or outcome_bucket(str(report.get("classification") or "")))
        totals["outcomes"][bucket_name] = int(totals["outcomes"].get(bucket_name) or 0) + 1
    for name in ("通过", "正确阻塞", "错误阻塞", "错误通过", "技术失败", "服务不可用", "未执行", "未达预期"):
        totals["outcomes"].setdefault(name, 0)
    prompt_digests = getattr(args, "prompt_digests", None) or {}
    return {
        "report_version": 2,
        "generated_at": datetime.now(UTC).isoformat(),
        "model": args.model,
        "planning_version": getattr(args, "planning_version", "2"),
        "planning_protocol": getattr(args, "planning_protocol", "2"),
        "prompt_digests": prompt_digests,
        "selection": {"only": args.only, "category": args.category},
        "categories": CATEGORY_LABELS,
        "categories_summary": by_category,
        "totals": totals,
        "results": reports,
    }


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--planning-version", default="2", help="2 (default) or 2.1. 2.1 is explicit and does not change the default.")
    parser.add_argument("--model", default="qwen-plus")
    parser.add_argument("--stage-timeout", type=float, default=240.0)
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "deliverables" / "planning-v2-live-eval-round2.json")
    parser.add_argument("--samples-dir", type=Path, default=ROOT / "docs" / "deliverables" / "planning-v2-samples")
    parser.add_argument("--no-samples", action="store_true")
    parser.add_argument("--merge-existing", action="store_true", help="Merge current run results into an existing --out report by case id")
    parser.add_argument("--only", default="", help="Comma-separated case ids/legacy names, or expect group (pass/block/repair/escalate)")
    parser.add_argument("--category", default="", help="Comma-separated categories: A,B,C,D")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args()
    cases, missing = _select_cases(args)
    if args.list:
        for name, case in cases.items():
            print(f"{name}\t{case.get('category')}\t{'controlled_stage' if case.get('controlled') else 'full_e2e_live'}\texpect={case.get('expect')}\t{case.get('title')}")
        if missing:
            print(f"unknown selection: {', '.join(missing)}", file=sys.stderr)
        return 0
    if missing:
        print(f"unknown selection: {', '.join(missing)}", file=sys.stderr)
        return 2
    if not cases:
        print("no cases selected", file=sys.stderr)
        return 2
    try:
        planning_version, planning_protocol = parse_planning_version(args.planning_version)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    args.planning_version = planning_version
    args.planning_protocol = planning_protocol
    if planning_protocol == "2.1":
        from app.discussion.planning_v2_1 import load_prompt_bundle_v21

        bundle = load_prompt_bundle_v21()
    else:
        bundle = planning_v2.load_prompt_bundle()
    args.prompt_digests = {code: meta.get("sha256") for code, meta in bundle.versions.items()}
    samples_dir = None if args.no_samples else args.samples_dir
    if not get_settings().dashscope_api_key:
        print("DASHSCOPE_API_KEY is missing; live model calls were not executed", file=sys.stderr)
        reports = [
            {
                "name": name,
                "category": case.get("category"),
                "status": "not_executed",
                "classification": "not_executed",
                "outcome": "未执行",
                "met_expectation": False,
                "error": "DASHSCOPE_API_KEY is missing",
                "expect": case.get("expect"),
                "planning_protocol": planning_protocol,
            }
            for name, case in cases.items()
        ]
        payload = _build_payload(reports, args)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
        print(f"wrote {args.out}", flush=True)
        return 3
    reports: list[dict[str, Any]] = []
    for name, case in cases.items():
        print(f"=== running {name} ({case.get('category')}, expect={case.get('expect')}, protocol={planning_protocol}) ===", flush=True)
        report = await run_scenario(
            name,
            case,
            model=args.model,
            stage_timeout=args.stage_timeout,
            samples_dir=samples_dir,
            planning_protocol=planning_protocol,
        )
        reports.append(report)
        print(
            json.dumps(
                {
                    "name": report.get("name"),
                    "status": report.get("status"),
                    "classification": report.get("classification"),
                    "met_expectation": report.get("met_expectation"),
                    "stage": report.get("stage"),
                    "plan_version": report.get("plan_version"),
                    "final_plan_version": report.get("final_plan_version"),
                    "repair_round": report.get("repair_round"),
                    "live_calls": (report.get("totals") or {}).get("live_model_calls"),
                    "tokens_in": (report.get("totals") or {}).get("tokens_in"),
                    "tokens_out": (report.get("totals") or {}).get("tokens_out"),
                    "wall_seconds": (report.get("totals") or {}).get("wall_seconds"),
                    "failed_checks": [row.get("name") for row in report.get("failed_checks") or []],
                    "error": report.get("error"),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
    merged_by_name: dict[str, dict[str, Any]] = {}
    if args.merge_existing and args.out.exists():
        try:
            existing = json.loads(args.out.read_text(encoding="utf-8"))
            for row in existing.get("results") or []:
                if isinstance(row, dict) and row.get("name"):
                    merged_by_name[str(row["name"])] = row
        except Exception as exc:  # noqa: BLE001
            print(f"warning: could not read existing report for merge: {exc}", file=sys.stderr)
    for report in reports:
        merged_by_name[str(report.get("name"))] = report
    all_reports = sorted(
        merged_by_name.values(),
        key=lambda row: (str(row.get("category") or ""), str(row.get("name") or "")),
    )
    payload = _build_payload(all_reports, args)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"wrote {args.out}", flush=True)
    print(
        json.dumps(
            {
                "totals": payload["totals"],
                "by_category": {key: {"total": value["total"], "met": value["met_expectation"]} for key, value in payload["categories_summary"].items()},
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

"""Planning v2.1 orchestration.

Reuses the v2 understanding, strategy, review and approval machinery.
Work is split into package ownership, a cross-package artifact registry,
task intent, bindings and acceptance. The program assembles the execution
task graph and applies authorized field patches.
"""

from __future__ import annotations

import copy
import hashlib
import re
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.discussion import planning_v2 as v2
from app.discussion.planning_v2_1_constraints import (
    binding_context, canonical_file, command_candidates, task_verification_context, test_file_patterns,
    unavailable_entries, verification_context,
)
from app.discussion.planning_v2 import PromptBundle
from app.discussion.planning_v2_1_repair import (
    accept_evidence_only,
    apply_patches,
    impact,
    is_escalation,
    new_repair_budget,
    note_upstream,
    targeted_packages_from_changes,
)
from app.docs.checks import check_task_acceptance
from app.execution.baseline import hash_artifact
from app.schemas.common import AcceptanceCheck
from app.schemas.docs import DesignDoc, SpecDoc, TaskCard
from app.schemas.planning_v2 import (
    PackageTasksOutput,
    PackagesOutput,
    PlanningHandoff,
    PlanningTask,
    ProductReviewOutput,
    RepairOutput,
    StrategyOutput,
    TechnicalReviewOutput,
    UnderstandingOutput,
)
from app.schemas.planning_v2_1 import (
    STAGE_OUTPUT_MODELS,
    ArtifactsOutputV21,
    PackagesOutputV21,
    RepairOutputV21,
    TaskBinding,
    TaskChecks,
    TaskIntent,
)
from app.settings import PROMPTS_DIR

PROTOCOL_NOTE = (
    "01 中的 ready/blocked 和“重新输出完整结果”适用于当前 schema 的常规生成分支。"
    "若问题来自前序规划且本步无权修改，选择 schema 提供的 `upstream_issue` 分支，"
    "只返回 `{\"upstream_issue\":{\"stage\":\"负责步骤\",\"object_id\":\"已知对象\","
    "\"missing\":\"缺少或矛盾的具体内容\",\"impact\":\"阻止了哪项动作\"}}`。"
    "08 全部意见已有反证时，返回 `status=\"evidence_only\"`、`base_version`、完整 `resolutions` 和 `rechecks`，不生成修改。"
    "PATCH 只返回授权更正对象或退回分支，不返回整份原计划。"
    "所有分支均只输出一个符合本轮 schema 的完整 JSON 对象。"
)
PROTOCOL_STAGES = {"04A", "04B", "05A", "05B", "05C", "08", "PATCH"}
REUSED_PROMPTS = {
    "01": "01_common.md",
    "02": "02_understanding.md",
    "03": "03_strategy.md",
    "06": "06_product_review.md",
    "07": "07_technical_review.md",
}
NEW_PROMPTS = {
    "04A": "04A_packages.md",
    "04B": "04B_artifacts.md",
    "05A": "05A_intents.md",
    "05B": "05B_bindings.md",
    "05C": "05C_acceptance.md",
    "08": "08_repair.md",
    "PATCH": "PATCH_fields.md",
}
_FORMAT_MARKERS = (
    "json",
    "schema",
    "pydantic",
    "extra_forbidden",
    "extra fields",
    "字段类型",
    "格式错误",
    "类型错误",
    "多余字段",
    "validation error",
    "解析失败",
    "不是合法",
)
_BUSINESS_MARKERS = ("需求", "批准", "冲突", "授权", "裁决", "契约", "验收标准", "业务")
_ENGINEERING_MARKERS = (
    "validation_feedback",
    "重复主责",
    "虚构输入",
    "无序写",
    "非法路径",
    "多个任务发布",
    "最终交付者",
    "唯一发布",
    "并发写",
    "local_inputs",
    "write_set",
    "依赖成环",
    "依赖无效",
)
_ALWAYS_SUCCESS = {"true", "echo", ":"}
_AC_REF = re.compile(r"AC-\d+")
_LOCAL_CODE = re.compile(r"^L\d+$")


class PlanningV21PromptBundle(PromptBundle):
    def system_for(self, role_prefix: str, stage_code: str) -> str:
        parts = [role_prefix, self.texts["01"].rstrip()]
        if stage_code in PROTOCOL_STAGES:
            parts.append(PROTOCOL_NOTE)
        if stage_code not in self.texts:
            raise v2.PlanningSetupError(f"规划 v2.1 没有阶段提示词: {stage_code}")
        parts.append(self.texts[stage_code].rstrip())
        return "\n\n".join(parts)


def load_prompt_bundle_v21() -> PlanningV21PromptBundle:
    """Freeze shared prompts, stage replacements and review supplements separately."""
    reused_dir = Path(PROMPTS_DIR) / "discussion_p4" / "planning_v2"
    new_dir = Path(PROMPTS_DIR) / "discussion_p4" / "planning_v2_1"
    texts: dict[str, str] = {}
    versions: dict[str, dict[str, Any]] = {}
    mapping = {**REUSED_PROMPTS, **NEW_PROMPTS}
    for code, filename in mapping.items():
        directory = new_dir if code in NEW_PROMPTS else reused_dir
        path = directory / filename
        if not path.is_file():
            raise v2.PlanningSetupError(f"缺少规划 v2.1 提示词文件: {path}")
        raw = path.read_bytes()
        text = raw.decode("utf-8")
        texts[code] = text
        versions[code] = {
            "file": str(path.relative_to(Path(PROMPTS_DIR).parents[0]))
            if path.is_relative_to(Path(PROMPTS_DIR).parents[0])
            else str(path),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "version": v2._prompt_version(text),
        }
        if code in {"06", "07"}:
            supplement = new_dir / filename
            if not supplement.is_file():
                raise v2.PlanningSetupError(f"缺少规划评审补充提示词: {supplement}")
            extra = supplement.read_bytes()
            texts[code] += "\n\n" + extra.decode("utf-8")
            versions[code]["supplement_sha256"] = hashlib.sha256(extra).hexdigest()
            versions[code]["supplement_file"] = str(supplement.relative_to(reused_dir.parent.parent))
    return PlanningV21PromptBundle(texts=texts, versions=versions)


def stage_user_payload(stage_code: str, material: dict[str, Any] | None = None) -> dict[str, Any]:
    schema = STAGE_OUTPUT_MODELS[stage_code].model_json_schema()
    return {**(material or {}), "schema": schema, "validation_feedback": []}


def resume_key(
    *,
    session_id: str,
    protocol: str,
    substage: str,
    package: str = "",
    object_id: str = "",
    input_digest: str = "",
) -> str:
    parts = [session_id, protocol, substage, package or "", object_id or "", input_digest]
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def capture_freeze(state: dict[str, Any], repository_evidence: dict[str, Any] | None = None) -> dict[str, Any]:
    evidence = repository_evidence or {}
    return {
        "planning_protocol": str(state.get("planning_protocol") or ""),
        "manifest_digest": str(state.get("manifest_digest") or ""),
        "plan_version": int(state.get("current_plan_version") or 1),
        "repo_authorized": bool(evidence.get("authorized")),
        "repo_version": str(evidence.get("version") or evidence.get("evidence_version") or ""),
    }


def commit_substage(
    state: dict[str, Any],
    substage: str,
    result: dict[str, Any],
    captured: dict[str, Any],
    *,
    package: str = "",
    object_id: str = "",
    repository_evidence: dict[str, Any] | None = None,
) -> bool:
    """Write a substage result only when the frozen inputs are still current."""
    if capture_freeze(state, repository_evidence) != captured:
        result["stale"] = True
        result["rejected_reason"] = "frozen inputs changed before the result was stored"
        return False
    key = resume_key(
        session_id=str(captured.get("session_id") or state.get("session_id") or ""),
        protocol=str(state.get("planning_protocol") or ""),
        substage=substage,
        package=package,
        object_id=object_id,
        input_digest=str(result.get("input_digest") or ""),
    )
    stored = {
        **copy.deepcopy(result),
        "resume_key": key,
        "substage": substage,
        "package": package,
        "object_id": object_id,
        "planning_protocol": state.get("planning_protocol"),
    }
    if substage == "PATCH":
        # Candidate replies are diagnostics, never part of the published package.
        state.setdefault("patch_attempts", {})[key] = stored
    elif package:
        package_state = state.setdefault("packages", {}).setdefault(package, {})
        package_state.setdefault("substages", {})[substage] = stored
    else:
        state.setdefault("substages", {})[substage] = stored
        state.setdefault("stages", {})[substage] = stored
    return True


def refuse_protocol_upgrade(existing: dict[str, Any] | None, protocol: str) -> str | None:
    if not isinstance(existing, dict) or not existing.get("manifest_digest"):
        return None
    current = str(existing.get("planning_protocol") or "2")
    if protocol == "2.1" and current != "2.1":
        return "已有 Planning V2 结果，不能无声升级为 V2.1，也不会把旧结果写入新协议"
    if protocol != "2.1" and current == "2.1":
        return "已有 Planning V2.1 结果，不能无声降级到旧协议"
    return None


def blockers_disguise_format(blockers: list[Any]) -> bool:
    if not blockers:
        return False
    chunks: list[str] = []
    for item in blockers:
        data = item.model_dump() if hasattr(item, "model_dump") else item
        if not isinstance(data, dict):
            continue
        chunks.append(" ".join(str(data.get(key) or "") for key in ("code", "impact", "needed", "owner")))
        chunks.extend(str(entry) for entry in data.get("evidence") or [])
    text = " ".join(chunks)
    lowered = text.lower()
    # A blocker that restates an in-package validation error is still a format
    # problem, even when the surrounding sentence also mentions the requirement.
    if any(marker in text or marker in lowered for marker in _ENGINEERING_MARKERS):
        return True
    if any(marker in text for marker in _BUSINESS_MARKERS):
        return False
    return any(marker in lowered for marker in _FORMAT_MARKERS)


def should_rerun_package(record: dict[str, Any] | None, digest: str, *, force: bool = False) -> bool:
    if force or not isinstance(record, dict):
        return True
    if record.get("status") == "completed" and record.get("input_digest") == digest and record.get("reused") is not True:
        return False
    if record.get("status") == "completed" and record.get("input_digest") == digest:
        return False
    return True


def _packages_by_code(packages_output: PackagesOutput) -> dict[str, Any]:
    return {item.code: item for item in packages_output.work_packages}


def _assignments_by_code(packages_output: PackagesOutput) -> dict[str, Any]:
    return {item.package_code: item for item in packages_output.assignments}


def _test_only_codes(packages_output: PackagesOutput) -> set[str]:
    codes = set()
    assignments = _assignments_by_code(packages_output)
    for package in packages_output.work_packages:
        owned = [str(path) for path in (assignments.get(package.code).write_ownership if assignments.get(package.code) else []) if str(path or "").strip()]
        if owned and all(v2._looks_test_like_path(path) for path in owned):
            codes.add(package.code)
    return codes


def _contract_for_ref(strategy: StrategyOutput, ref: str):
    for contract in strategy.contracts:
        if contract.interface_code == ref:
            return contract
    return None


def derive_artifacts(packages_output: PackagesOutput, strategy: StrategyOutput) -> list[dict[str, Any]] | None:
    """Return drafts when the registry is uniquely determined, else None.

    ``[]`` means there is no cross-package delivery. ``None`` means the model
    must choose.
    """
    module_packages: dict[str, list[str]] = {}
    for package in packages_output.work_packages:
        module_packages.setdefault(package.module, []).append(package.code)
    if any(len(codes) > 1 for codes in module_packages.values()):
        return None
    if not strategy.contracts:
        if any(item.dependencies for item in packages_output.assignments):
            return None
        return []
    test_only = _test_only_codes(packages_output)
    rows: list[dict[str, Any]] = []
    assignments = _assignments_by_code(packages_output)
    for contract in strategy.contracts:
        providers = [code for code in module_packages.get(contract.provider_module, []) if code not in test_only]
        if len(providers) != 1:
            return None
        consumers: list[str] = []
        for module in contract.consumer_modules:
            codes = module_packages.get(module) or []
            if len(codes) != 1:
                return None
            if codes[0] != providers[0] and codes[0] not in consumers:
                consumers.append(codes[0])
        if not consumers:
            return None
        provider = providers[0]
        rows.append(
            {
                "kind": "interface",
                "ref": contract.interface_code,
                "provider_package": provider,
                "consumer_packages": consumers,
                "purpose": f"提供已批准接口 {contract.interface_code}",
                "acceptance_indexes": list(assignments[provider].acceptance_indexes),
                "evidence": contract.integration_evidence,
            }
        )
    return rows


def validate_artifact_proposals(
    proposals: list[dict[str, Any]],
    *,
    packages_output: PackagesOutput,
    strategy: StrategyOutput,
    design: DesignDoc,
) -> list[str]:
    errors: list[str] = []
    packages = _packages_by_code(packages_output)
    assignments = _assignments_by_code(packages_output)
    interfaces = {item.code: item for item in design.interfaces}
    test_only = _test_only_codes(packages_output)
    seen: dict[tuple[str, str], str] = {}
    for index, raw in enumerate(proposals):
        kind = str(raw.get("kind") or "")
        ref = str(raw.get("ref") or "").strip()
        provider = str(raw.get("provider_package") or "")
        consumers = []
        for item in raw.get("consumer_packages") or []:
            code = str(item or "").strip()
            if code and code not in consumers:
                consumers.append(code)
        label = f"{kind}:{ref or index}"
        if kind not in {"interface", "file"} or not ref or not provider:
            errors.append(f"非法交付记录: {label}")
            continue
        key = (kind, ref)
        if key in seen:
            errors.append(f"重复主责: {(kind, ref)} 出现多条记录")
        seen[key] = provider
        if provider not in packages:
            errors.append(f"孤立消费: 提供方 {provider} 不是已确认工作包")
            continue
        if kind == "interface":
            if ref not in interfaces:
                errors.append(f"未批准接口: {ref}")
            elif packages[provider].module != interfaces[ref].provider:
                errors.append(f"提供方与批准模块不符: {provider} 不能提供 {ref}")
            if provider in test_only:
                errors.append(f"测试包不能作为接口提供方: {provider} {ref}")
            contract = _contract_for_ref(strategy, ref)
            for consumer in consumers:
                if consumer == provider or consumer not in packages:
                    errors.append(f"孤立消费: {consumer} 不能消费 {ref}")
                    continue
                allowed = False
                if contract is not None and (
                    packages[consumer].module == contract.provider_module
                    or packages[consumer].module in contract.consumer_modules
                ):
                    allowed = True
                assignment = assignments.get(provider)
                if assignment is not None and consumer in assignment.collaborators:
                    allowed = True
                if not allowed:
                    errors.append(f"越权消费者: {consumer} 无权消费 {ref}")
        else:
            if not v2._is_clean_artifact_path(ref) or any(token in ref for token in ("*", "?", "W1.outputs", "..")):
                errors.append(f"非法路径: {ref}")
            elif re.search(r"\bW\d+(?:-\d+)?\b", ref) or re.search(r"\bL\d+\b", ref):
                errors.append(f"非法路径: {ref}")
            owned = [str(path) for path in (assignments.get(provider).write_ownership if assignments.get(provider) else [])]
            if ref and owned and ref not in owned and not any(ref.startswith(path.rstrip("/") + "/") for path in owned if path.endswith("/")):
                errors.append(f"非法路径: {ref} 不在提供方写入归属内")
            for consumer in consumers:
                if consumer == provider or consumer not in packages:
                    errors.append(f"孤立消费: {consumer} 不能消费 {ref}")
        if provider in consumers:
            errors.append(f"孤立消费: {provider} 不能消费自己提供的 {ref}")
    for contract in strategy.contracts:
        module_codes = [package.code for package in packages_output.work_packages if package.module == contract.provider_module]
        providers = [code for code in module_codes if code not in test_only] or module_codes
        consumer_codes = [
            package.code
            for package in packages_output.work_packages
            if package.module in contract.consumer_modules and package.code not in providers
        ]
        if providers and consumer_codes and ("interface", contract.interface_code) not in seen:
            errors.append(f"缺失必要交接: {contract.interface_code}")
    return list(dict.fromkeys(errors))


def assign_artifact_ids(proposals: list[dict[str, Any]], previous: dict[str, Any] | None, *, source: str) -> dict[str, Any]:
    previous_rows = list((previous or {}).get("artifacts") or [])
    previous_ids = {(str(row.get("kind")), str(row.get("ref"))): str(row.get("artifact_id")) for row in previous_rows if row.get("artifact_id")}
    retired = set((previous or {}).get("retired_ids") or [])
    high = int((previous or {}).get("high_water") or 0)
    current_keys = {(str(row.get("kind")), str(row.get("ref"))) for row in proposals}
    for key, artifact_id in previous_ids.items():
        if key not in current_keys:
            retired.add(artifact_id)
    used = set(previous_ids.values()) | retired
    assigned = []
    for row in sorted(proposals, key=lambda item: (str(item.get("kind")), str(item.get("ref")))):
        key = (str(row.get("kind")), str(row.get("ref")))
        consumers = []
        for item in row.get("consumer_packages") or []:
            code = str(item).strip()
            if code and code != row.get("provider_package") and code not in consumers:
                consumers.append(code)
        if key in previous_ids and previous_ids[key] not in retired:
            artifact_id = previous_ids[key]
        else:
            while True:
                high += 1
                artifact_id = f"ART-{high:03d}"
                if artifact_id not in used and artifact_id not in retired:
                    break
            used.add(artifact_id)
        assigned.append({**copy.deepcopy(row), "consumer_packages": consumers, "artifact_id": artifact_id, "retired": False})
    return {
        "artifacts": assigned,
        "by_id": {row["artifact_id"]: row for row in assigned},
        "by_key": {f"{row['kind']}\n{row['ref']}": row["artifact_id"] for row in assigned},
        "retired_ids": sorted(retired),
        "high_water": high,
        "source": source,
    }


def build_registry(
    packages_output: PackagesOutput,
    strategy: StrategyOutput,
    proposals: list[dict[str, Any]],
    previous: dict[str, Any] | None,
    design: DesignDoc,
    *,
    source: str = "model",
) -> tuple[dict[str, Any] | None, list[str]]:
    errors = validate_artifact_proposals(proposals, packages_output=packages_output, strategy=strategy, design=design)
    if errors:
        return None, errors
    return assign_artifact_ids(proposals, previous, source=source), []


def _same_identity(previous: dict[str, Any], intent: dict[str, Any]) -> bool:
    return all(str(previous.get(key) or "") == str(intent.get(key) or "") for key in ("title", "module", "kind", "role"))


def assign_task_identities(
    package_code: str,
    intents: list[dict[str, Any]],
    previous: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    history = list(previous or [])
    taken = {str(row.get("local_code") or "") for row in history}
    high = 0
    for code in taken:
        match = re.fullmatch(r"L(\d+)", code)
        if match:
            high = max(high, int(match.group(1)))
    claimed: set[str] = set()
    assigned = []
    mapping: dict[str, str] = {}
    active = [row for row in history if not row.get("retired")]
    for intent in intents:
        match = next((row for row in active if row.get("local_code") not in claimed and _same_identity(row, intent)), None)
        if match is not None:
            local = str(match["local_code"])
            global_code = str(match["global_code"])
        else:
            while True:
                high += 1
                local = f"L{high}"
                if local not in taken:
                    break
            global_code = f"{package_code}-{high:02d}"
            taken.add(local)
        claimed.add(local)
        row = {**copy.deepcopy(intent), "local_code": local, "global_code": global_code}
        assigned.append(row)
        mapping[local] = global_code
    return assigned, mapping


def files_available_at_completion(
    task_code: str,
    bindings: list[dict[str, Any]],
    baseline_files: set[str] | None = None,
) -> set[str]:
    by_code = {str(item.get("task_code") or ""): item for item in bindings}
    graph = {code: [str(dep) for dep in (item.get("depends_on") or [])] for code, item in by_code.items()}
    available = {str(path) for path in (baseline_files or set())}
    own = by_code.get(task_code) or {}
    available.update(str(path) for path in own.get("outputs") or [])
    available.update(str(path) for path in own.get("write_set") or [])
    seen: set[str] = set()

    def walk(code: str) -> None:
        if code in seen or code not in by_code:
            return
        seen.add(code)
        for dep in graph.get(code) or []:
            walk(dep)
            available.update(str(path) for path in (by_code.get(dep) or {}).get("outputs") or [])

    walk(task_code)
    return available


def business_assertion_errors(
    check: dict[str, Any],
    *,
    known_indexes: set[str],
    criterion_text: str = "",
) -> list[str]:
    errors: list[str] = []
    cmd = [str(part) for part in (check.get("cmd") or [])]
    if cmd and cmd[0] in _ALWAYS_SUCCESS:
        errors.append("错误业务断言: 永远成功的命令不能证明业务结果")
    criterion = str(check.get("from_criterion") or "")
    indexes = set(_AC_REF.findall(criterion))
    if indexes - known_indexes:
        errors.append("错误业务断言: 虚构了不存在的验收索引")
    elif not indexes and criterion_text and criterion_text not in criterion and criterion not in criterion_text:
        errors.append("错误业务断言: 验收条目没有保留批准原文")
    criteria = str(check.get("pass_criteria") or "")
    if "已经通过" in criteria or "测试已成功" in criteria:
        errors.append("错误业务断言: 不能声称命令已经运行成功")
    return errors


def _binding_graph(bindings: list[dict[str, Any]]) -> dict[str, set[str]]:
    graph = {str(item.get("task_code") or ""): set() for item in bindings}
    for item in bindings:
        graph.setdefault(str(item.get("task_code") or ""), set()).update(str(dep) for dep in item.get("depends_on") or [])
    return graph


def _ancestors(graph: dict[str, set[str]], code: str) -> set[str]:
    seen: set[str] = set()
    stack = list(graph.get(code) or [])
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        stack.extend(graph.get(current) or [])
    return seen


def _merge_package_retry(previous, output, modules, sources, indexes):
    """Freeze valid rows and individual AC owners across localized 04A retries."""
    proposals = {row.code: row for row in output.work_packages}
    assignments = {row.package_code: row for row in output.assignments}
    if (len(proposals) != len(output.work_packages)
            or len(assignments) != len(output.assignments)
            or set(proposals) != {row.code for row in previous.work_packages}
            or set(assignments) != set(proposals)):
        return ["04A 局部重试不得增删或重编号工作包，请沿用原有包和责任记录"]
    frozen = copy.deepcopy(previous)
    for row in frozen.work_packages:
        proposal = proposals[row.code]
        if row.module not in modules:
            row.module = proposal.module
        if not row.sources or not set(row.sources) <= sources:
            row.sources = proposal.sources
    owners = {ref: set() for ref in indexes}
    for row in frozen.assignments:
        for ref in row.acceptance_indexes:
            if ref in owners:
                owners[ref].add(row.package_code)
    fixed = {ref for ref, codes in owners.items() if len(codes) == 1}
    for row in frozen.assignments:
        kept = list(dict.fromkeys(ref for ref in row.acceptance_indexes if ref in fixed))
        proposed = assignments[row.package_code].acceptance_indexes
        row.acceptance_indexes = kept + [ref for ref in proposed if ref not in fixed]
    output.work_packages = frozen.work_packages
    output.assignments = frozen.assignments
    return []


def _normalize_serial_writes(bindings: list[TaskBinding]) -> None:
    """Only collapse intermediate publications when every writer is ordered."""
    graph = _binding_graph([row.model_dump() for row in bindings])
    if len(graph) != len(bindings) or any(not deps <= graph.keys() for deps in graph.values()):
        return
    ancestors = {code: _ancestors(graph, code) for code in graph}
    if any(code in parents for code, parents in ancestors.items()):
        return
    writers: dict[str, dict[str, TaskBinding]] = {}
    for row in bindings:
        for path in row.write_set:
            writers.setdefault(path, {})[row.task_code] = row
    for path, rows in writers.items():
        if len(rows) < 2:
            continue
        ordered = sorted(rows, key=lambda code: len(ancestors[code]))
        if any(a not in ancestors[b] for a, b in zip(ordered, ordered[1:])):
            continue
        final = rows[ordered[-1]]
        if path not in final.outputs:
            final.outputs.append(path)
        for index, code in enumerate(ordered):
            row = rows[code]
            if row is not final:
                row.outputs = [item for item in row.outputs if item != path]
            if index:
                # The explicit dependency already makes the previous revision available.
                row.local_inputs = [item for item in row.local_inputs if item != path]


def infer_file_providers(package: str, raw: list[TaskBinding], bindings: list[TaskBinding], registry: dict) -> None:
    """Infer only from original declarations; normalization can synthesize outputs."""
    graph = _binding_graph([row.model_dump() for row in raw])
    if len(graph) != len(raw) or any(not deps <= graph.keys() for deps in graph.values()):
        return
    parents = {code: _ancestors(graph, code) for code in graph}
    if any(code in ancestors for code, ancestors in parents.items()):
        return
    declared = {key for row in raw for key in row.provides}
    artifacts = registry.get("artifacts") or []
    if len({row["artifact_id"] for row in artifacts}) != len(artifacts):
        return
    for artifact in artifacts:
        key = artifact["artifact_id"]
        if key in declared or artifact["kind"] != "file" or artifact["provider_package"] != package:
            continue
        path = artifact["ref"]
        publishers = [row for row in bindings if path in row.outputs]
        if len(publishers) != 1:
            continue
        final = publishers[0]
        writers = {row.task_code for row in raw if path in row.write_set}
        if (writers - {final.task_code} <= parents[final.task_code]
                and any(row.task_code == final.task_code and path in row.write_set and path in row.outputs
                        for row in raw)):
            final.provides.append(key)


def _write_scope_errors(code, bindings, packages_output, limits) -> list[str]:
    ownership = {
        item.package_code: [str(Path(path.strip())) for path in item.write_ownership if path.strip()]
        for item in packages_output.assignments
    }
    maximum = int(limits.get("max_write_files") or 8)
    errors = []
    for row in bindings:
        task = f"{code}/{row['task_code']}"
        if len(row["write_set"]) > maximum:
            errors.append(f"{task} 写集文件超过 {maximum}")
        for path in row["write_set"]:
            if path != str(Path(path.strip())) or "\\" in path or path == ".":
                errors.append(f"{task} 请使用规范工作区相对路径: {path}")
                continue
            if any(v2._overlap_path(path, own) for own in ownership.get(code, [])):
                continue
            for owner, paths in ownership.items():
                if owner != code and any(v2._overlap_path(path, other) for other in paths):
                    errors.append(f"{task} 写入了其他工作包 {owner} 负责的路径 {path}，请通过交付清单消费")
    return errors


def binding_errors(
    *,
    package_code: str,
    assigned: list[dict[str, Any]],
    bindings: list[dict[str, Any]],
    registry: dict[str, Any],
) -> list[str]:
    errors: list[str] = []
    locals_ = [str(item["local_code"]) for item in assigned]
    if len(bindings) != len(locals_) or sorted(str(item.get("task_code") or "") for item in bindings) != sorted(locals_):
        errors.append(f"{package_code} 的绑定必须且只能覆盖每个本包任务一次")
    by_code = {str(item.get("task_code") or ""): item for item in bindings}
    graph = _binding_graph(bindings)
    try:
        TopologicalSorter({code: set(deps) for code, deps in graph.items()}).prepare()
    except CycleError:
        errors.append(f"{package_code} 本包任务依赖成环")
    artifacts = {str(row["artifact_id"]): row for row in registry.get("artifacts") or []}
    authorized = {
        artifact_id
        for artifact_id, row in artifacts.items()
        if row.get("provider_package") == package_code or package_code in (row.get("consumer_packages") or [])
    }
    produced: dict[str, str] = {}
    writers: dict[str, list[str]] = {}
    for code, binding in by_code.items():
        for path in binding.get("outputs") or []:
            text = str(path)
            if text in produced and produced[text] != code:
                errors.append(f"重复主责: {text} 由多个任务发布")
            produced[text] = code
    for code, binding in by_code.items():
        if code not in locals_:
            errors.append(f"{package_code} 绑定了未知任务 {code}")
            continue
        for dep in binding.get("depends_on") or []:
            dep_text = str(dep)
            if dep_text == code or not _LOCAL_CODE.match(dep_text) or dep_text not in by_code:
                errors.append(f"{package_code}/{code} 依赖无效: {dep_text}")
        write_set = [str(path) for path in binding.get("write_set") or []]
        outputs = [str(path) for path in binding.get("outputs") or []]
        if not write_set:
            errors.append(f"{package_code}/{code} 写集为空")
        if any(path not in write_set for path in outputs):
            errors.append(f"{package_code}/{code} 的 outputs 必须属于 write_set")
        for path in write_set:
            if not v2._is_clean_artifact_path(path):
                errors.append(f"非法路径: {path}")
            writers.setdefault(path, []).append(code)
        ancestors = _ancestors(graph, code)
        for path in binding.get("local_inputs") or []:
            text = str(path)
            if text in {"L1", "W1.outputs"} or text.endswith(".outputs") or _LOCAL_CODE.match(text) or re.match(r"^W\d+", text):
                errors.append(f"虚构输入: {package_code}/{code} 的 local_inputs 不能填写 {text}")
                continue
            owner = produced.get(text)
            if not owner or owner not in ancestors:
                errors.append(f"虚构输入: {text} 不是 {code} 的本包上游输出")
        for artifact_id in list(binding.get("provides") or []) + list(binding.get("consumes") or []):
            if artifact_id not in authorized or artifact_id not in artifacts:
                errors.append(f"{package_code}/{code} 使用了未获准的交付物 {artifact_id}")
        for artifact_id in binding.get("provides") or []:
            row = artifacts.get(str(artifact_id)) or {}
            if row.get("provider_package") != package_code:
                errors.append(f"{package_code}/{code} 无权提供 {artifact_id}")
            if row.get("kind") == "file" and row.get("ref") not in outputs:
                errors.append(f"{package_code}/{code} 提供文件 {row.get('ref')} 但未将其列入 outputs")
        for artifact_id in binding.get("consumes") or []:
            row = artifacts.get(str(artifact_id)) or {}
            if package_code not in (row.get("consumer_packages") or []):
                errors.append(f"越权消费者: {package_code}/{code} 无权消费 {artifact_id}")
    provider_tasks: dict[str, set[str]] = {}
    consumed = set()
    for code, binding in by_code.items():
        consumed.update(binding.get("consumes") or [])
        for artifact_id in binding.get("provides") or []:
            provider_tasks.setdefault(str(artifact_id), set()).add(code)
    for artifact_id in sorted(authorized):
        artifact = artifacts[artifact_id]
        if artifact.get("provider_package") == package_code and not provider_tasks.get(artifact_id):
            errors.append(f"{package_code} 缺少 {artifact_id} 的提供任务，请在最终交付任务的 provides 中登记")
        if package_code in (artifact.get("consumer_packages") or []) and artifact_id not in consumed:
            errors.append(f"{package_code} 缺少 {artifact_id} 的消费任务，请在实际接入任务的 consumes 中登记")
    for artifact_id, tasks in provider_tasks.items():
        if len(tasks) > 1:
            errors.append(f"重复主责: {artifact_id} 有多个最终提供任务")
    for path, codes in writers.items():
        unique = list(dict.fromkeys(codes))
        if len(unique) < 2:
            continue
        ordered = True
        for left in unique:
            for right in unique:
                if left == right:
                    continue
                if right not in _ancestors(graph, left) and left not in _ancestors(graph, right):
                    ordered = False
        if not ordered:
            errors.append(f"无序写同一文件: {path} ({'、'.join(unique)})")
            continue
        finals = [code for code in unique if all(other == code or other in _ancestors(graph, code) for other in unique)]
        if len(finals) != 1:
            errors.append(f"无法确定 {path} 的最终交付者")
            continue
        final = finals[0]
        for code in unique:
            outputs = [str(item) for item in (by_code.get(code) or {}).get("outputs") or []]
            if code != final and path in outputs:
                errors.append(f"{package_code}/{code}.outputs 应移除 {path}；唯一最终发布者为 {final}，中间修改用 depends_on 排序")
            if code == final and path not in outputs:
                errors.append(f"最终交付者 {final} 必须发布 {path}")
    return list(dict.fromkeys(errors))


def _placeholders(evidence):
    if evidence.get("authorized") is not True:
        return set()
    initial = v2.load_profile().get("initial_files", {})
    # Withhold template tests until evidence proves a change or the task rewrites them.
    verified = {row["path"]: row["content"] for row in evidence.get("evidence") or []
                if row.get("path") in initial and not row.get("truncated") and row.get("content")}
    return {path for path, template in initial.items()
            if path in evidence.get("files", []) and canonical_file(path) and "assert True" in template
            and verified.get(path, template) == template}


def _task_commands(code, bindings, baseline, context):
    written = files_available_at_completion(code, bindings)
    placeholders = set(context.get("placeholder_files", [])) - written
    return command_candidates(sorted(written | baseline), dict(context, placeholder_files=placeholders))


def acceptance_feasibility_errors(assigned: list[dict], bindings: list[dict], acceptance_index: list[dict],
                                  baseline_files: set[str], context: dict) -> list[str]:
    automatic = {row["index"] for row in acceptance_index if not row.get("manual")}
    errors = []
    for task in assigned:
        code = task["local_code"]
        files = files_available_at_completion(code, bindings, baseline_files)
        missing = unavailable_entries(files, context)
        if missing:
            for ac in sorted(automatic.intersection(task.get("acceptance_indexes") or [])):
                errors.append(f"{code} {ac} 完成时全部获准测试入口不可用，缺少文件: {', '.join(missing)}")
    return errors


def check_errors(
    *,
    package_code: str,
    assigned: list[dict[str, Any]],
    bindings: list[dict[str, Any]],
    checks: list[dict[str, Any]],
    registry: dict[str, Any],
    acceptance_index: list[dict[str, Any]],
    baseline_files: set[str] | None = None,
    placeholders: set[str] | None = None,
) -> list[str]:
    from app.tools.sandbox import split_simple_command

    errors: list[str] = []
    locals_ = [str(item["local_code"]) for item in assigned]
    if len(checks) != len(locals_) or sorted(str(item.get("task_code") or "") for item in checks) != sorted(locals_):
        errors.append(f"{package_code} 的验收必须且只能覆盖每个本包任务一次")
    by_intent = {str(item["local_code"]): item for item in assigned}
    by_binding = {str(item.get("task_code") or ""): item for item in bindings}
    by_check = {str(item.get("task_code") or ""): item for item in checks}
    known_indexes = {str(row.get("index") or "") for row in acceptance_index}
    manual_indexes = {str(row.get("index") or "") for row in acceptance_index if row.get("manual")}
    criterion_text = " ".join(str(row.get("text") or "") for row in acceptance_index)
    artifacts = {str(row["artifact_id"]): row for row in registry.get("artifacts") or []}
    for code in locals_:
        binding = by_binding.get(code) or {}
        check = by_check.get(code) or {}
        intent = by_intent.get(code) or {}
        available = files_available_at_completion(code, bindings, baseline_files)
        claimed = {str(path) for path in binding.get("local_inputs") or []}
        for artifact_id in binding.get("consumes") or []:
            ref = str((artifacts.get(str(artifact_id)) or {}).get("ref") or "")
            if ref:
                claimed.add(ref)
        acceptance = check.get("acceptance") or []
        if not acceptance:
            errors.append(f"{package_code}/{code} 验收检查为空")
        for item in acceptance:
            if not isinstance(item, dict):
                errors.append(f"{package_code}/{code} 验收检查格式错误")
                continue
            errors.extend(business_assertion_errors(item, known_indexes=known_indexes, criterion_text=criterion_text))
            try:
                parsed = AcceptanceCheck.model_validate(item)
            except ValidationError:
                errors.append(f"{package_code}/{code} 验收检查不符合 schema")
                continue
            task = TaskCard(
                code=code,
                title=str(intent.get("title") or code),
                parent=package_code,
                kind=intent.get("kind") or "impl",
                module=str(intent.get("module") or ""),
                sources=list(intent.get("sources") or ["F1"]),
                description=str(intent.get("description") or "检查"),
                inputs=[],
                write_set=list(binding.get("write_set") or ["README"]),
                outputs=list(binding.get("outputs") or []),
                acceptance=[parsed],
                depends_on=[],
                points=1,
                priority=intent.get("priority") or "P1",
                role=intent.get("role") or "coder",
            )
            errors.extend(check_task_acceptance(task))
            argv = split_simple_command(parsed.cmd)
            if argv[:1] in (["node"], ["nodejs"]) and any(
                arg.startswith(("-e", "-p", "--eval=", "--print=")) or arg in {"--eval", "--print"}
                for arg in argv[1:]):
                errors.append(f"{package_code}/{code} 禁止内联代码验收")
            refs = set(v2._file_refs_from_cmd(argv))
            withheld = (placeholders or set()) - files_available_at_completion(code, bindings)
            pytest = argv[:1] == ["pytest"] or argv[:3] in (["python", "-m", "pytest"], ["python3", "-m", "pytest"])
            discovery = pytest and not refs and bool(withheld) and not any(
                path.endswith("_test.py") or (path.endswith(".py") and path.rsplit("/", 1)[-1].startswith("test_"))
                for path in available - withheld)
            if (refs and refs <= withheld) or discovery:
                errors.append(f"{package_code}/{code} 模板占位测试缺少有效改写证据，不能证明业务")
            for raw, path, _selector in v2._acceptance_cmd_file_refs(argv):
                if path in available:
                    continue
                if path in claimed:
                    errors.append(f"inputs 不能冒充文件已存在: {package_code}/{code} {raw}")
                else:
                    errors.append(f"任务完成时文件尚不可用: {package_code}/{code} {raw}")
        related = set(intent.get("acceptance_indexes") or [])
        if related & manual_indexes and not [step for step in check.get("manual_steps") or [] if str(step).strip()]:
            errors.append(f"{package_code}/{code} 的人工验收缺少 manual_steps")
    return list(dict.fromkeys(errors))


def compose_package(
    *,
    package_code: str,
    intents: list[dict[str, Any]],
    bindings: list[dict[str, Any]],
    checks: list[dict[str, Any]],
    registry: dict[str, Any],
    identity_map: dict[str, str],
    acceptance_index: list[dict[str, Any]] | None = None,
    known_sources: set[str] | None = None,
    modules: set[str] | None = None,
    baseline_files: set[str] | None = None,
    package_module: str = "",
    placeholders: set[str] | None = None,
) -> tuple[PackageTasksOutput | None, list[str], dict[str, Any]]:
    errors: list[str] = []
    if intents and all(item.get("local_code") and item.get("global_code") for item in intents):
        assigned = [dict(item) for item in intents]
        mapping = {str(item["local_code"]): str(item["global_code"]) for item in assigned}
    else:
        assigned, mapping = assign_task_identities(package_code, intents)
    if identity_map:
        mapping = {**mapping, **dict(identity_map)}
        for item in assigned:
            if str(item.get("local_code") or "") in mapping:
                item["global_code"] = mapping[str(item["local_code"])]
    known = known_sources or set()
    module_codes = modules or set()
    for item in assigned:
        if module_codes and item.get("module") not in module_codes:
            errors.append(f"{package_code}/{item['local_code']} 模块无效: {item.get('module')}")
        if package_module and item.get("module") != package_module:
            errors.append(f"{package_code}/{item['local_code']} 模块与工作包不一致")
        if item.get("role") not in {"coder", "tester"}:
            errors.append(f"{package_code}/{item['local_code']} role 无效")
        sources = [str(source) for source in item.get("sources") or []]
        if not sources or any(source not in known for source in sources if known):
            errors.append(f"{package_code}/{item['local_code']} sources 无效: {sources}")
    errors.extend(binding_errors(package_code=package_code, assigned=assigned, bindings=bindings, registry=registry))
    errors.extend(
        check_errors(
            package_code=package_code,
            assigned=assigned,
            bindings=bindings,
            checks=checks,
            registry=registry,
            acceptance_index=acceptance_index or [],
            baseline_files=baseline_files,
            placeholders=placeholders,
        )
    )
    if errors:
        return None, list(dict.fromkeys(errors)), {}
    artifacts = {str(row["artifact_id"]): row for row in registry.get("artifacts") or []}
    by_binding = {str(item.get("task_code")): item for item in bindings}
    by_check = {str(item.get("task_code")): item for item in checks}
    tasks: list[PlanningTask] = []
    handoffs: list[PlanningHandoff] = []
    annotations: dict[str, Any] = {}
    for item in assigned:
        local = str(item["local_code"])
        binding = by_binding[local]
        check = by_check[local]
        inputs: list[str] = []
        for path in binding.get("local_inputs") or []:
            if path not in inputs:
                inputs.append(str(path))
        for artifact_id in binding.get("consumes") or []:
            ref = str(artifacts[str(artifact_id)]["ref"])
            if ref not in inputs:
                inputs.append(ref)
        tasks.append(
            PlanningTask(
                code=local,
                title=str(item["title"]),
                parent=package_code,
                kind=item["kind"],
                module=str(item["module"]),
                sources=list(item["sources"]),
                description=str(item["description"]),
                inputs=inputs,
                write_set=[str(path) for path in binding.get("write_set") or []],
                outputs=[str(path) for path in binding.get("outputs") or []],
                acceptance=[AcceptanceCheck.model_validate(entry) for entry in check.get("acceptance") or []],
                depends_on=[str(dep) for dep in binding.get("depends_on") or []],
                points=1,
                priority=item["priority"],
                role=item["role"],
            )
        )
        for artifact_id in binding.get("provides") or []:
            row = artifacts[str(artifact_id)]
            for consumer in row.get("consumer_packages") or []:
                handoffs.append(
                    PlanningHandoff(
                        artifact=str(row["ref"]),
                        task_code=local,
                        direction="provide",
                        other_package=str(consumer),
                        evidence=str(row.get("evidence") or row.get("purpose") or "跨包交付"),
                    )
                )
        for artifact_id in binding.get("consumes") or []:
            row = artifacts[str(artifact_id)]
            handoffs.append(
                PlanningHandoff(
                    artifact=str(row["ref"]),
                    task_code=local,
                    direction="consume",
                    other_package=str(row["provider_package"]),
                    evidence=str(row.get("evidence") or row.get("purpose") or "跨包消费"),
                )
            )
        annotations[str(item["global_code"])] = {
            "done": item.get("done") or "",
            "acceptance_indexes": list(item.get("acceptance_indexes") or []),
            "manual_steps": list(check.get("manual_steps") or []),
            "local_code": local,
        }
    output = PackageTasksOutput(status="ready", blockers=[], tasks=tasks, depends_on_packages=[], handoffs=handoffs)
    return output, [], {"identity_map": mapping, "annotations": annotations, "assigned": assigned}


def deferrable_artifact_refs(strategy: StrategyOutput, registry: dict[str, Any]) -> set[str]:
    ready = {
        contract.interface_code
        for contract in strategy.contracts
        if contract.start_condition == "约定已确定即可开工"
    }
    return {
        str(row.get("ref") or "")
        for row in registry.get("artifacts") or []
        if row.get("kind") == "interface" and row.get("ref") in ready
    }


def _target_id(salt: str, **parts: str) -> str:
    raw = salt + "|" + "|".join(f"{key}={value}" for key, value in sorted(parts.items()))
    return "TGT-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def build_catalog(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    salt = str(snapshot.get("catalog_salt") or snapshot.get("snapshot_token") or "v21")
    version = int(snapshot.get("current_plan_version") or snapshot.get("plan_version") or 1)
    rows: list[dict[str, Any]] = []
    for package_code, package in (snapshot.get("packages") or {}).items():
        substages = package.get("substages") or {}
        identity = package.get("identity") or {}
        checks = ((substages.get("05C") or {}).get("output") or {}).get("checks") or []
        for check in checks:
            if not isinstance(check, dict):
                continue
            local = str(check.get("task_code") or "")
            global_code = str(identity.get(local) or "")
            if not global_code:
                continue
            base_row = copy.deepcopy(check)
            rows.append(
                {
                    "target_id": _target_id(salt, package=package_code, substage="05C", object_id=global_code, field="acceptance"),
                    "plan_version": version,
                    "snapshot_token": snapshot.get("snapshot_token"),
                    "substage": "05C",
                    "package": package_code,
                    "object_id": global_code,
                    "local_code": local,
                    "mutable_fields": ["acceptance", "manual_steps"],
                    "base_digest": hash_artifact(base_row),
                    "base_row": base_row,
                    "authorized": global_code not in set(snapshot.get("executed_task_codes") or []),
                }
            )
        bindings = ((substages.get("05B") or {}).get("output") or {}).get("bindings") or []
        for binding in bindings:
            if not isinstance(binding, dict):
                continue
            local = str(binding.get("task_code") or "")
            global_code = str(identity.get(local) or "")
            if not global_code:
                continue
            base_row = copy.deepcopy(binding)
            rows.append(
                {
                    "target_id": _target_id(salt, package=package_code, substage="05B", object_id=global_code, field="binding"),
                    "plan_version": version,
                    "snapshot_token": snapshot.get("snapshot_token"),
                    "substage": "05B",
                    "package": package_code,
                    "object_id": global_code,
                    "local_code": local,
                    "mutable_fields": ["depends_on", "write_set", "outputs", "local_inputs", "provides", "consumes"],
                    "base_digest": hash_artifact(base_row),
                    "base_row": base_row,
                    "authorized": global_code not in set(snapshot.get("executed_task_codes") or []),
                }
            )
        history = package.get("identity_history") or []
        intents = ((substages.get("05A") or {}).get("output") or {}).get("tasks") or []
        for index, intent in enumerate(intents):
            ident = history[index] if index < len(history) else {}
            local = intent.get("local_code") or ident.get("local_code")
            global_code = identity.get(local)
            if not global_code or ident.get("global_code", global_code) != global_code:
                continue
            rows.append({
                "target_id": _target_id(salt, package=package_code, substage="05A", object_id=global_code, field="intent"),
                "plan_version": version,
                "snapshot_token": snapshot.get("snapshot_token"),
                "substage": "05A",
                "package": package_code,
                "object_id": global_code,
                "local_code": local,
                "intent_index": index,
                "mutable_fields": ["description", "done"],
                "base_digest": hash_artifact(intent),
                "base_row": copy.deepcopy(intent),
                "authorized": global_code not in set(snapshot.get("executed_task_codes") or []),
            })
    return rows


def public_catalog(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    hidden = {"base_row", "snapshot_token", "authorized"}
    return [{key: value for key, value in row.items() if key not in hidden} for row in rows if row["authorized"]]


def snapshot_from_controlled(
    controlled: dict[str, Any],
    *,
    design: DesignDoc | dict[str, Any],
    acceptance_index: list[dict[str, Any]] | None = None,
    salt: str = "c05",
) -> dict[str, Any]:
    """Build a v2.1 snapshot from a v2 controlled package/task fixture."""
    design_doc = design if isinstance(design, DesignDoc) else DesignDoc.model_validate(design)
    packages_output = PackagesOutput.model_validate(controlled["packages"])
    strategy = StrategyOutput.model_validate(controlled["strategy"])
    proposals = _proposals_from_handoffs(controlled.get("tasks") or {})
    registry, errors = build_registry(packages_output, strategy, proposals, None, design_doc, source="fixture")
    if registry is None:
        raise ValueError("夹具无法形成交付清单: " + "；".join(errors))
    artifacts = {str(row["ref"]): row for row in registry["artifacts"]}
    packages: dict[str, Any] = {}
    for package in packages_output.work_packages:
        task_output = (controlled.get("tasks") or {}).get(package.code) or {}
        tasks = list(task_output.get("tasks") or [])
        intents = []
        bindings = []
        checks = []
        identity: dict[str, str] = {}
        for position, task in enumerate(tasks, start=1):
            local = str(task.get("code") or f"L{position}")
            if not _LOCAL_CODE.match(local):
                local = f"L{position}"
            global_code = f"{package.code}-{int(local[1:]):02d}"
            identity[local] = global_code
            indexes = sorted(set(_AC_REF.findall(str((task.get("acceptance") or [{}])[0].get("from_criterion") or ""))))
            intents.append(
                {
                    "local_code": local,
                    "global_code": global_code,
                    "title": task.get("title") or local,
                    "description": task.get("description") or local,
                    "module": task.get("module") or package.module,
                    "sources": list(task.get("sources") or ["F1"]),
                    "kind": task.get("kind") or "impl",
                    "role": task.get("role") or "coder",
                    "priority": task.get("priority") or "P0",
                    "acceptance_indexes": indexes,
                    "done": task.get("done") or task.get("description") or "完成可观察结果",
                }
            )
            handoffs = [
                item
                for item in task_output.get("handoffs") or []
                if item.get("task_code") == task.get("code")
            ]
            provides = []
            consumes = []
            for handoff in handoffs:
                art = artifacts.get(str(handoff.get("artifact") or ""))
                if art is None:
                    continue
                if handoff.get("direction") == "provide":
                    provides.append(art["artifact_id"])
                elif handoff.get("direction") == "consume":
                    consumes.append(art["artifact_id"])
            local_outputs = {str(path) for path in task.get("outputs") or []}
            sibling_outputs = {
                str(path)
                for other in tasks
                if other is not task
                for path in other.get("outputs") or []
            }
            local_inputs = [
                str(path)
                for path in task.get("inputs") or []
                if str(path) in sibling_outputs and str(path) not in local_outputs
            ]
            bindings.append(
                {
                    "task_code": local,
                    "depends_on": [str(dep) for dep in task.get("depends_on") or [] if _LOCAL_CODE.match(str(dep))],
                    "write_set": [str(path) for path in task.get("write_set") or []],
                    "outputs": [str(path) for path in task.get("outputs") or []],
                    "local_inputs": local_inputs,
                    "provides": list(dict.fromkeys(provides)),
                    "consumes": list(dict.fromkeys(consumes)),
                }
            )
            checks.append(
                {
                    "task_code": local,
                    "acceptance": copy.deepcopy(task.get("acceptance") or []),
                    "manual_steps": [],
                }
            )
        packages[package.code] = {
            "status": "completed",
            "identity": identity,
            "substages": {
                "05A": {"status": "completed", "output": {"status": "ready", "blockers": [], "tasks": intents}},
                "05B": {"status": "completed", "output": {"status": "ready", "blockers": [], "bindings": bindings}},
                "05C": {"status": "completed", "output": {"status": "ready", "blockers": [], "checks": checks}},
            },
        }
    snapshot = {
        "plan_version": 1,
        "planning_protocol": "2.1",
        "snapshot_token": salt,
        "catalog_salt": salt,
        "registry": registry,
        "packages": packages,
        "reviews": {
            "product": {"status": "completed", "plan_version": 1, "output": {"verdict": "pass", "plan_version": 1}},
            "technical": {"status": "completed", "plan_version": 1, "output": {"verdict": "pass", "plan_version": 1}},
        },
        "acceptance_index": acceptance_index or [],
        "executed_task_codes": [],
    }
    snapshot["catalog"] = build_catalog(snapshot)
    return snapshot


def _proposals_from_handoffs(tasks_by_package: dict[str, Any]) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for package_code, payload in tasks_by_package.items():
        for handoff in payload.get("handoffs") or []:
            ref = str(handoff.get("artifact") or "")
            kind = "interface" if re.fullmatch(r"C\d+", ref) else "file"
            key = (kind, ref)
            row = grouped.setdefault(
                key,
                {
                    "kind": kind,
                    "ref": ref,
                    "provider_package": "",
                    "consumer_packages": [],
                    "purpose": f"跨包交付 {ref}",
                    "acceptance_indexes": [],
                    "evidence": str(handoff.get("evidence") or f"{ref} 的跨包使用"),
                },
            )
            if handoff.get("direction") == "provide":
                row["provider_package"] = package_code
            elif handoff.get("direction") == "consume" and package_code not in row["consumer_packages"]:
                row["consumer_packages"].append(package_code)
    return list(grouped.values())


def v21_controlled_payloads(controlled: dict[str, Any], *, design: DesignDoc | dict[str, Any]) -> dict[str, Any]:
    """Split a v2 controlled fixture into v2.1 substage replies."""
    design_doc = design if isinstance(design, DesignDoc) else DesignDoc.model_validate(design)
    packages_output = PackagesOutput.model_validate(controlled["packages"])
    strategy = StrategyOutput.model_validate(controlled["strategy"])
    proposals = _proposals_from_handoffs(controlled.get("tasks") or {})
    registry, errors = build_registry(packages_output, strategy, proposals, None, design_doc, source="fixture")
    if registry is None:
        raise ValueError("无法适配受控夹具: " + "；".join(errors))
    by_package_art: dict[str, dict[str, str]] = {}
    for row in registry["artifacts"]:
        by_package_art.setdefault(str(row["ref"]), {})
    ref_to_id = {str(row["ref"]): str(row["artifact_id"]) for row in registry["artifacts"]}
    payloads: dict[str, Any] = {
        "understanding": copy.deepcopy(controlled.get("understanding")),
        "strategy": copy.deepcopy(controlled.get("strategy")),
        "packages": copy.deepcopy(controlled.get("packages")),
        "artifacts": {"status": "ready", "blockers": [], "artifacts": proposals},
    }
    if "product_review" in controlled:
        payloads["product_review"] = copy.deepcopy(controlled["product_review"])
    if "technical_review" in controlled:
        payloads["technical_review"] = copy.deepcopy(controlled["technical_review"])
    for package_code, task_output in (controlled.get("tasks") or {}).items():
        intents = []
        bindings = []
        checks = []
        for position, task in enumerate(task_output.get("tasks") or [], start=1):
            local = str(task.get("code") or f"L{position}")
            if not _LOCAL_CODE.match(local):
                local = f"L{position}"
            indexes = sorted(set(_AC_REF.findall(str((task.get("acceptance") or [{}])[0].get("from_criterion") or ""))))
            intents.append(
                {
                    "title": task.get("title") or local,
                    "description": task.get("description") or local,
                    "module": task.get("module"),
                    "sources": list(task.get("sources") or ["F1"]),
                    "kind": task.get("kind") or "impl",
                    "role": task.get("role") or "coder",
                    "priority": task.get("priority") or "P0",
                    "acceptance_indexes": indexes,
                    "done": task.get("done") or task.get("description") or "完成可观察结果",
                }
            )
            provides = []
            consumes = []
            for handoff in task_output.get("handoffs") or []:
                if handoff.get("task_code") != task.get("code"):
                    continue
                artifact_id = ref_to_id.get(str(handoff.get("artifact") or ""))
                if not artifact_id:
                    continue
                if handoff.get("direction") == "provide":
                    provides.append(artifact_id)
                elif handoff.get("direction") == "consume":
                    consumes.append(artifact_id)
            sibling_outputs = {
                str(path)
                for other in task_output.get("tasks") or []
                if other is not task
                for path in other.get("outputs") or []
            }
            bindings.append(
                {
                    "task_code": local,
                    "depends_on": [str(dep) for dep in task.get("depends_on") or [] if _LOCAL_CODE.match(str(dep))],
                    "write_set": [str(path) for path in task.get("write_set") or []],
                    "outputs": [str(path) for path in task.get("outputs") or []],
                    "local_inputs": [str(path) for path in task.get("inputs") or [] if str(path) in sibling_outputs],
                    "provides": list(dict.fromkeys(provides)),
                    "consumes": list(dict.fromkeys(consumes)),
                }
            )
            checks.append({"task_code": local, "acceptance": copy.deepcopy(task.get("acceptance") or []), "manual_steps": []})
        payloads[f"intents:{package_code}"] = {"status": "ready", "blockers": [], "tasks": intents}
        payloads[f"bindings:{package_code}"] = {"status": "ready", "blockers": [], "bindings": bindings}
        payloads[f"acceptance:{package_code}"] = {"status": "ready", "blockers": [], "checks": checks}
    return payloads


def _operation_for(substage: str, package: str = "") -> str:
    base = {
        "04A": "planning_v2_packages",
        "04B": "planning_v2_artifacts",
        "05A": "planning_v2_intents",
        "05B": "planning_v2_bindings",
        "05C": "planning_v2_acceptance",
        "08": "planning_v2_repair",
        "PATCH": "planning_v2_patch",
    }[substage]
    if package and substage in {"05A", "05B", "05C", "PATCH"}:
        return f"{base}:{package}"
    return base


def _charge_budget(state: dict[str, Any], result: dict[str, Any], *, substage: str) -> None:
    budget = state.get("repair_budget")
    if not isinstance(budget, dict):
        return
    amount = int(result.get("format_retries") or 0) + int(result.get("validation_retries") or 0)
    if result.get("upstream_issue"):
        amount += 1
    if amount:
        from app.discussion.planning_v2_1_repair import consume_repair_budget

        consume_repair_budget(budget, amount, reason="model_retry", substage=substage)


def _remaining_retries(state: dict[str, Any], limits: dict[str, Any]) -> tuple[int, int]:
    budget = state.get("repair_budget")
    configured_format = int(limits.get("format_retries") or 2)
    configured_validation = int(limits.get("validation_retries") or 2)
    if not isinstance(budget, dict):
        return configured_format, configured_validation
    remaining = max(0, int(budget.get("limit") or 0) - int(budget.get("used") or 0))
    format_retries = min(configured_format, remaining)
    validation_retries = min(configured_validation, max(0, remaining - format_retries))
    return format_retries, validation_retries


async def _invoke_substage(
    *,
    bench: Any,
    run: Any,
    record: Any,
    state: dict[str, Any],
    prompts: PlanningV21PromptBundle,
    leader: Any,
    substage: str,
    material: dict[str, Any],
    validate,
    limits: dict[str, Any],
    repository_evidence: dict[str, Any],
    package: str = "",
    object_id: str = "",
    feedback: list[str] | None = None,
    shared_budget: bool = False,
) -> dict[str, Any]:
    schema = STAGE_OUTPUT_MODELS[substage]
    issue = state.get("upstream_feedback", {}).get(f"{package}:{substage}")
    if issue:
        material = {**material, "upstream_feedback": issue}
    captured = capture_freeze(state, repository_evidence)
    session_id = str(getattr(record, "session_id", "") or state.get("session_id") or "")
    digest = v2._stage_digest(f"{substage}:{package}:{object_id}", state["manifest_digest"], material | {"validation_feedback": list(feedback or [])})
    key = resume_key(
        session_id=session_id,
        protocol="2.1",
        substage=substage,
        package=package,
        object_id=object_id,
        input_digest=digest,
    )
    existing = None
    if package:
        existing = ((state.get("packages") or {}).get(package) or {}).get("substages", {}).get(substage)
    else:
        existing = (state.get("substages") or {}).get(substage)
    if (
        isinstance(existing, dict)
        and existing.get("status") in {"completed", "blocked"}
        and existing.get("input_digest") == digest
        and not feedback
    ):
        return existing
    if shared_budget:
        format_retries, validation_retries = _remaining_retries(state, limits)
        if format_retries + validation_retries <= 0 and int((state.get("repair_budget") or {}).get("used") or 0) > 0:
            return {"status": "failed", "errors": ["局部校验预算已用尽"], "failed_reason": "budget", "output": None}
    else:
        format_retries = int(limits.get("format_retries") or 2)
        validation_retries = int(limits.get("validation_retries") or 2)
    result = await v2._call_stage(
        bench=bench,
        session_id=record.session_id,
        role_ctx=leader,
        stage_code=substage,
        prompts=prompts,
        material={**material, "plan_version": int(state.get("current_plan_version") or 1)},
        schema_cls=schema,
        validate=validate,
        format_retries=format_retries,
        validation_retries=validation_retries,
        timeout=float(limits.get("planning_stage_timeout_s") or v2.DEFAULT_TIMEOUT_SECONDS),
        operation=_operation_for(substage, package),
        initial_feedback=feedback,
    )
    result["input_digest"] = digest
    result["resume_key"] = key
    output = result.get("output") if isinstance(result.get("output"), dict) else {}
    if output.get("upstream_issue") and not output.get("status"):
        result["status"] = "upstream"
        result["source_stage"] = substage
        result["upstream_issue"] = output.get("upstream_issue")
    if shared_budget:
        _charge_budget(state, result, substage=substage)
    state.setdefault("call_log", []).append(
        {
            "substage": substage,
            "package": package,
            "object_id": object_id,
            "operation": _operation_for(substage, package),
            "status": result.get("status"),
            "attempts": result.get("attempts") or 0,
        }
    )
    if not commit_substage(
        state,
        substage,
        result,
        captured,
        package=package,
        object_id=object_id,
        repository_evidence=repository_evidence,
    ):
        return result
    v2._save_progress(bench, run, state)
    return result


def _status_of(output: Any) -> str:
    if not isinstance(output, dict):
        return ""
    if output.get("upstream_issue") and not output.get("status"):
        return "upstream"
    return str(output.get("status") or "")


async def run_planning_v2_1(
    bench: Any,
    run: Any,
    record: Any,
    *,
    spec: SpecDoc,
    design: DesignDoc,
    rewrite: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute or resume planning v2.1. Old v2 state is never overwritten."""
    existing = run.artifacts.get("planning_v2") if isinstance(run.artifacts.get("planning_v2"), dict) else None
    refusal = refuse_protocol_upgrade(existing, "2.1")
    if refusal:
        return {
            "status": "blocked",
            "stage": "02",
            "errors": [refusal],
            "blockers": v2.blockers_from_errors("02", [refusal]),
            "summary": {"planning_version": 2, "planning_protocol": "2.1", "status": "blocked", "message": refusal},
            "plan_version": int((existing or {}).get("current_plan_version") or 1),
            "manifest_digest": (existing or {}).get("manifest_digest") or "",
        }
    snapshot = await v2._build_planning_manifest_snapshot(bench, run, record, spec=spec, design=design, protocol="2.1")
    limits = snapshot["limits"]
    prompts = snapshot["prompts"]
    leader = snapshot["leader"]
    reviewers = snapshot["reviewers"]
    repository_evidence = snapshot["repository_evidence"]
    if repository_evidence.get("authorized") is not True:
        repository_evidence = {
            "authorized": False, "status": "unknown", "version": "unknown:unauthorized",
            "files": [], "evidence": [], "note": "未授权读取用户仓库，仓库状态未知。",
        }
    acceptance_index = v2.build_acceptance_index(spec, record)
    manifest = snapshot["manifest"]
    manifest_digest = snapshot["manifest_digest"]
    replan_requested = bool((rewrite or {}).get("replan_current_config"))
    if existing and existing.get("planning_protocol") == "2.1":
        stored_digest = existing.get("manifest_digest") or v2._manifest_digest(existing.get("manifest") or {})
        if stored_digest != manifest_digest and not replan_requested:
            conflict = v2._freeze_conflict_payload(
                existing.get("manifest") or {},
                manifest,
                manifest_digest,
                stored_digest=stored_digest,
                previous_status=str(existing.get("status") or ""),
            )
            message = v2._freeze_conflict_message(conflict)
            existing["status"] = "blocked"
            existing["errors"] = [message]
            existing["blockers"] = v2.blockers_from_errors("02", [message])
            existing["message"] = message
            existing["freeze_conflict"] = conflict
            v2._save_progress(bench, run, existing)
            return {
                "status": "blocked",
                "stage": "02",
                "errors": [message],
                "blockers": existing["blockers"],
                "summary": v2._summary(existing),
                "plan_version": int(existing.get("current_plan_version") or 1),
                "manifest_digest": stored_digest,
            }
        state = existing
        if stored_digest != manifest_digest and replan_requested:
            state["current_plan_version"] = int(state.get("current_plan_version") or 1) + 1
            state["stages"] = {}
            state["packages"] = {}
            state["substages"] = {}
            state["reviews"] = {}
            state["registry"] = {}
            state["repair_round"] = 0
            state["manifest"] = manifest
            state["manifest_digest"] = manifest_digest
    else:
        state = v2._empty_state(manifest, acceptance_index, limits)
        state["versions"][str(state["current_plan_version"])] = {
            "plan_version": 1,
            "created_at": v2._now_iso(),
            "acceptance_index": copy.deepcopy(acceptance_index),
            "stages": {},
            "program_validation": {"ok": False, "errors": [], "warnings": []},
            "reviews": {},
            "repair_diff": {},
        }
    state["planning_protocol"] = "2.1"
    state["planning_version"] = 2
    state["session_id"] = str(getattr(record, "session_id", "") or "")
    state["manifest"] = manifest
    state["manifest_digest"] = manifest_digest
    state["acceptance_index"] = acceptance_index
    state["status"] = "running"
    state["message"] = "Leader 正在按 v2.1 流程生成任务计划"
    if not state.get("snapshot_token"):
        state["snapshot_token"] = hashlib.sha256(manifest_digest.encode("utf-8")).hexdigest()[:16]
    run.artifacts["planning_v2"] = state
    v2._save_progress(bench, run, state)
    extra_sources = v2._extra_sources(record)
    command_context = v2._command_context()
    placeholders = _placeholders(repository_evidence)
    check_context = dict(command_context, placeholder_files=sorted(placeholders))
    known_sources = set(v2._known_plan_sources(spec, design, extra_sources))
    modules = {item.code for item in design.modules}
    baseline_files = {
        item for item in (repository_evidence.get("files") or []) if canonical_file(item)
    } if repository_evidence.get("authorized") is True else set()

    def finish_summary() -> dict[str, Any]:
        summary = v2._summary(state)
        summary["planning_protocol"] = "2.1"
        return summary

    try:
        gaps = v2.design_gap_errors(spec, design)
        if gaps:
            return v2._block_result(
                state=state,
                bench=bench,
                run=run,
                status="blocked",
                stage="02",
                blockers=gaps,
                errors=[f"设计缺少需求承接: {gap['requirement_code']}" for gap in gaps],
                message="设计规格缺少对应能力，规划已暂停且未生成可确认计划",
            )
        while True:
            plan_version = int(state["current_plan_version"])
            # 02 and 03 stay on the v2 contracts and prompts.
            if (state.get("stages") or {}).get("02", {}).get("status") != "completed":
                material_02 = {
                    "upstream_feedback": state.get("upstream_feedback", {}).get(":02"),
                    **v2._spec_design_material(spec, design, record),
                    "acceptance_index": acceptance_index,
                    "repository_evidence": repository_evidence,
                    "unknowns_note": "未授权仓库时仓库状态未知，不得声称仓库为空或已有实现",
                }
                result_02 = await v2._run_analysis_stage(
                    bench=bench,
                    run=run,
                    record=record,
                    state=state,
                    stage_code="02",
                    prompts=prompts,
                    leader=leader,
                    material=material_02,
                    validate=lambda output: v2.validate_understanding(output, acceptance_index=acceptance_index, spec=spec, design=design),
                    limits=limits,
                )
                if result_02.get("stale"):
                    return v2._stale_stage_result(state, "02")
                if result_02.get("status") != "completed":
                    return v2._block_result(
                        state=state,
                        bench=bench,
                        run=run,
                        status="blocked" if result_02.get("status") == "blocked" else "failed",
                        stage="02",
                        blockers=v2._blocked_from_stage("02", result_02),
                        errors=list(result_02.get("errors") or ["项目理解未通过"]),
                        message="项目理解与需求核对未通过",
                    )
            if (state.get("stages") or {}).get("03", {}).get("status") != "completed":
                understanding = UnderstandingOutput.model_validate(state["stages"]["02"]["output"])
                material_03 = {
                    "upstream_feedback": state.get("upstream_feedback", {}).get(":03"),
                    **v2._spec_design_material(spec, design, record),
                    "acceptance_index": acceptance_index,
                    "understanding": understanding.model_dump(),
                    "repository_evidence": repository_evidence,
                    "execution_constraints": command_context,
                    "capacity_points": int(limits.get("capacity_points") or 600),
                }
                result_03 = await v2._run_analysis_stage(
                    bench=bench,
                    run=run,
                    record=record,
                    state=state,
                    stage_code="03",
                    prompts=prompts,
                    leader=leader,
                    material=material_03,
                    validate=lambda output: v2.validate_strategy(
                        output,
                        acceptance_index=acceptance_index,
                        spec=spec,
                        design=design,
                        repository_evidence=repository_evidence,
                    ),
                    limits=limits,
                )
                if result_03.get("stale"):
                    return v2._stale_stage_result(state, "03")
                if result_03.get("status") != "completed":
                    return v2._block_result(
                        state=state,
                        bench=bench,
                        run=run,
                        status="blocked" if result_03.get("status") == "blocked" else "failed",
                        stage="03",
                        blockers=v2._blocked_from_stage("03", result_03),
                        errors=list(result_03.get("errors") or ["技术策略未通过"]),
                        message="技术分析与协作策略未通过",
                    )
            understanding = UnderstandingOutput.model_validate(state["stages"]["02"]["output"])
            strategy = StrategyOutput.model_validate(state["stages"]["03"]["output"])
            if (state.get("stages") or {}).get("04A", {}).get("status") != "completed":
                material_04a = {
                    **v2._spec_design_material(spec, design, record),
                    "allowed_modules": sorted(modules),
                    "allowed_sources": sorted(known_sources),
                    "acceptance_index": acceptance_index,
                    "understanding": understanding.model_dump(),
                    "strategy": strategy.model_dump(),
                    "repository_evidence": repository_evidence,
                    "package_count_limits": {
                        "min": int(limits.get("min_work_packages") or 3),
                        "max": int(limits.get("max_work_packages") or 10),
                    },
                }

                frozen_04a = None

                def validate_04a(output: PackagesOutputV21) -> list[str]:
                    nonlocal frozen_04a
                    if output.upstream_issue is not None:
                        return []
                    if blockers_disguise_format(output.blockers):
                        return ["格式或结构错误不能写成业务阻塞；请修正本步输出，或在无权修改上游时只返回 upstream_issue"]
                    if frozen_04a and output.status == "ready":
                        issues = _merge_package_retry(
                            frozen_04a, output, modules, known_sources,
                            [row["index"] for row in acceptance_index],
                        )
                        if issues:
                            return issues
                    try:
                        packages = PackagesOutput.model_validate(output.model_dump(exclude={"upstream_issue"}, exclude_none=True))
                    except ValidationError as exc:
                        return [f"04A 无法转换为工作包协议: {exc.errors()[0].get('msg', '')}"]
                    errors = v2.validate_packages(
                        packages,
                        acceptance_index=acceptance_index,
                        spec=spec,
                        design=design,
                        extra_sources=extra_sources,
                        min_packages=int(limits.get("min_work_packages") or 3),
                        max_packages=int(limits.get("max_work_packages") or 10),
                    )
                    if output.status == "ready" and errors and all(
                        any(marker in error for marker in (
                            "所属模块无效", "来源不存在", "缺少来源", "不存在的验收索引",
                            "acceptance_indexes 重复列出", "验收索引被多个", "验收标准遗漏最终",
                        )) for error in errors
                    ):
                        frozen_04a = copy.deepcopy(output)
                        errors.insert(0, "已冻结有效字段和唯一归属。只修错误 module、sources 或尚未唯一分配的 AC。")
                    return errors

                result_04a = await _invoke_substage(
                    bench=bench,
                    run=run,
                    record=record,
                    state=state,
                    prompts=prompts,
                    leader=leader,
                    substage="04A",
                    material=material_04a,
                    validate=validate_04a,
                    limits=limits,
                    repository_evidence=repository_evidence,
                )
                if result_04a.get("stale"):
                    return v2._stale_stage_result(state, "04")
                if result_04a.get("status") == "upstream":
                    routed = _route_upstream(state, result_04a, limits)
                    if routed.get("stop"):
                        return v2._block_result(state=state, bench=bench, run=run, status="failed", stage="04", blockers=v2.blockers_from_errors("04", routed["errors"]), errors=routed["errors"], message=routed["errors"][0])
                    continue
                if result_04a.get("status") != "completed":
                    return v2._block_result(
                        state=state,
                        bench=bench,
                        run=run,
                        status="blocked" if result_04a.get("status") == "blocked" else "failed",
                        stage="04",
                        blockers=v2._blocked_from_stage("04", result_04a),
                        errors=list(result_04a.get("errors") or ["划分工作包未通过"]),
                        message="划分工作包未通过",
                    )
            package_payload = dict(state["stages"]["04A"]["output"])
            package_payload.pop("upstream_issue", None)
            packages_output = PackagesOutput.model_validate(package_payload)
            if (state.get("stages") or {}).get("04B", {}).get("status") != "completed" or state.get("regenerate_04b"):
                derived = derive_artifacts(packages_output, strategy)
                if state.get("upstream_feedback", {}).get(":04B"):
                    derived = None
                if derived is not None:
                    registry, registry_errors = build_registry(
                        packages_output, strategy, derived, state.get("registry"), design, source="program"
                    )
                    if registry is None:
                        return v2._block_result(state=state, bench=bench, run=run, status="failed", stage="04", blockers=v2.blockers_from_errors("04", registry_errors), errors=registry_errors, message="程序无法确定跨包交付清单")
                    state["registry"] = registry
                    state.setdefault("stages", {})["04B"] = {
                        "status": "completed",
                        "stage": "04B",
                        "source": "program",
                        "output": {"status": "ready", "blockers": [], "artifacts": registry["artifacts"]},
                        "input_digest": v2._stage_digest("04B", manifest_digest, {"source": "program", "derived": derived}),
                    }
                    state["substages"] = state.get("substages") or {}
                    state["substages"]["04B"] = state["stages"]["04B"]
                else:
                    material_04b = {
                        "packages": packages_output.model_dump(),
                        "strategy": strategy.model_dump(),
                        "design_interfaces": [item.model_dump() for item in design.interfaces],
                        "acceptance_index": acceptance_index,
                        "artifact_rule": "assignments.deliverables 是自然语言成果描述，不是 artifact.ref。ref 只能是已批准接口编号或一个规范工作区相对路径。",
                    }

                    def validate_04b(output: ArtifactsOutputV21) -> list[str]:
                        if output.upstream_issue is not None:
                            return []
                        if blockers_disguise_format(output.blockers):
                            return ["格式或结构错误不能写成业务阻塞；请修正本步输出，或只返回 upstream_issue"]
                        if output.status == "blocked":
                            return [] if output.blockers else ["status=blocked 时必须列出 blockers"]
                        proposals = [item.model_dump() for item in output.artifacts]
                        _registry, errors = build_registry(packages_output, strategy, proposals, state.get("registry"), design)
                        return errors

                    result_04b = await _invoke_substage(
                        bench=bench,
                        run=run,
                        record=record,
                        state=state,
                        prompts=prompts,
                        leader=leader,
                        substage="04B",
                        material=material_04b,
                        validate=validate_04b,
                        limits=limits,
                        repository_evidence=repository_evidence,
                    )
                    if result_04b.get("stale"):
                        return v2._stale_stage_result(state, "04")
                    if result_04b.get("status") == "upstream":
                        routed = _route_upstream(state, result_04b, limits)
                        if routed["stop"]:
                            return v2._block_result(
                                state=state, bench=bench, run=run, status="failed", stage="04",
                                blockers=v2.blockers_from_errors("04", routed["errors"]),
                                errors=routed["errors"], message=routed["errors"][0],
                            )
                        continue
                    if result_04b.get("status") != "completed":
                        return v2._block_result(
                            state=state,
                            bench=bench,
                            run=run,
                            status="blocked" if result_04b.get("status") == "blocked" else "failed",
                            stage="04",
                            blockers=v2._blocked_from_stage("04", result_04b),
                            errors=list(result_04b.get("errors") or ["交付清单未通过"]),
                            message="跨包交付清单未通过",
                        )
                    proposals = list((result_04b.get("output") or {}).get("artifacts") or [])
                    registry, registry_errors = build_registry(packages_output, strategy, proposals, state.get("registry"), design)
                    if registry is None:
                        return v2._block_result(state=state, bench=bench, run=run, status="failed", stage="04", blockers=v2.blockers_from_errors("04", registry_errors), errors=registry_errors, message="交付清单校验未通过")
                    state["registry"] = registry
                state.pop("regenerate_04b", None)
                state["stages"]["04"] = {
                    "status": "completed",
                    "stage": "04",
                    "output": packages_output.model_dump(),
                    "artifacts": copy.deepcopy(state["registry"]["artifacts"]),
                }
            registry = state["registry"]
            regenerate = set(state.get("regenerate_packages") or [])
            package_records: dict[str, Any] = dict(state.get("packages") or {})

            async def run_package(package) -> dict[str, Any]:
                code = package.code
                record_ = package_records.get(code) if isinstance(package_records.get(code), dict) else {}
                if (
                    code not in regenerate
                    and record_.get("status") == "completed"
                    and (record_.get("substages") or {}).get("05C", {}).get("status") == "completed"
                    and not record_.get("needs_recompose")
                ):
                    reused = copy.deepcopy(record_)
                    reused["reused"] = True
                    reused["plan_version"] = plan_version
                    return reused
                if record_.get("needs_recompose") and (record_.get("substages") or {}).get("05C", {}).get("status") == "completed":
                    recomposed = _recompose_stored_package(
                        code,
                        record_,
                        registry=registry,
                        acceptance_index=acceptance_index,
                        known_sources=known_sources,
                        modules=modules,
                        baseline_files=baseline_files,
                        package_module=package.module,
                        placeholders=placeholders,
                    )
                    if recomposed.get("status") != "completed":
                        return recomposed
                    recomposed["reused"] = True
                    recomposed["plan_version"] = plan_version
                    recomposed["needs_recompose"] = False
                    return recomposed
                assignment = next(item for item in packages_output.assignments if item.package_code == code)
                related = [
                    row
                    for row in registry.get("artifacts") or []
                    if row.get("provider_package") == code or code in (row.get("consumer_packages") or [])
                ]
                package_index = [row for row in acceptance_index if row["index"] in assignment.acceptance_indexes]
                verification = verification_context(
                    code,
                    [item.model_dump() for item in packages_output.assignments],
                    [item.model_dump() for item in strategy.verification],
                    acceptance_index,
                )
                related_indexes = {
                    *verification["owned_indexes"],
                    *verification["supporting_indexes"],
                }
                base_material = {
                    "allowed_sources": sorted(known_sources),
                    "package": package.model_dump(),
                    "package_code": code,
                    "assignment": assignment.model_dump(),
                    "acceptance_index": [
                        row for row in acceptance_index if row["index"] in related_indexes
                    ],
                    "owned_indexes": verification["owned_indexes"],
                    "supporting_indexes": verification["supporting_indexes"],
                    "verification_by_index": verification["verification_by_index"],
                    "acceptance_catalog": {
                        "read_only": True,
                        "non_claim": True,
                        "note": "全局只读验收索引目录，仅用于核对已登记编号；不代表本包认领或最终验收责任。",
                        "rows": copy.deepcopy(acceptance_index),
                    },
                    "strategy_contracts": [item.model_dump() for item in strategy.contracts],
                    "artifacts": related,
                    "limits": {
                        "max_tasks_per_package": int(limits.get("max_tasks_per_package") or 25),
                        "max_write_files": int(limits.get("max_write_files") or 8),
                    },
                    "repair_feedback": (state.get("repair_feedback") or {}).get(code) or [],
                }
                result_a = await _invoke_substage(
                    bench=bench,
                    run=run,
                    record=record,
                    state=state,
                    prompts=prompts,
                    leader=leader,
                    substage="05A",
                    package=code,
                    material=base_material,
                    validate=lambda output: _validate_intents(output, package_module=package.module, known_sources=known_sources, modules=modules, acceptance_index=acceptance_index, max_tasks=int(limits.get("max_tasks_per_package") or 25)),
                    limits=limits,
                    repository_evidence=repository_evidence,
                    feedback=list((state.get("repair_feedback") or {}).get(code) or []) or None,
                    shared_budget=code in regenerate,
                )
                if result_a.get("status") != "completed":
                    return {**result_a, "package": code}
                previous_identity = list((record_.get("identity_history") or []))
                assigned, mapping = assign_task_identities(code, list(result_a["output"].get("tasks") or []), previous_identity)
                for item in assigned:
                    item["global_code"] = mapping[item["local_code"]]
                numbered = []
                for item in assigned:
                    row = {key: value for key, value in item.items() if key not in {"local_code", "global_code"}}
                    row["task_code"] = item["local_code"]
                    numbered.append(row)
                # Include supporting tasks whose AC is owned by another package.
                referenced = {ac for task in numbered for ac in task.get("acceptance_indexes", [])}
                automatic = {a["index"]: a for a in acceptance_index if not a.get("manual")
                             and (a["index"] in referenced or a in package_index)}
                result_b = await _invoke_substage(
                    bench=bench,
                    run=run,
                    record=record,
                    state=state,
                    prompts=prompts,
                    leader=leader,
                    substage="05B",
                    package=code,
                    material={**base_material, "tasks": numbered, **binding_context(code, related, baseline_files),
                              **check_context, "automatic_acceptance": list(automatic.values()),
                              "automatic_indexes_by_task": {
                                  task["task_code"]: [ac for ac in task.get("acceptance_indexes", []) if ac in automatic]
                                  for task in numbered
                              },
                              "task_verification_context": task_verification_context(numbered, verification),
                              "test_file_patterns": test_file_patterns(check_context)},
                    validate=lambda output: _validate_bindings(
                        output, package_code=code, assigned=assigned, registry=registry,
                        packages_output=packages_output, limits=limits,
                        acceptance_index=acceptance_index, baseline_files=baseline_files, context=check_context,
                    ),
                    limits=limits,
                    repository_evidence=repository_evidence,
                    shared_budget=code in regenerate,
                )
                if result_b.get("status") != "completed":
                    return {**result_b, "package": code}
                bindings = list(result_b["output"].get("bindings") or [])
                planned = {
                    item["local_code"]: files_available_at_completion(item["local_code"], bindings, set())
                    for item in assigned
                }
                available = {key: sorted(files | baseline_files) for key, files in planned.items()}
                result_c = await _invoke_substage(
                    bench=bench,
                    run=run,
                    record=record,
                    state=state,
                    prompts=prompts,
                    leader=leader,
                    substage="05C",
                    package=code,
                    material={
                        **base_material,
                        "tasks": numbered,
                        "bindings": bindings,
                        "files_available_at_completion": available,
                        "baseline_files": sorted(baseline_files),
                        "planned_files_by_task": {key: sorted(files) for key, files in planned.items()},
                        "task_verification_context": task_verification_context(numbered, verification),
                        **check_context,
                        "command_candidates_by_task": {
                            key: _task_commands(key, bindings, baseline_files, check_context) for key in available
                        },
                    },
                    validate=lambda output, assigned=assigned, bindings=bindings: _validate_checks(
                        output,
                        package_code=code,
                        assigned=assigned,
                        bindings=bindings,
                        registry=registry,
                        acceptance_index=acceptance_index,
                        baseline_files=baseline_files,
                        placeholders=placeholders,
                    ),
                    limits=limits,
                    repository_evidence=repository_evidence,
                    shared_budget=code in regenerate,
                )
                if result_c.get("status") != "completed":
                    return {**result_c, "package": code}
                composed, compose_errs, meta = compose_package(
                    package_code=code,
                    intents=assigned,
                    bindings=bindings,
                    checks=list(result_c["output"].get("checks") or []),
                    registry=registry,
                    identity_map=mapping,
                    acceptance_index=acceptance_index,
                    known_sources=known_sources,
                    modules=modules,
                    baseline_files=baseline_files,
                    package_module=package.module,
                    placeholders=placeholders,
                )
                if composed is None:
                    return {"status": "failed", "package": code, "errors": compose_errs, "output": None}
                return {
                    "status": "completed",
                    "package": code,
                    "plan_version": plan_version,
                    "identity": mapping,
                    "identity_history": [
                        {
                            "local_code": item["local_code"],
                            "global_code": item["global_code"],
                            "title": item["title"],
                            "module": item["module"],
                            "kind": item["kind"],
                            "role": item["role"],
                        }
                        for item in assigned
                    ],
                    "substages": {
                        "05A": result_a,
                        "05B": result_b,
                        "05C": result_c,
                    },
                    "output": composed.model_dump(),
                    "annotations": meta.get("annotations") or {},
                    "reused": False,
                    "errors": [],
                }

            pending = {}
            for package in packages_output.work_packages:
                pending[package.code] = run_package(package)
            outcome = await v2._run_concurrent(
                pending, concurrency=int(limits.get("parallel_packages") or 4),
                is_blocked=lambda item: item.get("status") not in {"completed", "upstream"},
            )
            for code, result in (outcome.results or {}).items():
                if result.get("status") == "upstream":
                    partial = state.get("packages", {}).get(code, {})
                    package_records[code] = {**partial, **result}
                else:
                    package_records[code] = result
            state["packages"] = package_records
            state["regenerate_packages"] = []
            state["repair_feedback"] = {}
            failure = outcome.failure
            if failure is None and outcome.error is None:
                returns = sorted(
                    (code for code, item in outcome.results.items() if item.get("status") == "upstream"),
                    key=lambda code: (package_records[code]["upstream_issue"]["stage"], code),
                )
                for code in returns:
                    routed = _route_upstream(state, package_records[code], limits)
                    if routed["stop"]:
                        failure = code
                        package_records[code]["errors"] = routed["errors"]
                        break
                    if not package_records[code]["upstream_issue"]["stage"].startswith("05"):
                        # The new global contract supersedes all package-local feedback.
                        break
                if returns and failure is None:
                    continue
            if failure is not None or outcome.error is not None:
                failed = package_records.get(str(failure)) or {}
                errors = list(failed.get("errors") or [str(outcome.error or "任务拆解未通过")])
                return v2._block_result(
                    state=state,
                    bench=bench,
                    run=run,
                    status="blocked" if failed.get("status") == "blocked" else "failed",
                    stage="05",
                    blockers=v2._blocked_from_stage("05", failed) if failed else v2.blockers_from_errors("05", errors),
                    errors=errors,
                    message=f"工作包 {failure or ''} 任务组装未通过",
                )
            package_outputs = {code: PackageTasksOutput.model_validate(item.get("output") or {}) for code, item in package_records.items()}
            identity_map = {code: dict(item.get("identity") or {}) for code, item in package_records.items()}
            annotations: dict[str, Any] = {}
            for item in package_records.values():
                annotations.update(item.get("annotations") or {})
            state["task_annotations"] = annotations
            graph, meta, program_errors = v2.assemble_plan(
                packages_output=packages_output,
                package_outputs=package_outputs,
                spec=spec,
                design=design,
                acceptance_index=acceptance_index,
                extra_sources=extra_sources,
                capacity_points=int(limits.get("capacity_points") or 600),
                max_points_per_task=int(limits.get("max_points_per_task") or 8),
                repository_evidence=repository_evidence,
                identity_map=identity_map,
                deferrable_artifacts=deferrable_artifact_refs(strategy, registry),
            )
            program_errors = list(dict.fromkeys(program_errors))
            leaked = _execution_leaks(graph)
            program_errors.extend(leaked)
            program_validation = {"ok": not program_errors, "errors": program_errors, "findings": v2._program_findings(program_errors), "warnings": []}
            state["program_validation"] = program_validation
            state["task_graph"] = graph.model_dump()
            state["stages"]["05"] = {"status": "completed" if not program_errors else "failed", "stage": "05", "plan_version": plan_version}
            version_state = v2._current_version_state(state)
            version_state.update(
                {
                    "work_packages": [item.model_dump() for item in packages_output.work_packages],
                    "assignments": [item.model_dump() for item in packages_output.assignments],
                    "handoffs": copy.deepcopy(meta.get("handoffs") or []),
                    "task_mapping": identity_map,
                    "task_annotations": annotations,
                    "task_graph": graph.model_dump(),
                    "registry": copy.deepcopy(registry),
                }
            )
            v2._sync_stage_state(state)
            v2._save_progress(bench, run, state)
            if program_errors:
                repair_result = await _repair_and_apply(
                    bench=bench,
                    run=run,
                    record=record,
                    state=state,
                    prompts=prompts,
                    leader=leader,
                    spec=spec,
                    design=design,
                    acceptance_index=acceptance_index,
                    understanding=understanding,
                    strategy=strategy,
                    packages_output=packages_output,
                    graph=graph,
                    meta=meta,
                    program_validation=program_validation,
                    reviews={},
                    limits=limits,
                    repository_evidence=repository_evidence,
                    program_errors=program_errors,
                )
                if repair_result.get("return"):
                    return repair_result["return"]
                continue
            review_result = await _run_reviews(
                bench=bench,
                run=run,
                record=record,
                state=state,
                prompts=prompts,
                reviewers=reviewers,
                spec=spec,
                design=design,
                acceptance_index=acceptance_index,
                packages_output=packages_output,
                graph=graph,
                meta=meta,
                strategy=strategy,
                understanding=understanding,
                program_validation=program_validation,
                repository_evidence=repository_evidence,
                command_context=command_context,
                limits=limits,
                annotations=annotations,
            )
            if review_result.get("return"):
                return review_result["return"]
            combined = review_result["combined"]
            if combined == "pass":
                state["status"] = "passed"
                state["blocked_stage"] = ""
                state["final_plan_version"] = plan_version
                state["message"] = "双评审通过同一计划版本，等待人工确认 PLAN"
                version_state = v2._current_version_state(state)
                version_state["status"] = "passed"
                version_state["task_graph"] = graph.model_dump()
                version_state["reviews"] = copy.deepcopy(state.get("reviews") or {})
                version_state["storage_path"] = v2._persist_version_file(bench, run, state, plan_version)
                v2._sync_stage_state(state)
                v2._save_progress(bench, run, state)
                return {
                    "status": "passed",
                    "stage": "",
                    "graph": graph,
                    "plan_version": plan_version,
                    "summary": finish_summary(),
                    "manifest_digest": state["manifest_digest"],
                    "meta": meta,
                    "state": state,
                }
            if combined == "escalate":
                decisions = v2._escalation_decisions(state["reviews"].get("product") or {}, state["reviews"].get("technical") or {})
                errors = [item.get("detail") or "评审要求人工裁决" for item in decisions]
                return v2._block_result(state=state, bench=bench, run=run, status="needs_human", stage="08", blockers=v2.blockers_from_errors("08", errors), errors=errors, message="评审要求人工裁决，已停止自动返修", user_decisions=decisions)
            repair_result = await _repair_and_apply(
                bench=bench,
                run=run,
                record=record,
                state=state,
                prompts=prompts,
                leader=leader,
                spec=spec,
                design=design,
                acceptance_index=acceptance_index,
                understanding=understanding,
                strategy=strategy,
                packages_output=packages_output,
                graph=graph,
                meta=meta,
                program_validation=program_validation,
                reviews=state.get("reviews") or {},
                limits=limits,
                repository_evidence=repository_evidence,
                program_errors=[],
            )
            if repair_result.get("return"):
                return repair_result["return"]
            continue
    except Exception as exc:  # noqa: BLE001
        message = str(exc) if exc.__class__.__name__ == "ValidationFailed" else f"规划生成失败（{type(exc).__name__}: {exc}）"
        return v2._block_result(state=state, bench=bench, run=run, status="failed", stage=state.get("blocked_stage") or "02", blockers=v2.blockers_from_errors("02", [message]), errors=[message], message="任务计划生成失败")


def _execution_leaks(graph) -> list[str]:
    errors = []
    for task in graph.tasks:
        blob = " ".join([task.code, *task.inputs, *task.depends_on, *task.outputs])
        if "ART-" in blob or re.search(r"\bL\d+\b", " ".join(task.depends_on)):
            errors.append(f"{task.code} 仍包含未解析的 ART 或本包编号")
        for handoff_text in task.inputs:
            if str(handoff_text).startswith("ART-"):
                errors.append(f"{task.code} 输入仍是交付物编号 {handoff_text}")
    return errors


def _route_upstream(state, result, limits) -> dict[str, Any]:
    issue = result.get("upstream_issue") or {}
    source = result.get("source_stage")
    package = result.get("package", "")
    stage = str(issue.get("stage") or "")
    order = ["02", "03", "04A", "04B", "05A", "05B", "05C"]
    if source not in order or stage not in order[:order.index(source)]:
        return {"stop": True, "errors": [f"非法上游退回: {source} → {stage}"]}
    limit = int(limits.get("validation_retries", 2))
    if len(state.get("upstream_fingerprints", [])) >= limit:
        return {"stop": True, "errors": ["上游退回预算已用尽"]}
    if not note_upstream(state, {**issue, "package": package}):
        return {"stop": True, "errors": ["相同的 upstream_issue 已退回过，停止以避免绕过预算"]}
    local = stage.startswith("05")
    key = f"{package if local else ''}:{stage}"
    state.setdefault("upstream_feedback", {})[key] = {**issue, "from": source, "package": package}
    if local:
        record = state["packages"][package]
        if source == "05C" and stage == "05B":
            prior = record.get("substages", {}).get(stage, {})
            if prior.get("status") == "completed":
                state["upstream_feedback"][key]["previous_bindings"] = copy.deepcopy(
                    prior["output"]["bindings"])
        for step in order[order.index(stage):]:
            record.get("substages", {}).pop(step, None)
            if step != stage:
                state["upstream_feedback"].pop(f"{package}:{step}", None)
    else:
        _invalidate_from(state, stage)
    return {"stop": False, "errors": []}


def _invalidate_from(state: dict[str, Any], stage: str) -> None:
    order = ["02", "03", "04A", "04B", "05A", "05B", "05C"]
    if stage not in order:
        return
    start = order.index(stage)
    for code in order[start:]:
        (state.get("stages") or {}).pop(code, None)
        (state.get("substages") or {}).pop(code, None)
    if start <= order.index("04B"):
        state["packages"] = {}
        state["registry"] = {}
        state["upstream_feedback"] = {
            key: value for key, value in state.get("upstream_feedback", {}).items()
            if key.startswith(":") and key[1:] in order[:start + 1]
        }


def _validate_intents(output, *, package_module: str, known_sources: set[str], modules: set[str], acceptance_index: list[dict[str, Any]], max_tasks: int) -> list[str]:
    if getattr(output, "upstream_issue", None) is not None:
        return []
    if blockers_disguise_format(getattr(output, "blockers", []) or []):
        return ["格式错误不能写成业务阻塞"]
    if output.status == "blocked":
        return [] if output.blockers else ["status=blocked 时必须列出 blockers"]
    errors = []
    known_indexes = {row["index"] for row in acceptance_index}
    if not output.tasks:
        errors.append("任务意图为空")
    if len(output.tasks) > max_tasks:
        errors.append(f"任务数量超过上限 {max_tasks}")
    for task in output.tasks:
        if task.module != package_module or task.module not in modules:
            errors.append(f"任务模块 {task.module} 与当前工作包不一致")
        if any(source not in known_sources for source in task.sources):
            errors.append(f"sources 含未批准编号: {task.sources}")
        if any(index not in known_indexes for index in task.acceptance_indexes):
            errors.append(f"acceptance_indexes 含未知索引: {task.acceptance_indexes}")
    return errors


def _validate_bindings(output, *, package_code: str, assigned: list[dict[str, Any]],
                       registry: dict[str, Any], packages_output, limits, acceptance_index=None,
                       baseline_files=None, context=None) -> list[str]:
    if getattr(output, "upstream_issue", None) is not None:
        return []
    if blockers_disguise_format(getattr(output, "blockers", []) or []):
        return ["本包内的写入顺序、交付物引用或字段错误必须在本步修正，不能写成 status=blocked。请保留唯一最终发布者，并用 depends_on 串行其余写入后重新输出完整 ready 结果。"]
    if output.status == "blocked":
        return [] if output.blockers else ["status=blocked 时必须列出 blockers"]
    raw = copy.deepcopy(output.bindings)
    compiled = copy.deepcopy(raw)
    _normalize_serial_writes(compiled)
    infer_file_providers(package_code, raw, compiled, registry)
    bindings = [item.model_dump() for item in compiled]
    errors = binding_errors(
        package_code=package_code, assigned=assigned, bindings=bindings, registry=registry,
    ) + _write_scope_errors(package_code, bindings, packages_output, limits)
    if not errors:
        errors = acceptance_feasibility_errors(assigned, bindings, acceptance_index or [], baseline_files or set(), context or {})
    if not errors:
        output.bindings = compiled
    return errors


def _validate_checks(output, *, package_code: str, assigned, bindings, registry, acceptance_index, baseline_files, placeholders=None) -> list[str]:
    if getattr(output, "upstream_issue", None) is not None:
        return []
    if blockers_disguise_format(getattr(output, "blockers", []) or []):
        return ["格式错误不能写成业务阻塞"]
    if output.status == "blocked":
        return [] if output.blockers else ["status=blocked 时必须列出 blockers"]
    return check_errors(
        package_code=package_code,
        assigned=assigned,
        bindings=bindings,
        checks=[item.model_dump() for item in output.checks],
        placeholders=placeholders,
        registry=registry,
        acceptance_index=acceptance_index,
        baseline_files=baseline_files,
    )


async def _run_reviews(bench, run, record, state, prompts, reviewers, spec, design, acceptance_index, packages_output, graph, meta, strategy, understanding, program_validation, repository_evidence, command_context, limits, annotations) -> dict[str, Any]:
    plan_version = int(state["current_plan_version"])
    task_by_code = {task.code: task for task in graph.tasks}
    review_results = dict(state.get("reviews") or {})
    assignments = [item.model_dump() for item in packages_output.assignments]
    verification_rows = [item.model_dump() for item in strategy.verification]
    package_verification = {
        assignment["package_code"]: verification_context(
            assignment["package_code"], assignments, verification_rows, acceptance_index
        )
        for assignment in assignments
    }
    current_bindings: dict[str, list[dict[str, Any]]] = {}
    for package in packages_output.work_packages:
        record_pkg = (state.get("packages") or {}).get(package.code) or {}
        bindings_output = (((record_pkg.get("substages") or {}).get("05B") or {}).get("output") or {})
        rows = bindings_output.get("bindings") if isinstance(bindings_output, dict) else []
        current_bindings[package.code] = copy.deepcopy(list(rows or []))
    baseline_files = {
        item for item in (repository_evidence.get("files") or []) if canonical_file(item)
    } if repository_evidence.get("authorized") is True else set()
    review_command_context = dict(command_context)
    review_command_context["placeholder_files"] = sorted(
        set(command_context.get("placeholder_files") or []) | _placeholders(repository_evidence)
    )
    task_verification: dict[str, dict[str, Any]] = {}
    available_files_by_task: dict[str, list[str]] = {}
    command_candidates_by_task: dict[str, list[list[str]]] = {}
    for task in graph.tasks:
        annotation = annotations.get(task.code) or {}
        package_code = str(task.parent or "")
        local_code = str(annotation.get("local_code") or "")
        if not package_code or not local_code:
            continue
        task_rows = [{
            "task_code": task.code,
            "acceptance_indexes": annotation.get("acceptance_indexes") or [],
        }]
        task_verification.update(task_verification_context(task_rows, package_verification.get(package_code) or {}))
        bindings = current_bindings.get(package_code) or []
        available_files_by_task[task.code] = sorted(files_available_at_completion(local_code, bindings, baseline_files))
        command_candidates_by_task[task.code] = _task_commands(local_code, bindings, baseline_files, review_command_context)
    coros = {}
    for role_key, stage_code, schema_cls, validator in (
        ("product", "06", ProductReviewOutput, v2.validate_product_review),
        ("technical", "07", TechnicalReviewOutput, v2.validate_technical_review),
    ):
        role_ctx = reviewers[role_key]
        material = v2._review_material(
            stage_code=stage_code,
            plan_version=plan_version,
            spec=spec,
            design=design,
            record=record,
            acceptance_index=acceptance_index,
            packages_output=packages_output,
            graph=graph,
            meta={**meta, "task_annotations": annotations},
            strategy_output=strategy,
            understanding_output=understanding,
            program_validation=program_validation,
            repository_evidence=repository_evidence,
            command_context=command_context,
        )
        material["task_annotations"] = annotations
        material["verification_context"] = copy.deepcopy(package_verification)
        material["task_verification_context"] = copy.deepcopy(task_verification)
        material["bindings_by_package"] = copy.deepcopy(current_bindings)
        material["available_files_by_task"] = copy.deepcopy(available_files_by_task)
        material["command_candidates_by_task"] = copy.deepcopy(command_candidates_by_task)
        if state.get("behavior_requirements"):
            material["behavior_requirements"] = state["behavior_requirements"]
        if state.get("evidence_note"):
            material["prior_evidence"] = state.get("evidence_note")
        digest = v2._stage_digest(stage_code, state["manifest_digest"], material | {"validation_feedback": []})
        existing = review_results.get(role_key)
        if isinstance(existing, dict) and existing.get("status") == "completed" and existing.get("plan_version") == plan_version and existing.get("input_digest") == digest:
            continue

        def make_review(rk=role_key, sc=stage_code, rc=role_ctx, mat=dict(material), cls=schema_cls, val=validator, dg=digest):
            async def run_review() -> dict[str, Any]:
                result = await v2._call_stage(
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
                        **({"task_by_code": task_by_code} if sc == "07" else {"acceptance_index": acceptance_index, "task_by_code": task_by_code}),
                    ),
                    format_retries=int(limits.get("format_retries") or 2),
                    validation_retries=int(limits.get("validation_retries") or 2),
                    timeout=float(limits.get("planning_review_timeout_s") or v2.DEFAULT_TIMEOUT_SECONDS),
                    operation=f"planning_v2_{sc}_{rk}",
                )
                v2._normalize_review_finding_ids((result or {}).get("output"), rk)
                result.update({"reviewer_role": rk, "plan_version": plan_version, "input_digest": dg, "finished_at": v2._now_iso()})
                if int(state.get("current_plan_version") or 1) != plan_version:
                    result["stale"] = True
                    return result
                review_results[rk] = result
                state["reviews"] = review_results
                v2._save_progress(bench, run, state)
                return result

            return run_review()

        coros[role_key] = make_review()
    if coros:
        outcome = await v2._run_concurrent(coros, concurrency=2, is_blocked=lambda item: item.get("status") != "completed")
        if outcome.error is not None:
            return {"return": v2._block_result(state=state, bench=bench, run=run, status="failed", stage="06", blockers=v2.blockers_from_errors("06", [str(outcome.error)]), errors=[str(outcome.error)], message="计划评审调用失败")}
    state["reviews"] = review_results
    combined = v2.combine_review_verdicts(review_results.get("product") or {}, review_results.get("technical") or {})
    state["reviews"]["combined"] = {
        "verdict": combined,
        "plan_version": plan_version,
        "product_verdict": ((review_results.get("product") or {}).get("output") or {}).get("verdict") if isinstance((review_results.get("product") or {}).get("output"), dict) else "",
        "technical_verdict": ((review_results.get("technical") or {}).get("output") or {}).get("verdict") if isinstance((review_results.get("technical") or {}).get("output"), dict) else "",
    }
    v2._sync_stage_state(state)
    v2._save_progress(bench, run, state)
    if combined == "incomplete":
        errors = ["两份评审未同时有效完成"]
        return {"return": v2._block_result(state=state, bench=bench, run=run, status="blocked", stage="06", blockers=v2.blockers_from_errors("06", errors), errors=errors, message="两份评审未同时有效完成，不能确认计划")}
    return {"combined": combined}


def patch_choices(task_code: str, bindings: list[dict], baseline_files: set[str], context: dict) -> dict:
    graph = _binding_graph(bindings)
    if task_code not in graph:
        raise ValueError("补丁目标不在本包")
    return {
        "allowed_dependencies": sorted(key for key in graph
                                       if key != task_code and task_code not in _ancestors(graph, key)),
        "available_files": sorted(files_available_at_completion(task_code, bindings, baseline_files)),
        "command_candidates": _task_commands(task_code, bindings, baseline_files, context),
    }


async def _repair_and_apply(bench, run, record, state, prompts, leader, spec, design, acceptance_index, understanding, strategy, packages_output, graph, meta, program_validation, reviews, limits, repository_evidence, program_errors) -> dict[str, Any]:
    if int(state.get("repair_round") or 0) >= int(limits.get("max_repair_rounds") or 2):
        return {
            "return": v2._block_result(
                state=state,
                bench=bench,
                run=run,
                status="needs_human",
                stage="08",
                blockers=v2.blockers_from_errors("08", ["自动返修已达上限"]),
                errors=["自动返修已达上限，不能自动批准"],
                message="自动返修已达上限，需人工处理",
            )
        }
    limit = int(limits.get("format_retries") or 2) + int(limits.get("validation_retries") or 2)
    state["repair_budget"] = new_repair_budget(limit, round_index=int(state.get("repair_round") or 0) + 1)
    catalog = build_catalog(state)
    state["catalog"] = catalog
    material = v2._repair_material(
        plan_version=int(state["current_plan_version"]),
        spec=spec,
        design=design,
        record=record,
        acceptance_index=acceptance_index,
        understanding_output=understanding,
        strategy_output=strategy,
        packages_output=packages_output,
        graph=graph,
        meta=meta,
        program_validation=program_validation,
        reviews=reviews,
        allowed_scope={
            "targets": public_catalog(catalog),
            "note": "只能从 target_catalog 复制 target_id。提及保留对象不能把该对象变成修改目标。不要填写 restart_stage 或 affected_packages。",
        },
    )
    material["target_catalog"] = public_catalog(catalog)
    material["task_annotations"] = state.get("task_annotations", {})
    material["artifact_registry"] = state.get("registry", {}).get("artifacts", [])
    linked = {}
    for row in catalog:
        linked.setdefault(row["object_id"], {})[row["substage"]] = row["base_row"]
    material["task_context"] = linked
    package_codes = [item.code for item in packages_output.work_packages]
    task_codes = [task.code for task in graph.tasks]

    def validate_08(output: RepairOutputV21) -> list[str]:
        if output.base_version != int(state["current_plan_version"]):
            return ["返修基线版本与当前计划版本不一致"]
        if blockers_disguise_format(output.blockers):
            return ["格式错误不能写成业务阻塞"]
        by_id = {row["target_id"]: row for row in catalog}
        errors: list[str] = []
        if output.status == "evidence_only" and program_errors:
            errors.append("程序错误必须修复，不得用反证跳过")
        if any(item.disposition == "已有证据" and not item.evidence.strip() for item in output.resolutions):
            errors.append("已有证据必须给出具体依据")
        if output.status != "blocked":
            resolved = {item.opinion_id for item in output.resolutions}
            if {item.opinion_id for item in output.rechecks} != resolved:
                errors.append("rechecks 必须逐一覆盖 resolutions 的意见编号，不能引用其他意见")
        seen_targets = set()
        for change in output.changes:
            row = by_id.get(change.target_id)
            if change.target_id in seen_targets:
                errors.append("同一 target_id 的修改必须合为一条指令")
            seen_targets.add(change.target_id)
            if row is None or not row["authorized"]:
                errors.append(f"changes 使用了目录外目标 {change.target_id}")
            elif change.object_id != row["object_id"]:
                errors.append(f"object_id 与目录不一致: {change.object_id}")
        # Cover finding ids without using the v2 free-text package expander.
        dummy = RepairOutput.model_construct(
            base_version=output.base_version,
            status="blocked" if output.status == "blocked" else "ready",
            resolutions=output.resolutions,
            restart_stage="05",
            affected_packages=[],
            changes=[],
            rechecks=output.rechecks,
            blockers=output.blockers,
        )
        for message in v2.validate_repair(
            dummy,
            plan_version=int(state["current_plan_version"]),
            reviews=reviews,
            package_codes=package_codes,
            task_codes=task_codes,
            acceptance_index=acceptance_index,
            program_errors=program_errors,
        ):
            if "restart_stage" in message or "affected_packages" in message:
                continue
            if output.status != "blocked" and "changes 不能为空" in message:
                continue
            errors.append(message)
        if output.status == "ready" and not output.changes:
            errors.append("ready 必须给出授权目标上的 changes")
        return list(dict.fromkeys(errors))

    result = await _invoke_substage(
        bench=bench,
        run=run,
        record=record,
        state=state,
        prompts=prompts,
        leader=leader,
        substage="08",
        material=material,
        validate=validate_08,
        limits=limits,
        repository_evidence=repository_evidence,
        shared_budget=True,
    )
    if result.get("stale"):
        return {"return": v2._stale_stage_result(state, "08")}
    if result.get("status") != "completed":
        return {"return": v2._block_result(state=state, bench=bench, run=run, status="failed" if result.get("status") != "blocked" else "needs_human", stage="08", blockers=v2._blocked_from_stage("08", result), errors=list(result.get("errors") or ["返修失败"]), message="计划返修未完成")}
    repair = RepairOutputV21.model_validate(result.get("output") or {})
    if is_escalation(repair):
        return {"return": v2._block_result(state=state, bench=bench, run=run, status="needs_human", stage="08", blockers=[item.model_dump() for item in repair.blockers] or v2.blockers_from_errors("08", ["需要人工裁决"]), errors=["计划返修需要人工裁决"], message="计划返修需要人工裁决，未自动重新生成")}
    targeted = targeted_packages_from_changes(repair, catalog)
    state["repair_round"] = int(state.get("repair_round") or 0) + 1
    if repair.status == "evidence_only":
        note = accept_evidence_only(repair)
        state["evidence_note"] = note
        state["reviews"] = {}
        state["current_plan_version"] = int(state["current_plan_version"]) + 1
        state["repair"] = {"targeted_packages": [], "restart_stage": "06", "evidence_only": True, "round": state["repair_round"]}
        v2._current_version_state(state)
        return {}
    by_id = {row["target_id"]: row for row in catalog}
    patch_grants = sorted(
        [(by_id[change.target_id], change) for change in repair.changes],
        key=lambda pair: pair[0]["substage"],
    )
    row_types = {"05A": TaskIntent, "05B": TaskBinding, "05C": TaskChecks}
    replies = []
    grants = []
    baseline = {p for p in repository_evidence.get("files") or [] if canonical_file(p)} \
        if repository_evidence.get("authorized") is True else set()
    context = dict(v2._command_context(), placeholder_files=sorted(_placeholders(repository_evidence)))
    behavior = copy.deepcopy(state.get("behavior_requirements", {}))
    for target in sorted({g["object_id"] for g, _ in patch_grants}):
        rows = linked[target]
        indexes = rows.get("05A", {}).get("acceptance_indexes", [])
        behavior[target] = {
            "approved": [row for row in acceptance_index if row["index"] in indexes],
            "previous_acceptance": rows.get("05C", {}).get("acceptance", []),
            "changes": [item.model_dump() for item in repair.changes if item.object_id == target],
            "prior": behavior.get(target),
            "rule": "逐项核对必须保留、新增、明确取代。未明确取代的旧行为必须保留；同一验收编号不能证明语义完整。遗漏须驳回。",
        }
    pending = copy.deepcopy({g["package"]: state["packages"][g["package"]]["substages"]["05B"]["output"]["bindings"]
                             for g, _ in patch_grants})
    for grant, change in patch_grants:
        local = grant["base_row"].get("task_code") or grant["local_code"]
        bindings = pending[grant["package"]]
        patch_material = {
            **patch_choices(local, bindings, baseline, context),
            "behavior_requirements": behavior,
            "package_code": grant["package"],
            "base_version": grant["plan_version"],
            "target_id": grant["target_id"],
            "base_digest": grant["base_digest"],
            "base_row": grant["base_row"],
            "mutable_fields": grant["mutable_fields"],
            "change_requirement": change.change_requirement,
            "must_keep": change.must_keep,
            "original_issue": change.original_issue,
            "substage": grant["substage"],
            "object_id": grant["object_id"],
            "task_context": linked[grant["object_id"]],
            "related_changes": [item.model_dump() for item in repair.changes if item.object_id == grant["object_id"]],
            "pending_replacements": [
                {"substage": prior["substage"], "fields": reply["replacements"]}
                for prior, reply in zip(grants, replies) if prior["object_id"] == grant["object_id"]
            ],
            "acceptance_index": acceptance_index,
            "artifact_registry": material["artifact_registry"],
            "execution_constraints": v2._command_context(),
            "package_bindings": copy.deepcopy(bindings),
            "row_schema": row_types[grant["substage"]].model_json_schema(),
        }

        def validate_patch(output, grant=grant) -> list[str]:
            if output.upstream_issue is not None:
                return []
            trial = apply_patches(state, [(grant, output.model_dump(exclude_none=True))])
            return [] if trial.get("ok") else list(trial.get("errors") or ["补丁未通过"])

        patch_result = await _invoke_substage(
            bench=bench,
            run=run,
            record=record,
            state=state,
            prompts=prompts,
            leader=leader,
            substage="PATCH",
            package=grant["package"],
            object_id=grant["target_id"],
            material=patch_material,
            validate=validate_patch,
            limits=limits,
            repository_evidence=repository_evidence,
            shared_budget=True,
        )
        if patch_result.get("stale"):
            return {"return": v2._stale_stage_result(state, "08")}
        if patch_result.get("upstream_issue"):
            issue = patch_result["upstream_issue"]
            errors = [f"{issue['stage']}/{issue['object_id']}: {issue['missing']}（{issue['impact']}）"]
            return {"return": v2._block_result(
                state=state, bench=bench, run=run, status="failed", stage="08",
                blockers=v2.blockers_from_errors("08", errors), errors=errors,
                message="补丁所需修改超出本轮授权，已保留原计划",
            )}
        if patch_result.get("status") != "completed":
            return {"return": v2._block_result(state=state, bench=bench, run=run, status="failed", stage="08", blockers=v2.blockers_from_errors("08", patch_result.get("errors") or ["补丁失败"]), errors=list(patch_result.get("errors") or ["补丁失败"]), message="授权字段替换失败，已保留原计划")}
        grants.append(grant)
        replies.append(patch_result.get("output") or {})
        if grant["substage"] == "05B":
            next(row for row in bindings if row["task_code"] == local).update(replies[-1]["replacements"])
    if grants:
        before_snapshot = {
            "packages": copy.deepcopy(state.get("packages") or {}),
            "registry": copy.deepcopy(state.get("registry") or {}),
        }
        applied = apply_patches(state, list(zip(grants, replies)))
        if not applied.get("ok"):
            return {"return": v2._block_result(state=state, bench=bench, run=run, status="failed", stage="08", blockers=v2.blockers_from_errors("08", applied.get("errors") or ["补丁被拒绝"]), errors=list(applied.get("errors") or []), message="候选修改未通过，已保留原计划")}
        scope = impact(before_snapshot, applied["snapshot"], state.get("registry"))
        if not scope.get("safe"):
            return {"return": v2._block_result(state=state, bench=bench, run=run, status="needs_human", stage="08", blockers=v2.blockers_from_errors("08", [scope.get("reason") or "影响范围无法判断"]), errors=[scope.get("reason") or "影响范围无法判断"], message="修改范围无法安全判断，未自动全量重做")}
        candidate = applied["snapshot"]
        patched_packages = {grant["package"] for grant in grants}
        try:
            errors = _preflight_candidate(
                candidate, patched_packages, packages_output, spec, design, strategy,
                acceptance_index, v2._extra_sources(record), limits, repository_evidence,
            )
        except (ValidationError, ValueError) as exc:
            errors = [f"候选任务协议错误: {exc}"]
        if errors:
            return {"return": v2._block_result(
                state=state, bench=bench, run=run, status="failed", stage="08",
                blockers=v2.blockers_from_errors("08", errors), errors=errors,
                message="候选计划校验未通过，所有修改均未发布",
            )}
        state["packages"] = candidate["packages"]
        state["behavior_requirements"] = behavior
        state["snapshot_token"] = candidate["snapshot_token"]
        state["task_graph"] = candidate["task_graph"]
        state["task_annotations"] = candidate["task_annotations"]
    state.pop("evidence_note", None)
    state["regenerate_packages"] = []
    state["reviews"] = {}
    state["current_plan_version"] = int(state["current_plan_version"]) + 1
    state["snapshot_token"] = hashlib.sha256(f"{state['snapshot_token']}:{state['current_plan_version']}".encode("utf-8")).hexdigest()[:16]
    state["repair"] = {
        "targeted_packages": targeted,
        "restart_stage": "05",
        "earliest_step": scope["earliest_step"],
        "revalidate": scope["revalidate"],
        "actual_changes": scope["actual_changes"],
        "targets": [{"task": g["object_id"], "substage": g["substage"],
                     "fields": sorted(r["replacements"])} for g, r in zip(grants, replies)],
        "round": state["repair_round"],
        "generation_packages": [],
        "patch_packages": sorted({str(item.get("package") or "") for item in grants}),
    }
    state.setdefault("repair_history", []).append(copy.deepcopy(state["repair"]))
    state["stages"].pop("05", None)
    state["stages"].pop("06", None)
    state["stages"].pop("07", None)
    v2._current_version_state(state)
    version_state = v2._current_version_state(state)
    version_state["repair"] = copy.deepcopy(state["repair"])
    version_state["reused_packages"] = sorted(set(state.get("packages") or []) - patched_packages)
    v2._save_progress(bench, run, state)
    return {}


def _recompose_stored_package(
    code: str,
    record_: dict[str, Any],
    *,
    registry: dict[str, Any],
    acceptance_index: list[dict[str, Any]],
    known_sources: set[str],
    modules: set[str],
    baseline_files: set[str],
    package_module: str,
    placeholders: set[str] | None = None,
) -> dict[str, Any]:
    substages = record_.get("substages") or {}
    intents = list((((substages.get("05A") or {}).get("output") or {}).get("tasks")) or [])
    identity = dict(record_.get("identity") or {})
    history = list(record_.get("identity_history") or [])
    assigned = []
    for index, intent in enumerate(intents):
        ident = history[index] if index < len(history) else {}
        local = str(intent.get("local_code") or ident.get("local_code") or "")
        if not local:
            continue
        assigned.append(
            {
                **intent,
                **{key: ident.get(key) for key in ("title", "module", "kind", "role") if ident.get(key)},
                "local_code": local,
                "global_code": identity.get(local) or ident.get("global_code") or "",
            }
        )
    bindings = list((((substages.get("05B") or {}).get("output") or {}).get("bindings")) or [])
    checks = list((((substages.get("05C") or {}).get("output") or {}).get("checks")) or [])
    composed, errors, meta = compose_package(
        package_code=code,
        intents=assigned,
        bindings=bindings,
        checks=checks,
        registry=registry,
        identity_map=identity,
        acceptance_index=acceptance_index,
        known_sources=known_sources,
        modules=modules,
        baseline_files=baseline_files,
        package_module=package_module,
        placeholders=placeholders,
    )
    if composed is None:
        return {"status": "failed", "package": code, "errors": errors, "output": None}
    updated = copy.deepcopy(record_)
    updated.update(
        {
            "status": "completed",
            "output": composed.model_dump(),
            "annotations": meta.get("annotations") or {},
            "errors": [],
        }
    )
    return updated


def _preflight_candidate(candidate, touched, packages_output, spec, design, strategy,
                         acceptance_index, extra_sources, limits, repository_evidence) -> list[str]:
    """Rebuild patched packages on the private copy before publishing any field."""
    records = candidate["packages"]
    registry = candidate["registry"]
    modules = {item.code for item in design.modules}
    known = set(v2._known_plan_sources(spec, design, extra_sources))
    baseline = set(repository_evidence.get("files") or []) if repository_evidence.get("authorized") else set()
    for package in packages_output.work_packages:
        code = package.code
        if code not in touched:
            continue
        updated = _recompose_stored_package(
            code, records[code], registry=registry, acceptance_index=acceptance_index,
            known_sources=known, modules=modules, baseline_files=baseline, package_module=package.module,
            placeholders=_placeholders(repository_evidence),
        )
        bindings = (
            updated["substages"]["05B"]["output"]["bindings"]
            if updated["status"] == "completed"
            else (((records[code].get("substages") or {}).get("05B") or {}).get("output") or {}).get("bindings") or []
        )
        scope_errors = _write_scope_errors(code, bindings, packages_output, limits)
        if updated["status"] != "completed":
            return list(dict.fromkeys([*(updated["errors"] or [f"{code} 无法重组"]), *scope_errors]))
        if scope_errors:
            return scope_errors
        records[code] = updated
    outputs = {code: PackageTasksOutput.model_validate(item["output"]) for code, item in records.items()}
    graph, _, errors = v2.assemble_plan(
        packages_output=packages_output, package_outputs=outputs, spec=spec, design=design,
        acceptance_index=acceptance_index, extra_sources=extra_sources,
        capacity_points=int(limits.get("capacity_points") or 600),
        max_points_per_task=int(limits.get("max_points_per_task") or 8),
        repository_evidence=repository_evidence,
        identity_map={code: item["identity"] for code, item in records.items()},
        deferrable_artifacts=deferrable_artifact_refs(strategy, registry),
    )
    candidate["task_graph"] = graph.model_dump()
    candidate["task_annotations"] = {
        key: value for item in records.values() for key, value in item.get("annotations", {}).items()
    }
    return list(dict.fromkeys([*errors, *_execution_leaks(graph)]))

"""Authorized field replacement and impact scope for planning v2.1.

Patches apply only to a candidate copy. A failed check keeps the original
snapshot. Scope follows the actual diff, not names mentioned in the rationale.
"""

from __future__ import annotations

import copy
import hashlib
import re
from typing import Any

from pydantic import ValidationError

from app.execution.baseline import hash_artifact
from app.schemas.common import AcceptanceCheck
from app.schemas.planning_v2_1 import (
    PatchSuccess,
    RepairOutputV21,
    UpstreamIssue,
)

_LOCAL_CODE = re.compile(r"^L\d+$")
_GLOBAL_CODE = re.compile(r"^W\d+-\d+$")
_PLACEHOLDER_INPUTS = {"L1", "W1.outputs", "W1.output"}


def new_repair_budget(limit: int, *, round_index: int = 1) -> dict[str, Any]:
    return {
        "used": 0,
        "limit": int(limit),
        "round": int(round_index),
        "events": [],
        "last_substage": "",
    }


def begin_substage(budget: dict[str, Any], substage: str) -> dict[str, Any]:
    """Record the current substage without clearing the shared counter."""
    budget["last_substage"] = substage
    budget.setdefault("events", []).append({"substage": substage, "amount": 0, "reason": "begin_substage"})
    return budget


def consume_repair_budget(budget: dict[str, Any], amount: int, *, reason: str, substage: str) -> bool:
    budget["used"] = int(budget.get("used") or 0) + int(amount)
    budget["last_substage"] = substage
    budget.setdefault("events", []).append(
        {"substage": substage, "amount": int(amount), "reason": reason, "used": budget["used"]}
    )
    return int(budget["used"]) <= int(budget.get("limit") or 0)


def note_upstream(state: dict[str, Any], issue: dict[str, Any]) -> bool:
    """Return False when the same upstream issue was already returned."""
    fingerprint = hash_artifact(issue)
    seen = state.setdefault("upstream_fingerprints", [])
    if fingerprint in seen:
        return False
    seen.append(fingerprint)
    return True


def parse_patch_reply(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("补丁不是 JSON 对象")
    payload = {key: value for key, value in payload.items() if value is not None}
    if "upstream_issue" in payload:
        if set(payload) != {"upstream_issue"}:
            raise ValueError("upstream_issue 与其他字段互斥")
        issue = UpstreamIssue.model_validate(payload["upstream_issue"])
        return {"branch": "upstream", "upstream_issue": issue.model_dump()}
    allowed = {"base_version", "target_id", "base_digest", "replacements"}
    extra = sorted(set(payload) - allowed)
    if extra:
        raise ValueError("补丁包含未授权字段: " + "、".join(extra))
    try:
        parsed = PatchSuccess.model_validate(payload)
    except ValidationError as exc:
        raise ValueError("补丁不符合授权 schema") from exc
    if not parsed.replacements:
        raise ValueError("空补丁")
    return {"branch": "patch", "patch": parsed}


def _row_digest(row: dict[str, Any]) -> str:
    return hash_artifact(row)


def _acceptance_omits(original: list[dict[str, Any]], replacement: list[Any]) -> bool:
    old = [str(item.get("from_criterion") or "") for item in original if isinstance(item, dict)]
    new_rows: list[str] = []
    for item in replacement:
        if not isinstance(item, dict):
            return True
        new_rows.append(str(item.get("from_criterion") or ""))
    position = 0
    for criterion in old:
        found = False
        while position < len(new_rows):
            current = new_rows[position]
            position += 1
            if current == criterion:
                found = True
                break
        if not found:
            return True
    return False


def _validate_replacement_value(field: str, value: Any) -> str:
    if field == "acceptance":
        if not isinstance(value, list) or not value:
            return "acceptance 必须是非空数组"
        try:
            for item in value:
                AcceptanceCheck.model_validate(item)
        except ValidationError:
            return "acceptance 元素不符合验收检查 schema"
        return ""
    if field in {"manual_steps", "depends_on", "write_set", "outputs", "local_inputs", "provides", "consumes", "must_keep", "sources", "acceptance_indexes"}:
        if not isinstance(value, list):
            return f"{field} 必须是数组"
        if any(not isinstance(item, str) or not item.strip() for item in value):
            return f"{field} 的元素必须是非空字符串"
        return ""
    if field in {"title", "description", "done", "purpose", "evidence", "ref"}:
        if not isinstance(value, str) or not value.strip():
            return f"{field} 必须是非空字符串"
        return ""
    return f"字段 {field} 没有可校验的替换 schema"


def _lookup_row(snapshot: dict[str, Any], grant: dict[str, Any]) -> dict[str, Any] | None:
    package = snapshot.get("packages", {}).get(grant.get("package") or "")
    if not isinstance(package, dict):
        return None
    substage = str(grant.get("substage") or "")
    output = ((package.get("substages") or {}).get(substage) or {}).get("output") or {}
    local = str(grant.get("local_code") or "")
    if substage == "05C":
        rows = output.get("checks") or []
        return next((row for row in rows if isinstance(row, dict) and row.get("task_code") == local), None)
    if substage == "05B":
        rows = output.get("bindings") or []
        return next((row for row in rows if isinstance(row, dict) and row.get("task_code") == local), None)
    if substage == "05A":
        rows = output.get("tasks") or []
        index = grant.get("intent_index")
        if isinstance(index, int) and 0 <= index < len(rows) and isinstance(rows[index], dict):
            return rows[index]
    return None


def _write_row(snapshot: dict[str, Any], grant: dict[str, Any], row: dict[str, Any]) -> None:
    package = snapshot["packages"][grant["package"]]
    output = package["substages"][grant["substage"]]["output"]
    local = str(grant.get("local_code") or "")
    if grant["substage"] == "05C":
        checks = output["checks"]
        for index, item in enumerate(checks):
            if item.get("task_code") == local:
                checks[index] = row
                return
    elif grant["substage"] == "05B":
        bindings = output["bindings"]
        for index, item in enumerate(bindings):
            if item.get("task_code") == local:
                bindings[index] = row
                return
    elif grant["substage"] == "05A":
        index = int(grant.get("intent_index") or 0)
        output["tasks"][index] = row


def apply_patch(snapshot: dict[str, Any], grant: dict[str, Any], reply: Any, *, check_token: bool = True) -> dict[str, Any]:
    """Apply one authorized replacement. Failure returns the original snapshot."""
    original = copy.deepcopy(snapshot)
    errors: list[str] = []
    try:
        parsed = parse_patch_reply(reply)
    except ValueError as exc:
        return {"ok": False, "snapshot": original, "errors": [str(exc)], "branch": "rejected"}
    if parsed["branch"] == "upstream":
        return {
            "ok": False,
            "snapshot": original,
            "errors": [],
            "branch": "upstream",
            "upstream_issue": parsed["upstream_issue"],
        }
    patch: PatchSuccess = parsed["patch"]
    if not grant or not grant.get("authorized", True):
        errors.append("目标不在本轮授权目录中")
    if str(patch.target_id) != str(grant.get("target_id") or ""):
        errors.append("补丁目标与授权不一致")
    if int(patch.base_version) != int(grant.get("plan_version") or snapshot.get("plan_version") or 0):
        errors.append("补丁版本与授权版本不一致")
    current_version = snapshot.get("current_plan_version") or snapshot.get("plan_version")
    if current_version and int(current_version) != patch.base_version:
        errors.append("补丁基线版本已过期")
    if check_token and str(grant.get("snapshot_token") or "") != str(snapshot.get("snapshot_token") or ""):
        errors.append("并发冲突：快照令牌已变化，拒绝整次候选修改")
    current = _lookup_row(snapshot, grant)
    if current is None:
        errors.append("授权对象在当前快照中不存在")
    else:
        current_digest = _row_digest(current)
        if patch.base_digest != str(grant.get("base_digest") or "") or patch.base_digest != current_digest:
            errors.append("原摘要已过期，拒绝整次候选修改")
    allowed = set(grant.get("mutable_fields") or [])
    unknown = sorted(set(patch.replacements) - allowed)
    if unknown:
        errors.append("替换了未授权字段: " + "、".join(unknown))
    executed = set(snapshot.get("executed_task_codes") or [])
    if str(grant.get("object_id") or "") in executed:
        errors.append("已执行任务受保护，不能修改")
    if errors:
        return {"ok": False, "snapshot": original, "errors": errors, "branch": "rejected"}
    assert current is not None
    updated = copy.deepcopy(current)
    for field, value in patch.replacements.items():
        if current.get(field) == value:
            errors.append(f"{field} 与原值相同，不能作为修改提交")
            continue
        if field == "manual_steps" and current.get(field) and not value:
            errors.append("不能清空已有人工验收步骤")
            continue
        message = _validate_replacement_value(field, value)
        if message:
            errors.append(message)
            continue
        if field == "acceptance" and _acceptance_omits(list(current.get("acceptance") or []), value):
            errors.append("验收数组漏项：替换必须保留原有验收条目及顺序")
            continue
        updated[field] = copy.deepcopy(value)
    if errors:
        return {"ok": False, "snapshot": original, "errors": errors, "branch": "rejected"}
    candidate = copy.deepcopy(snapshot)
    _write_row(candidate, grant, updated)
    candidate["snapshot_token"] = hashlib.sha256(
        (str(snapshot.get("snapshot_token") or "") + patch.target_id + patch.base_digest).encode("utf-8")
    ).hexdigest()[:16]
    return {
        "ok": True,
        "snapshot": candidate,
        "errors": [],
        "branch": "applied",
        "target_id": patch.target_id,
        "package": grant.get("package"),
    }


def apply_patches(snapshot: dict[str, Any], items: list[tuple[dict[str, Any], Any]]) -> dict[str, Any]:
    """Apply every patch or keep the original snapshot unchanged."""
    if not items:
        return {"ok": False, "snapshot": copy.deepcopy(snapshot), "errors": ["空补丁"], "branch": "rejected"}
    token = str(snapshot.get("snapshot_token") or "")
    for grant, _reply in items:
        if str(grant.get("snapshot_token") or "") != token:
            return {
                "ok": False,
                "snapshot": copy.deepcopy(snapshot),
                "errors": ["并发冲突：快照令牌已变化，拒绝整次候选修改"],
                "branch": "rejected",
            }
    working = copy.deepcopy(snapshot)
    applied: list[str] = []
    for grant, reply in items:
        # The transaction token is checked once above. Intermediate copies keep
        # the same token until every replacement succeeds.
        working["snapshot_token"] = token
        result = apply_patch(working, grant, reply, check_token=True)
        if not result.get("ok"):
            return {
                "ok": False,
                "snapshot": copy.deepcopy(snapshot),
                "errors": list(result.get("errors") or ["补丁被拒绝"]),
                "branch": result.get("branch") or "rejected",
                "upstream_issue": result.get("upstream_issue"),
            }
        working = result["snapshot"]
        working["snapshot_token"] = token
        applied.append(str(grant.get("target_id") or ""))
    working["snapshot_token"] = hashlib.sha256(("commit:" + ",".join(applied) + token).encode("utf-8")).hexdigest()[:16]
    return {"ok": True, "snapshot": working, "errors": [], "branch": "applied", "applied": applied}


def _package_digest(package: dict[str, Any]) -> str:
    payload = {
        "substages": package.get("substages") or {},
        "identity": package.get("identity") or {},
    }
    return hash_artifact(payload)


def _artifact_index(registry: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rows = registry.get("artifacts") if isinstance(registry, dict) else []
    indexed = {}
    for row in rows or []:
        if isinstance(row, dict) and row.get("artifact_id"):
            indexed[str(row["artifact_id"])] = row
    return indexed


def impact(before: dict[str, Any], candidate: dict[str, Any], registry: dict[str, Any] | None = None) -> dict[str, Any]:
    """Decide regenerate versus revalidate from the actual before/after diff."""
    before_registry = before.get("registry") or registry or {}
    after_registry = candidate.get("registry") or before_registry
    before_arts = _artifact_index(before_registry)
    after_arts = _artifact_index(after_registry)
    regenerate: set[str] = set()
    revalidate_bindings: set[str] = set()
    reasons: list[str] = []
    actual: list[dict[str, Any]] = []
    changed_packages: list[str] = []
    safe = True
    packages = sorted(set(before.get("packages") or {}) | set(candidate.get("packages") or {}))
    for code in packages:
        left = (before.get("packages") or {}).get(code) or {}
        right = (candidate.get("packages") or {}).get(code) or {}
        if _package_digest(left) == _package_digest(right):
            continue
        changed_packages.append(code)
        for substage in ("05A", "05B", "05C"):
            left_output = ((left.get("substages") or {}).get(substage) or {}).get("output")
            right_output = ((right.get("substages") or {}).get(substage) or {}).get("output")
            if left_output == right_output:
                continue
            actual.append({"package": code, "substage": substage})
            if substage == "05A":
                def structural(output):
                    return [
                        {k: v for k, v in row.items() if k not in {"description", "done"}}
                        for row in (output or {}).get("tasks", [])
                    ]
                if structural(left_output) != structural(right_output):
                    regenerate.add(code)
                reasons.append(f"{code} 的任务意图发生变化，需要复查绑定和验收")
            elif substage == "05B":
                regenerate.add(code)
                reasons.append(f"{code} 的文件或依赖发生变化")
            elif substage == "05C":
                if _only_acceptance_change(left_output, right_output):
                    reasons.append(f"{code} 只改变了验收检查")
                else:
                    safe = False
                    reasons.append(f"{code} 的 05C 变化无法安全判断")
    delivery_changed = False
    artifact_ids = set(before_arts) | set(after_arts)
    for artifact_id in sorted(artifact_ids):
        left = before_arts.get(artifact_id)
        right = after_arts.get(artifact_id)
        if left == right:
            continue
        delivery_changed = True
        consumers = set()
        for row in (left, right):
            if isinstance(row, dict):
                consumers.update(str(item) for item in row.get("consumer_packages") or [])
                provider = str(row.get("provider_package") or "")
                if provider:
                    consumers.add(provider)
        # Provider content changes must be rechecked on every direct consumer.
        # Consumers need a binding update when the ref, provider or consumer set changed.
        ref_changed = (left or {}).get("ref") != (right or {}).get("ref") if left and right else True
        provider_changed = (left or {}).get("provider_package") != (right or {}).get("provider_package") if left and right else True
        consumers_changed = (left or {}).get("consumer_packages") != (right or {}).get("consumer_packages") if left and right else True
        direct_consumers = set()
        for row in (left, right):
            if isinstance(row, dict):
                direct_consumers.update(str(item) for item in row.get("consumer_packages") or [])
        revalidate_bindings.update(direct_consumers)
        if ref_changed or provider_changed or consumers_changed or left is None or right is None:
            regenerate.update(direct_consumers)
            reasons.append(f"交付 {artifact_id} 的对外内容变化，需要更新直接消费方绑定")
        actual.append({"artifact_id": artifact_id, "consumers": sorted(direct_consumers)})
    if delivery_changed:
        reasons.append("跨包交付发生变化，直接消费方必须复查")
    if not actual and not delivery_changed:
        safe = False
        reasons.append("没有可定位的实际差异，不能自动全量重做，也不能直接放行")
    earliest = "05C"
    if any(item.get("substage") == "05A" for item in actual):
        earliest = "05A"
    elif any(item.get("substage") == "05B" for item in actual) or delivery_changed:
        earliest = "05B"
    elif any(item.get("substage") == "05C" for item in actual):
        earliest = "05C"
    targeted = sorted(set(changed_packages) | set(revalidate_bindings) | set(regenerate))
    return {
        "safe": safe and bool(actual or delivery_changed),
        "targeted_packages": targeted,
        "regenerate_packages": sorted(regenerate),
        "revalidate": ["program", "product", "technical"],
        "revalidate_bindings": sorted(revalidate_bindings),
        "earliest_step": earliest,
        "direct_targets": [item for item in actual if item.get("package")],
        "actual_changes": actual,
        "reason": "；".join(reasons),
        "changed_packages": changed_packages,
    }


def _only_acceptance_change(left: Any, right: Any) -> bool:
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    left_checks = left.get("checks") or []
    right_checks = right.get("checks") or []
    if len(left_checks) != len(right_checks):
        return False
    for before, after in zip(left_checks, right_checks):
        if not isinstance(before, dict) or not isinstance(after, dict):
            return False
        if before.get("task_code") != after.get("task_code"):
            return False
        if before.get("acceptance") == after.get("acceptance") and before.get("manual_steps") == after.get("manual_steps"):
            continue
        before_rest = {key: value for key, value in before.items() if key not in {"acceptance", "manual_steps"}}
        after_rest = {key: value for key, value in after.items() if key not in {"acceptance", "manual_steps"}}
        if before_rest != after_rest:
            return False
    return True


def targeted_packages_from_changes(repair: dict[str, Any] | RepairOutputV21, catalog: list[dict[str, Any]]) -> list[str]:
    """Packages named by authorized targets. Mentions in must_keep do not expand scope."""
    if isinstance(repair, RepairOutputV21):
        changes = [item.model_dump() for item in repair.changes]
    else:
        changes = list(repair.get("changes") or [])
    by_id = {str(row.get("target_id") or ""): row for row in catalog}
    packages: list[str] = []
    for change in changes:
        if not isinstance(change, dict):
            continue
        row = by_id.get(str(change.get("target_id") or ""))
        if row is None:
            continue
        packages.append(str(row.get("package") or ""))
    return sorted({item for item in packages if item})


def is_escalation(repair: RepairOutputV21) -> bool:
    if repair.status == "blocked":
        return True
    return any(item.disposition == "需裁决" for item in repair.resolutions)


def accept_evidence_only(repair: RepairOutputV21) -> dict[str, Any]:
    """Schedule a fresh dual review. Do not invent changes or auto-pass."""
    if repair.status != "evidence_only":
        raise ValueError("不是 evidence_only 分支")
    return {
        "auto_pass": False,
        "changes": [],
        "invalidate_reviews": True,
        "recheck_roles": ["product", "technical"],
        "resolutions": [item.model_dump() for item in repair.resolutions],
        "rechecks": [item.model_dump() for item in repair.rechecks],
    }


def execute_repair_plan(
    snapshot: dict[str, Any],
    repair: dict[str, Any],
    patch_replies: list[Any] | None = None,
    *,
    catalog: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Apply one repair decision to a candidate copy and record required calls."""
    original_digest = {code: _package_digest(package) for code, package in (snapshot.get("packages") or {}).items()}
    parsed = RepairOutputV21.model_validate(repair)
    catalog_rows = list(catalog or snapshot.get("catalog") or [])
    targeted = targeted_packages_from_changes(parsed, catalog_rows)
    if is_escalation(parsed):
        return {
            "ok": False,
            "status": "needs_human",
            "snapshot": copy.deepcopy(snapshot),
            "targeted_packages": targeted,
            "generation_calls": [],
            "patch_calls": [],
            "reviews_reused": False,
            "recheck": [],
            "errors": ["计划返修需要人工裁决"],
            "package_digests": original_digest,
        }
    if parsed.status == "evidence_only":
        decision = accept_evidence_only(parsed)
        candidate = copy.deepcopy(snapshot)
        candidate["plan_version"] = int(snapshot.get("plan_version") or 1) + 1
        candidate["reviews"] = {}
        candidate["reviews_invalidated"] = True
        candidate["evidence_note"] = decision
        return {
            "ok": True,
            "status": "recheck",
            "snapshot": candidate,
            "targeted_packages": [],
            "generation_calls": [],
            "patch_calls": [],
            "reviews_reused": False,
            "recheck": decision["recheck_roles"],
            "auto_pass": False,
            "errors": [],
            "package_digests": {code: _package_digest(package) for code, package in candidate["packages"].items()},
            "original_digests": original_digest,
        }
    by_id = {str(row.get("target_id")): row for row in catalog_rows}
    grants: list[dict[str, Any]] = []
    errors: list[str] = []
    for change in parsed.changes:
        grant = by_id.get(change.target_id)
        if grant is None or not grant.get("authorized", True):
            errors.append(f"未授权目标 {change.target_id}")
            continue
        if change.object_id != str(grant.get("object_id") or ""):
            errors.append(f"object_id 与目录不一致: {change.object_id}")
            continue
        grants.append(grant)
    if errors:
        return {
            "ok": False,
            "status": "rejected",
            "snapshot": copy.deepcopy(snapshot),
            "targeted_packages": targeted,
            "generation_calls": [],
            "patch_calls": [],
            "reviews_reused": False,
            "recheck": [],
            "errors": errors,
            "package_digests": original_digest,
        }
    replies = list(patch_replies or [])
    if len(replies) != len(grants):
        return {
            "ok": False,
            "status": "rejected",
            "snapshot": copy.deepcopy(snapshot),
            "targeted_packages": targeted,
            "generation_calls": [],
            "patch_calls": [],
            "reviews_reused": False,
            "recheck": [],
            "errors": ["补丁数量与授权目标不一致"],
            "package_digests": original_digest,
        }
    applied = apply_patches(snapshot, list(zip(grants, replies)))
    if not applied.get("ok"):
        return {
            "ok": False,
            "status": "rejected",
            "snapshot": applied["snapshot"],
            "targeted_packages": targeted,
            "generation_calls": [],
            "patch_calls": [],
            "reviews_reused": False,
            "recheck": [],
            "errors": list(applied.get("errors") or []),
            "branch": applied.get("branch"),
            "upstream_issue": applied.get("upstream_issue"),
            "package_digests": original_digest,
        }
    candidate = applied["snapshot"]
    scope = impact(snapshot, candidate, snapshot.get("registry"))
    if not scope.get("safe"):
        return {
            "ok": False,
            "status": "diagnostic",
            "snapshot": copy.deepcopy(snapshot),
            "targeted_packages": targeted,
            "generation_calls": [],
            "patch_calls": [],
            "reviews_reused": False,
            "recheck": [],
            "errors": [scope.get("reason") or "影响范围无法安全判断"],
            "impact": scope,
            "package_digests": original_digest,
        }
    candidate["plan_version"] = int(snapshot.get("plan_version") or 1) + 1
    candidate["reviews"] = {}
    candidate["reviews_invalidated"] = True
    candidate["repair"] = {
        "targeted_packages": targeted,
        "restart_stage": "05" if scope.get("earliest_step", "").startswith("05") else scope.get("earliest_step"),
        "earliest_step": scope.get("earliest_step"),
        "impact": scope,
    }
    generation = [
        {"package": code, "substage": "05A"}
        for code in scope.get("regenerate_packages") or []
    ]
    return {
        "ok": True,
        "status": "patched",
        "snapshot": candidate,
        "targeted_packages": targeted,
        "generation_calls": generation,
        "patch_calls": [{"package": str(grant.get("package") or ""), "target_id": grant.get("target_id")} for grant in grants],
        "reviews_reused": False,
        "recheck": ["program", "product", "technical"],
        "impact": scope,
        "errors": [],
        "package_digests": {code: _package_digest(package) for code, package in candidate["packages"].items()},
        "original_digests": original_digest,
    }


def local_code_forbidden(value: str) -> bool:
    text = str(value or "").strip()
    if text in _PLACEHOLDER_INPUTS or text.endswith(".outputs"):
        return True
    if _LOCAL_CODE.match(text) or _GLOBAL_CODE.match(text):
        return True
    return False

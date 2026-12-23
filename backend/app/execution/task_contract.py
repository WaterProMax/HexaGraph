"""Single approved task-contract resolver.

Execution and review both consume the contract produced here instead of
re-filtering the spec/design artefacts at each call site.  The resolver is
pure and deterministic: it only reads approved artefacts from the run and the
task card, preserves source order while de-duplicating ids, and never mutates
the run.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Iterable

from app.execution.baseline import hash_artifact

SCHEMA_VERSION = 1
_PATH_HINT = re.compile(r"[/\\.]")
_CONTRACT_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")


def _value(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _as_dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if isinstance(value, dict):
        return value
    return {}


def _as_list(value: Any) -> list[Any]:
    if value is None or isinstance(value, bool):
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple, set)):
        return list(value)
    if isinstance(value, dict):
        return [value]
    return [value]


def _dedupe(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for raw in values:
        value = str(raw or "").strip()
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def is_contract_ref(ref: str) -> bool:
    value = str(ref or "").strip()
    if not value or "/" in value or "\\" in value or "." in value or " " in value:
        return False
    return bool(_CONTRACT_ID.match(value))


def _digest(value: Any) -> str:
    if not value:
        return ""
    try:
        return hash_artifact(value)
    except Exception:  # noqa: BLE001 - malformed legacy artifact still digestible
        raw = json.dumps(_as_dict(value), ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _manifest(kind: str, value: Any, run: Any) -> dict[str, Any]:
    payload = _as_dict(value)
    if not payload:
        return {"present": False, "version": "", "digest": ""}
    version = ""
    for key in (
        f"{kind}_version",
        f"approved_{kind}_version",
        f"current_{kind}_version",
        "version",
    ):
        candidate = payload.get(key)
        if candidate in (None, ""):
            candidate = _value(run, "artifacts", {}).get(key) if isinstance(_value(run, "artifacts", {}), dict) else None
        if candidate not in (None, ""):
            version = str(candidate)
            break
    if not version:
        version = "approved"
    return {"present": True, "version": version, "digest": _digest(payload)}


def _task_list(run: Any) -> list[dict[str, Any]]:
    tasks = _value(run, "tasks", {}) or {}
    if isinstance(tasks, dict):
        return [item for item in tasks.values() if isinstance(item, dict)]
    return [item for item in tasks if isinstance(item, dict)]


def design_provider_conflicts(design: dict[str, Any], run: Any = None) -> list[dict[str, Any]]:
    """Deterministically find module.provides vs interface.provider conflicts."""

    modules = [m for m in _as_list(design.get("modules")) if isinstance(m, dict)]
    interfaces = [i for i in _as_list(design.get("interfaces")) if isinstance(i, dict)]
    tasks = _task_list(run) if run is not None else []
    conflicts: list[dict[str, Any]] = []
    for interface in interfaces:
        code = str(interface.get("code") or "")
        provider = str(interface.get("provider") or "")
        if not code:
            continue
        claimants = [
            str(module.get("code") or "")
            for module in modules
            if code in [str(item) for item in _as_list(module.get("provides"))]
        ]
        distinct = _dedupe(claimants)
        if len(distinct) <= 1 and (not provider or not distinct or provider in distinct):
            continue
        if not distinct and not provider:
            continue
        sources = [
            {
                "source": f"module:{module}.provides",
                "value": code,
            }
            for module in distinct
        ]
        if provider:
            sources.append({"source": f"interface:{code}.provider", "value": provider})
        if provider and provider not in distinct:
            sources.append(
                {
                    "source": f"interface:{code}.provider",
                    "value": provider,
                    "note": "interface provider is not listed by the claiming module",
                }
            )
        impacted = []
        for task in tasks:
            card = _as_dict(task.get("card")) if task.get("card") is not None else task
            refs = set(_as_list(task.get("inputs")) + _as_list(task.get("sources")))
            refs |= set(_as_list(card.get("inputs")) + _as_list(card.get("sources")))
            module = str(card.get("module") or task.get("module") or "")
            if code in refs or module in distinct or module == provider or module in _as_list(interface.get("consumers")):
                impacted.append(str(card.get("code") or task.get("code") or ""))
        conflicts.append(
            {
                "kind": "provider_conflict",
                "id": code,
                "sources": sources,
                "impact_tasks": _dedupe(impacted),
                "impact_scope": [
                    f"interface:{code}",
                    *[f"module:{m}" for m in distinct],
                    *( [f"module:{provider}"] if provider else [] ),
                ],
                "summary": (
                    f"接口 {code} 的提供方冲突：模块声明 {', '.join(distinct) or '无'}"
                    f" 与接口提供方 {provider or '未声明'} 不一致"
                ),
                "required_action": "通过计划检查/局部修订明确唯一 provider，并同步模块 provides 与调用方后再执行",
                "revision_entry": "plan_check_or_local_revision",
            }
        )
    return conflicts



def _contract_ref_fingerprint(value: Any) -> str:
    return _digest(value)


def _build_contract_index(
    *,
    features_all: list[dict[str, Any]],
    nonfunc_all: list[dict[str, Any]],
    modules_all: list[dict[str, Any]],
    interfaces_all: list[dict[str, Any]],
    data_all: list[dict[str, Any]],
    design: dict[str, Any],
    selected_features: list[dict[str, Any]],
    selected_nonfunc: list[dict[str, Any]],
    selected_modules: list[dict[str, Any]],
    selected_interfaces: list[dict[str, Any]],
    selected_data: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Read-only index of real contract ids with source/fingerprint/applicability.

    Unrelated spec/design facts stay in the index as ``unrelated`` so the
    platform can reject them as non-blocking evidence rather than treating a
    real but out-of-scope id as a valid task blocker.  Cross-cutting nonfunc
    clauses are global and always applicable.
    """
    selected_feature_ids = {id(item) for item in selected_features}
    selected_nonfunc_ids = {id(item) for item in selected_nonfunc}
    selected_module_ids = {id(item) for item in selected_modules}
    selected_interface_ids = {id(item) for item in selected_interfaces}
    selected_data_ids = {id(item) for item in selected_data}
    index: dict[str, dict[str, Any]] = {}

    def add(ref: str, *, kind: str, source: str, item: Any, applicability: str, summary: str) -> None:
        key = str(ref or "").strip()
        if not key:
            return
        entry = {
            "ref": key,
            "kind": kind,
            "source": source,
            "summary": (key if applicability == "unrelated" else str(summary or "")[:800]),
            "fingerprint": _contract_ref_fingerprint(item),
            "applicability": applicability,
            "paths": [],
        }
        index.setdefault(key, entry)

    for item in features_all:
        code = str(item.get("code") or "")
        if not code:
            continue
        applicability = "task" if id(item) in selected_feature_ids else "unrelated"
        add(code, kind="spec_feature", source="spec", item=item, applicability=applicability,
            summary=str(item.get("title") or item.get("description") or code))
    for item in nonfunc_all:
        code = str(item.get("code") or "")
        if not code:
            continue
        # Non-functional clauses are cross-cutting; their applicability is
        # global unless the artifact explicitly declares unrelated paths.
        paths = [str(x) for x in _as_list(item.get("paths") or item.get("applies_to")) if str(x)]
        applicability = "path" if paths else "global"
        add(code, kind="spec_nonfunc", source="spec", item=item, applicability=applicability,
            summary=str(item.get("title") or item.get("description") or code))
        if paths:
            index[code]["paths"] = paths
        # Keep selected nonfunc entry identity aligned when it is also global.
        if id(item) in selected_nonfunc_ids and applicability == "global":
            index[code]["applicability"] = "global"
    for item in modules_all:
        code = str(item.get("code") or "")
        if not code:
            continue
        applicability = "task" if id(item) in selected_module_ids else "unrelated"
        add(code, kind="module", source="design", item=item, applicability=applicability,
            summary=str(item.get("name") or item.get("responsibility") or code))
    for item in interfaces_all:
        code = str(item.get("code") or "")
        if not code:
            continue
        applicability = "task" if id(item) in selected_interface_ids else "unrelated"
        add(code, kind="interface", source="design", item=item, applicability=applicability,
            summary=str(item.get("name") or item.get("description") or code))
    for item in data_all:
        name = str(item.get("name") or item.get("code") or "")
        if not name:
            continue
        applicability = "task" if id(item) in selected_data_ids else "unrelated"
        summary = str(item.get("description") or item.get("title") or name)
        add(name, kind="data", source="design:data", item=item, applicability=applicability, summary=summary)
        add(f"data:{name}", kind="data", source="design:data", item=item, applicability=applicability, summary=summary)
        code = str(item.get("code") or "")
        if code and code != name:
            add(code, kind="data", source="design:data", item=item, applicability=applicability, summary=summary)
            add(f"data:{code}", kind="data", source="design:data", item=item, applicability=applicability, summary=summary)
    for item in _as_list(design.get("decisions")):
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or item.get("id") or "")
        if not code:
            continue
        add(code, kind="design_decision", source="design:decisions", item=item,
            applicability="task", summary=str(item.get("title") or item.get("decision") or item.get("text") or code))
    return index



def model_visible_contract(contract: dict[str, Any]) -> dict[str, Any]:
    """Return the model-visible contract without the internal validation index.

    The platform keeps the complete ``contract_index`` on the resolved contract
    for deterministic reference validation and fingerprinting.  Model context
    only needs the approved facts plus a tiny reference/applicability list;
    inlining every internal index entry duplicates data and can exhaust the
    mandatory task-contract context budget.
    """
    visible = {k: v for k, v in contract.items() if k != "contract_index"}
    index = contract.get("contract_index")
    if isinstance(index, dict):
        visible["contract_refs"] = [
            {"ref": str(key), "applicability": str((entry or {}).get("applicability") or "")}
            for key, entry in index.items()
            if isinstance(entry, dict)
        ]
    return visible


def validate_contract_ref(
    contract: dict[str, Any], raw_ref: str, *, relative_path: str = ""
) -> dict[str, Any]:
    """Validate one reviewer-supplied contract reference against approved facts.

    Supports ``F9#2`` criterion-qualified refs (1-based acceptance clause) and
    ``data:Name``.  Unknown refs are invalid; real but unrelated refs are
    classified as ``unrelated`` and cannot become verified blockers.
    """
    raw = str(raw_ref or "").strip()
    normalized = raw
    if raw.startswith("data:"):
        base = raw
        clause = ""
    elif "#" in raw:
        base, clause = raw.split("#", 1)
        clause = clause.strip()
    else:
        base = raw
        clause = ""
    index = contract.get("contract_index") or {}
    entry = index.get(base)
    if entry is None:
        return {"status": "unknown", "normalized_ref": normalized, "base_ref": base, "clause": clause,
                "reason": "contract reference is not present in approved contract index", "entry": None}
    if clause:
        if not clause.isdigit():
            return {"status": "unknown", "normalized_ref": normalized, "base_ref": base, "clause": clause,
                    "reason": "contract clause suffix must be numeric", "entry": entry}
        # Clause-qualified refs only apply to spec facts with acceptance criteria.
        item = None
        kind = entry.get("kind")
        if kind in {"spec_feature", "spec_nonfunc"}:
            # Find the original item by digest via the contract index source.
            for candidate in contract.get("facts", {}).get("features", []) + contract.get("facts", {}).get("nonfunc", []):
                if str(candidate.get("code") or "") == base:
                    item = candidate
                    break
        count = len(_as_list((item or {}).get("acceptance")))
        if count == 0 and kind not in {"spec_feature", "spec_nonfunc"}:
            return {"status": "unknown", "normalized_ref": normalized, "base_ref": base, "clause": clause,
                    "reason": "clause suffix is only valid for a spec acceptance clause", "entry": entry}
        if count == 0:
            # Global nonfunc may expose acceptance only in unselected form; inspect source
            # summary if no clause list was retained.
            reason = "contract clause suffix does not match an acceptance criterion"
            return {"status": "unknown", "normalized_ref": normalized, "base_ref": base, "clause": clause,
                    "reason": reason, "entry": entry}
        try:
            idx = int(clause)
        except ValueError:
            idx = 0
        if idx < 1 or idx > count:
            return {"status": "unknown", "normalized_ref": normalized, "base_ref": base, "clause": clause,
                    "reason": "contract clause suffix does not match an acceptance criterion", "entry": entry}
        normalized = f"{base}#{clause}"
    applicability = str(entry.get("applicability") or "unrelated")
    if applicability == "unrelated":
        return {"status": "unrelated", "normalized_ref": normalized, "base_ref": base, "clause": clause,
                "reason": "contract reference exists but is not applicable to this task", "entry": entry}
    paths = [str(x) for x in _as_list(entry.get("paths"))]
    if applicability == "path" and relative_path and paths:
        if not any(relative_path == p or relative_path.startswith(p.rstrip("/") + "/") for p in paths):
            return {"status": "unrelated", "normalized_ref": normalized, "base_ref": base, "clause": clause,
                    "reason": "contract reference does not apply to this path", "entry": entry}
    return {"status": "valid", "normalized_ref": normalized, "base_ref": base, "clause": clause,
            "reason": "", "entry": entry}


def resolve_task_contract(run: Any, card: Any, task: Any = None) -> dict[str, Any]:
    """Resolve all approved contract facts associated with one task."""

    card_data = _as_dict(card)
    task_data = _as_dict(task) if task is not None else {}
    artifacts = _value(run, "artifacts", {}) or {}
    if not isinstance(artifacts, dict):
        artifacts = {}
    spec = _as_dict(artifacts.get("spec"))
    design = _as_dict(artifacts.get("design"))
    plan = _as_dict(artifacts.get("plan"))
    task_code = str(card_data.get("code") or task_data.get("code") or "")
    card_inputs = [str(item) for item in _as_list(card_data.get("inputs"))]
    card_sources = [str(item) for item in _as_list(card_data.get("sources"))]
    task_inputs = [str(item) for item in _as_list(task_data.get("inputs"))]
    task_sources = [str(item) for item in _as_list(task_data.get("sources"))]
    all_refs = _dedupe([*card_inputs, *card_sources, *task_inputs, *task_sources])
    contract_refs = [ref for ref in all_refs if is_contract_ref(ref)]
    card_module = str(card_data.get("module") or task_data.get("module") or "")

    features_all = [item for item in _as_list(spec.get("features")) if isinstance(item, dict)]
    nonfunc_all = [item for item in _as_list(spec.get("nonfunc")) if isinstance(item, dict)]
    spec_by_code = {
        str(item.get("code") or ""): item
        for item in [*features_all, *nonfunc_all]
        if item.get("code")
    }
    modules_all = [item for item in _as_list(design.get("modules")) if isinstance(item, dict)]
    interfaces_all = [item for item in _as_list(design.get("interfaces")) if isinstance(item, dict)]
    data_all = [item for item in _as_list(design.get("data")) if isinstance(item, dict)]
    module_by_code = {str(item.get("code") or ""): item for item in modules_all if item.get("code")}
    interface_by_code = {str(item.get("code") or ""): item for item in interfaces_all if item.get("code")}
    data_by_name: dict[str, dict[str, Any]] = {}
    for item in data_all:
        for key in (str(item.get("name") or ""), str(item.get("code") or "")):
            if key and key not in data_by_name:
                data_by_name[key] = item

    # Module association: owning module plus explicitly referenced module IDs.
    module_codes = _dedupe(
        [card_module, *[ref for ref in contract_refs if ref in module_by_code]]
    )
    selected_modules = [module_by_code[code] for code in module_codes if code in module_by_code]

    # Interface association: referenced interfaces, provider/consumer of related modules.
    selected_interfaces: list[dict[str, Any]] = []
    seen_interfaces: set[str] = set()
    for interface in interfaces_all:
        code = str(interface.get("code") or "")
        if not code:
            continue
        refs = set(contract_refs)
        if (
            code in refs
            or str(interface.get("provider") or "") in module_codes
            or any(str(consumer) in module_codes for consumer in _as_list(interface.get("consumers")))
        ):
            if code not in seen_interfaces:
                seen_interfaces.add(code)
                selected_interfaces.append(interface)
    # Referenced interface may belong to a module not otherwise listed: include its provider.
    for code in contract_refs:
        interface = interface_by_code.get(code)
        if interface and code in seen_interfaces:
            provider = str(interface.get("provider") or "")
            if provider and provider not in module_codes:
                module_codes.append(provider)
                if provider in module_by_code:
                    selected_modules.append(module_by_code[provider])

    selected_features: list[dict[str, Any]] = []
    selected_nonfunc: list[dict[str, Any]] = []
    for ref in contract_refs:
        item = spec_by_code.get(ref)
        if not item:
            continue
        if item in features_all:
            selected_features.append(item)
        else:
            selected_nonfunc.append(item)

    data_names: list[str] = []
    for module in selected_modules:
        data_names.extend(str(item) for item in _as_list(module.get("data")))
    for ref in contract_refs:
        if ref in data_by_name:
            data_names.append(ref)
    # Also expose shared data definitions referenced by the design data code/id.
    for item in data_all:
        names = {str(item.get("name") or ""), str(item.get("code") or "")}
        if names & set(contract_refs):
            data_names.extend(name for name in names if name)
    selected_data: list[dict[str, Any]] = []
    seen_data: set[str] = set()
    for name in _dedupe(data_names):
        item = data_by_name.get(name)
        if item is not None and name not in seen_data:
            seen_data.add(name)
            selected_data.append(item)

    acceptance: list[dict[str, Any]] = []
    for feature in [*selected_features, *selected_nonfunc]:
        code = str(feature.get("code") or "")
        for index, criterion in enumerate(_as_list(feature.get("acceptance"))):
            if isinstance(criterion, dict):
                entry = {"source": code, "index": index, **criterion}
            else:
                entry = {"source": code, "index": index, "criterion": str(criterion)}
            acceptance.append(entry)

    constraints: list[dict[str, Any]] = []
    for item in selected_data:
        for constraint in _as_list(item.get("constraints")):
            constraints.append(
                {
                    "source": f"data:{item.get('name') or item.get('code') or ''}",
                    "text": str(constraint),
                }
            )
    for feature in [*selected_features, *selected_nonfunc]:
        for key in ("constraints", "assumptions", "out_of_scope"):
            for value in _as_list(feature.get(key)):
                constraints.append(
                    {
                        "source": f"spec:{feature.get('code') or ''}.{key}",
                        "text": value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True),
                    }
                )
    for module in selected_modules:
        for value in _as_list(module.get("constraints")):
            constraints.append({"source": f"module:{module.get('code')}.constraints", "text": str(value)})
        responsibilities = str(module.get("responsibility") or "")
        if responsibilities:
            constraints.append(
                {"source": f"module:{module.get('code')}.responsibility", "text": responsibilities}
            )

    known_ids = set(spec_by_code) | set(module_by_code) | set(interface_by_code) | set(data_by_name)
    missing: list[dict[str, Any]] = []
    for ref in contract_refs:
        if ref not in known_ids:
            missing.append(
                {
                    "kind": "reference",
                    "id": ref,
                    "source": "task_card",
                    "impact_tasks": [task_code] if task_code else [],
                    "reason": f"任务卡引用的契约编号 {ref} 在已批准规格/设计中不存在",
                }
            )
    for kind, present in (("spec", bool(spec)), ("design", bool(design))):
        if not present and (contract_refs or card_module):
            missing.append(
                {
                    "kind": "artifact",
                    "id": kind,
                    "source": f"{kind}_artifact",
                    "impact_tasks": [task_code] if task_code else [],
                    "reason": f"缺少已批准的 {kind} 文档，无法解析任务契约",
                }
            )

    conflicts = design_provider_conflicts(design, run)
    # Include provider conflict if it affects this task or a module/interface it touches.
    task_scope = set(module_codes) | set(seen_interfaces)
    relevant_conflicts = []
    for conflict in conflicts:
        tokens = {str(conflict.get("id") or "")}
        for source in conflict.get("sources", []):
            value = str(source.get("value") or "")
            if value:
                tokens.add(value)
        if task_code in conflict.get("impact_tasks", []) or task_scope & tokens:
            relevant_conflicts.append(conflict)

    task_ref = _value(task_data.get("card"), "revision") if False else None
    card_hash = _digest(card_data)
    contract = {
        "schema_version": SCHEMA_VERSION,
        "task": task_code,
        "task_revision": int(task_data.get("revision") or 1),
        "task_card_digest": card_hash,
        "spec": _manifest("spec", spec, run),
        "design": _manifest("design", design, run),
        "plan": _manifest("plan", plan, run),
        "facts": {
            "features": selected_features,
            "nonfunc": selected_nonfunc,
            "acceptance": acceptance,
            "modules": selected_modules,
            "interfaces": selected_interfaces,
            "data": selected_data,
            "constraints": constraints,
        },
        "missing": missing,
        "conflicts": relevant_conflicts,
    }
    contract["contract_index"] = _build_contract_index(
        features_all=features_all,
        nonfunc_all=nonfunc_all,
        modules_all=modules_all,
        interfaces_all=interfaces_all,
        data_all=data_all,
        design=design,
        selected_features=selected_features,
        selected_nonfunc=selected_nonfunc,
        selected_modules=selected_modules,
        selected_interfaces=selected_interfaces,
        selected_data=selected_data,
    )
    contract["summary"] = {
        "task": task_code,
        "spec_digest": contract["spec"]["digest"],
        "design_digest": contract["design"]["digest"],
        "plan_digest": contract["plan"]["digest"],
        "feature_codes": [str(item.get("code") or "") for item in selected_features],
        "nonfunc_codes": [str(item.get("code") or "") for item in selected_nonfunc],
        "module_codes": module_codes,
        "interface_codes": [str(item.get("code") or "") for item in selected_interfaces],
        "data_names": [str(item.get("name") or item.get("code") or "") for item in selected_data],
        "missing": [str(item.get("id") or "") for item in missing],
        "conflict_ids": [str(item.get("id") or "") for item in relevant_conflicts],
    }
    return contract


def contract_blockers(contract: dict[str, Any], *, include_missing_artifacts: bool = True) -> list[str]:
    """Return deterministic human-readable blockers from a resolved contract."""

    errors: list[str] = []
    for conflict in contract.get("conflicts", []):
        source_text = "; ".join(
            f"{item.get('source')}={item.get('value')}" for item in conflict.get("sources", [])
        )
        impact = ", ".join(conflict.get("impact_tasks") or []) or "全局"
        errors.append(
            f"契约冲突 {conflict.get('id')}: {source_text}；影响任务: {impact}；"
            f"修复入口: {conflict.get('revision_entry') or 'plan_revision'}"
        )
    for missing in contract.get("missing", []):
        if missing.get("kind") == "artifact" and not include_missing_artifacts:
            continue
        errors.append(
            f"契约缺失 {missing.get('id')}: {missing.get('reason')}；"
            f"受影响任务: {', '.join(missing.get('impact_tasks') or []) or '全局'}；"
            "需先补齐已批准规格/设计或通过计划修订处理"
        )
    return errors


def check_graph_contract(graph: Any, spec: Any, design: Any, *, extra_sources: Iterable[str] | None = None) -> list[str]:
    """Pure plan-check hook for determinable contract conflicts/missing refs."""

    spec_data = _as_dict(spec)
    design_data = _as_dict(design)
    errors: list[str] = []
    conflicts = design_provider_conflicts(design_data)
    tasks = [t for t in _as_list(_as_dict(graph).get("tasks")) if isinstance(t, dict)]
    known = {
        str(item.get("code") or "")
        for item in [*_as_list(spec_data.get("features")), *_as_list(spec_data.get("nonfunc"))]
        if item.get("code")
    }
    known |= {
        str(item.get("code") or "")
        for item in _as_list(design_data.get("modules"))
        if item.get("code")
    }
    known |= {
        str(item.get("code") or "")
        for item in _as_list(design_data.get("interfaces"))
        if item.get("code")
    }
    for item in _as_list(design_data.get("data")):
        if isinstance(item, dict):
            for key in (str(item.get("name") or ""), str(item.get("code") or "")):
                if key:
                    known.add(key)
    known |= {str(item) for item in (extra_sources or []) if str(item)}
    for conflict in conflicts:
        code = str(conflict.get("id") or "")
        impacted = []
        for task in tasks:
            refs = set(_as_list(task.get("inputs")) + _as_list(task.get("sources")))
            if code in refs or str(task.get("module") or "") in {
                str(source.get("value") or "") for source in conflict.get("sources", [])
            }:
                impacted.append(str(task.get("code") or ""))
        source_text = "; ".join(
            f"{item.get('source')}={item.get('value')}" for item in conflict.get("sources", [])
        )
        errors.append(
            f"契约提供方冲突 {code}: {source_text}；影响任务: {', '.join(impacted) or '未关联'}；"
            "请通过计划修订统一模块 provides 与接口 provider"
        )
    for task in tasks:
        code = str(task.get("code") or "")
        refs = _dedupe([*_as_list(task.get("inputs")), *_as_list(task.get("sources"))])
        for ref in refs:
            if not is_contract_ref(ref):
                continue
            if ref not in known:
                errors.append(
                    f"{code} 契约引用缺失: {ref} 不在已批准规格/设计/数据中；"
                    "请在计划修订中补齐或更正引用"
                )
    return errors


__all__ = [
    "SCHEMA_VERSION",
    "check_graph_contract",
    "contract_blockers",
    "design_provider_conflicts",
    "is_contract_ref",
    "resolve_task_contract",
]

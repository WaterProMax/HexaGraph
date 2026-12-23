"""Deterministic document checks. Design.md 6–8, 13–14."""

from __future__ import annotations

import re
from collections import defaultdict, deque
from typing import Any, Iterable

from app.schemas.common import FIBONACCI
from app.schemas.docs import (
    DesignDoc,
    Issue,
    ProposalDoc,
    ReviewOpinion,
    ReviewSheet,
    SpecDoc,
    TaskCard,
    TaskGraph,
)

PROPOSAL_CHAPTERS = (
    "电梯演讲",
    "NABCD",
    "做什么",
    "不做什么",
    "大致怎么实现",
    "功能清单",
    "风险与待定",
    "估算",
)
SPEC_CHAPTERS = ("用户与场景", "功能", "非功能需求", "还没定的问题", "附录")
DESIGN_CHAPTERS = ("概述", "模块", "接口", "数据", "决策", "预案", "附录")


def review_pass(sheets: Iterable[ReviewSheet]) -> bool:
    scores = [sheet.score for sheet in sheets]
    if not scores:
        return False
    if sum(scores) / len(scores) < 3.5:
        return False
    if any(score < 3 for score in scores):
        return False
    if any(op.blocking for sheet in sheets for op in sheet.opinions):
        return False
    return True


def route_review(opinions: Iterable[ReviewOpinion], *, returns: int = 0, max_returns: int = 2) -> str:
    items = list(opinions)
    if returns >= max_returns:
        return "停止"
    if any(op.kind == "争议类" for op in items):
        return "步骤1"
    if any(op.kind == "方案类" for op in items):
        return "步骤2"
    if items and all(op.kind == "验证类" for op in items):
        return "我决定"
    return "步骤2"


def route_design_review(opinions: Iterable[ReviewOpinion], *, rewrites: int = 0, max_rewrites: int = 2) -> str:
    items = list(opinions)
    if any(op.kind == "需求类" for op in items):
        return "变更单"
    if any(op.kind == "设计类" for op in items):
        return "停止" if rewrites >= max_rewrites else "重写"
    if any(op.kind == "验证类" for op in items):
        return "探索任务"
    return "通过"


def estimate_rank(points: int) -> int:
    if points not in FIBONACCI:
        raise ValueError(f"points {points} not in Fibonacci subset")
    return FIBONACCI.index(points)


def reconcile_estimates(dev: int, test: int, *, reestimated: bool = False) -> tuple[int, bool, bool]:
    """Return (value, needs_reestimate, disagreed)."""
    gap = abs(estimate_rank(dev) - estimate_rank(test))
    if gap <= 2:
        return max(dev, test), False, False
    if not reestimated:
        return max(dev, test), True, False
    return max(dev, test), False, True


def check_proposal(doc: ProposalDoc, issues: list[Issue], *, capacity: int) -> list[str]:
    errors: list[str] = []
    chapters = doc.chapters or list(PROPOSAL_CHAPTERS)
    for name in PROPOSAL_CHAPTERS:
        if name not in chapters:
            errors.append(f"缺章节: {name}")
    if len(doc.features) > 12:
        errors.append("功能清单超过 12 项")
    known = {"初步做法"} | {issue.code for issue in issues}
    for feature in doc.features:
        if not feature.sources or any(src not in known and not src.startswith("初步") for src in feature.sources):
            errors.append(f"功能无有效来源: {feature.name}")
    pending = [issue for issue in issues if issue.status in {"待定", "未讨论"}]
    risk_codes = {risk.code for risk in doc.risks}
    for issue in pending:
        if issue.code not in risk_codes:
            errors.append(f"待定/未讨论未列入风险: {issue.code}")
        else:
            risk = next(r for r in doc.risks if r.code == issue.code)
            if not risk.verification or not risk.fallback:
                errors.append(f"{issue.code} 缺少验证办法或预案")
    total = doc.estimate_total or sum(f.points for f in doc.features)
    if total > capacity:
        errors.append(f"估算 {total} 超过容量 {capacity}")
    return errors


def check_spec(doc: SpecDoc, issues: list[Issue], sheets: list[ReviewSheet] | None = None) -> list[str]:
    errors: list[str] = []
    chapters = doc.chapters or list(SPEC_CHAPTERS)
    for name in SPEC_CHAPTERS:
        if name not in chapters:
            errors.append(f"缺章节: {name}")
    scenario_ids = {str(s.get("code") or s.get("id")) for s in doc.scenarios}
    if not any(item.priority == "P0" for item in doc.features):
        errors.append("至少要有一个 P0 功能")
    for item in doc.features:
        missing = [
            name
            for name, value in (
                ("priority", item.priority),
                ("impact", item.impact),
                ("scenario", item.scenario),
                ("acceptance", item.acceptance),
                ("sources", item.sources),
            )
            if not value
        ]
        if missing:
            errors.append(f"{item.code} 字段不齐全（缺: {'、'.join(missing)}）")
        if item.scenario and item.scenario not in scenario_ids:
            errors.append(f"{item.code} 对应场景不存在")
    adopted = [i for i in issues if i.status == "采纳"]
    pending = [i for i in issues if i.status in {"待定", "未讨论"}]
    withdrawn = [i for i in issues if i.status == "撤回"]
    text_blob = _spec_text(doc)
    open_codes = {str(q.get("code")) for q in doc.open_questions}
    for issue in pending:
        if issue.code not in open_codes:
            errors.append(f"{issue.code} 未出现在第 4 章")
    for issue in adopted:
        dest = issue.destination if isinstance(issue.destination, list) else [issue.destination]
        if not any(issue.code in text_blob for _ in dest):
            errors.append(f"采纳条目 {issue.code} 未在去向位置出现")
    for item in doc.features:
        if not item.sources:
            errors.append(f"{item.code} 无来源")
    if sheets:
        ops = [op for sheet in sheets for op in sheet.opinions if not op.blocking]
        follow = {str(row.get("code") or row.get("text")) for row in doc.review_followup}
        for op in ops:
            token = op.code or op.text
            if token not in follow and op.text not in follow:
                errors.append(f"评审意见未落实: {token}")
    out_text = " ".join(str(x) for x in doc.out_of_scope)
    for item in doc.features:
        if item.title and item.title in out_text:
            errors.append(f"本版不做内容出现在功能列表: {item.title}")
    for issue in withdrawn:
        if issue.text and issue.text in text_blob:
            errors.append(f"撤回条目内容出现在规格: {issue.code}")
    pending_codes = {i.code for i in pending}
    for item in doc.features:
        if item.priority == "P0" and any(src in pending_codes for src in item.sources):
            if item.code not in open_codes and not any(item.code in str(q) for q in doc.open_questions):
                errors.append(f"P0 {item.code} 建立在待定条目上但第 4 章未说明")
    return errors


def _diagnostic(
    *,
    code: str,
    message: str,
    category: str,
    object_id: str = "",
    field_path: str = "",
    evidence: list[str] | None = None,
    constraint: str = "",
    related_modules: Iterable[str] = (),
    related_interfaces: Iterable[str] = (),
    suggested_scope: Iterable[str] = (),
) -> dict[str, Any]:
    return {
        "code": code,
        "category": category,
        "message": message,
        "object": object_id,
        "field_path": field_path,
        "evidence": list(evidence or []),
        "constraint": constraint,
        "related_modules": sorted(set(related_modules)),
        "related_interfaces": sorted(set(related_interfaces)),
        "suggested_scope": sorted(set(suggested_scope)),
    }


def _valid_design_source_ids(
    spec: SpecDoc, issues: list[Issue], extra_sources: Iterable[str] = ()
) -> set[str]:
    valid: set[str] = {"初步做法", "已批准的需求规格", "需求规格", "SPEC"}
    valid.update(str(item).strip() for item in extra_sources if str(item).strip())
    for item in [*spec.features, *spec.nonfunc]:
        if item.code:
            valid.add(str(item.code))
    for collection in (
        spec.out_of_scope,
        spec.open_questions,
        spec.review_followup,
        spec.scenarios,
        spec.users,
    ):
        for raw in collection:
            if not isinstance(raw, dict):
                continue
            for key in ("code", "id", "item_id"):
                value = raw.get(key)
                if value is not None and str(value).strip():
                    valid.add(str(value).strip())
    for issue in issues:
        if issue.code:
            valid.add(str(issue.code))
    return valid


def _module_cycles(doc: DesignDoc) -> list[list[str]]:
    """Enumerate simple dependency cycles deterministically (real paths only)."""
    graph: dict[str, list[str]] = {}
    for module in doc.modules:
        code = str(module.code or "").strip()
        if not code:
            continue
        deps: list[str] = []
        for dep in module.depends_on:
            dep = str(dep or "").strip()
            if dep and dep != code and dep not in deps:
                deps.append(dep)
        graph[code] = sorted(deps)
    nodes = sorted(graph)
    cycles: dict[tuple[str, ...], list[str]] = {}

    def walk(start: str, node: str, path: list[str], seen: set[str]) -> None:
        for nxt in graph.get(node, []):
            if nxt == start:
                cycle = [*path, start]
                body = cycle[:-1]
                if body:
                    pivot = min(range(len(body)), key=lambda index: body[index])
                    rotated = body[pivot:] + body[:pivot]
                    key = tuple(rotated)
                    if key not in cycles:
                        cycles[key] = [*rotated, rotated[0]]
                continue
            if nxt < start or nxt in seen or nxt not in graph:
                continue
            seen.add(nxt)
            walk(start, nxt, [*path, nxt], seen)
            seen.remove(nxt)

    for start in nodes:
        walk(start, start, [start], {start})
    return [cycles[key] for key in sorted(cycles)]


def _split_boundary_clauses(text: str) -> list[str]:
    parts: list[str] = []
    for chunk in re.split(r"[。；;！!？?\n]+", str(text or "")):
        for piece in re.split(r"[，,]+|(?=但是|然而|不过|但|却)", chunk):
            if piece and piece.strip():
                parts.append(piece.strip())
    return parts


def _normalize_exclusion_phrase(segment: str) -> str:
    cleaned = segment.strip(" \t。.!！?？:：")
    cleaned = re.sub(
        r"^(?:本版|本期|首版)?(?:暂不|不做|不包含|不包括|不支持|不提供|不实现|禁止|排除|不含)\s*",
        "",
        cleaned,
    )
    cleaned = cleaned.strip(" ：:，,")
    return cleaned


def _exclusion_phrases(entry: Any) -> tuple[str, list[str]]:
    if isinstance(entry, dict):
        code = str(entry.get("code") or "").strip()
        raw = str(entry.get("text") or entry.get("title") or "")
        short_title = str(entry.get("title") or "").strip()
        if not short_title and isinstance(entry.get("text"), str):
            # Full-width/ASCII colon usually separates a concise excluded topic
            # from an explanatory boundary sentence.  Match the concise topic
            # deterministically and leave nuanced tail semantics to reviewers.
            head = re.split(r"[：:]", str(entry.get("text") or ""), maxsplit=1)[0].strip()
            if head:
                short_title = head
    else:
        code = ""
        raw = str(entry or "")
        short_title = raw.strip()
    display_raw = re.sub(r"[（(][^）)]*[）)]", "", raw).strip()
    working = re.sub(r"[（(][^）)]*[）)]", "", short_title or raw).strip()
    phrases: list[str] = []

    def add_chunk(chunk: str) -> None:
        chunk = chunk.strip()
        if not chunk:
            return
        if re.match(r"^(?:仅|只|但|而|不过)", chunk) or re.search(
            r"(?:仅|只)(?:作|记录|用于|支持|展示|提供)", chunk
        ):
            # An exception such as "仅记录退款状态" or "学校邮箱仅作可选联系方式"
            # describes allowed scope, not excluded scope.
            return
        normalized = _normalize_exclusion_phrase(chunk)
        normalized = re.sub(r"(?:能力|功能|服务|等)$", "", normalized).strip()
        if not normalized or len(normalized) < 2:
            return
        pieces = [normalized]
        for part in re.split(r"以及|或者|并且", normalized):
            for sub in re.split(
                r"(?<!参)(?<!给)(?<!授)(?<!属)(?<!对)(?<!关)(?<!由)[与和或及]", part
            ):
                candidate = sub.strip()
                if len(candidate) >= 2:
                    pieces.append(candidate)
        expanded: list[str] = []
        for piece in pieces:
            if piece and piece not in expanded:
                expanded.append(piece)
            for core, aliases in (
                ("在线支付", ("线上支付", "网络支付", "移动支付", "微信支付", "支付宝", "支付功能", "支付渠道", "接入支付")),
                ("学号核验", ("学号验证", "学号校验", "核验学号", "校验学号")),
                ("实名认证", ("实名验证",)),
                ("扫码签到", ("扫码",)),
            ):
                if core in piece:
                    for alias in aliases:
                        if alias not in expanded:
                            expanded.append(alias)
        for piece in expanded:
            if piece and piece not in phrases:
                phrases.append(piece)

    for chunk in re.split(r"[、；;\n]+", working):
        # Commas separate explanatory clauses; keep qualifier-bearing topics
        # together where possible, but still split obvious multi-topic lists.
        if re.search(r"(?:仅|只)(?:作|记录|用于|支持|展示|提供)", chunk):
            add_chunk(re.split(r"[，,]", chunk)[0])
            continue
        for inner in re.split(r"[，,]+", chunk):
            add_chunk(inner)
    label = f"{code} {display_raw}".strip() if code else display_raw
    return label, phrases


_NEGATION_BEFORE = re.compile(
    r"(?:本版|本期|首版)?(?:暂不|不做|不包含|不包括|不支持|不提供|不实现|不涉及|"
    r"不接入|不纳入|不采用|禁止|不得|不允许|无需|不需要|不强制|不要求|不含|"
    r"排除|没有|无|非|未)"
)
_NEGATION_AFTER = re.compile(
    r"^\s*(?:暂不|不做|不包含|不包括|不支持|不提供|不实现|不涉及|不接入|"
    r"不纳入|禁止|不得|不允许|排除|不在本期)"
)


def _clause_negates_term(clause: str, start: int, end: int) -> bool:
    prefix = clause[max(0, start - 14) : start]
    # Directly adjacent "不/无/非/未 + term" (for example "不绑定账号" or
    # "无学号核验") is a negation without treating "不仅支持..." as negated.
    if prefix.endswith(("不", "无", "非", "未")):
        return True
    for match in _NEGATION_BEFORE.finditer(prefix):
        cue = match.group(0)
        before_cue = prefix[: match.start()]
        core = cue
        for prefix_word in ("本版", "本期", "首版"):
            if core.startswith(prefix_word):
                core = core[len(prefix_word) :]
        if core in {"禁止", "不得", "允许", "要求"} and before_cue.endswith(
            ("不", "并非", "不是", "未")
        ):
            continue
        return True
    suffix = clause[end : end + 16]
    if _NEGATION_AFTER.match(suffix):
        return True
    return False


def _positive_boundary_matches(text: str, phrases: list[str]) -> list[tuple[str, str]]:
    matches: list[tuple[str, str]] = []
    for clause in _split_boundary_clauses(text):
        lowered = clause.lower()
        for phrase in phrases:
            needle = phrase.lower()
            start = lowered.find(needle)
            while start != -1:
                end = start + len(needle)
                if not _clause_negates_term(clause, start, end):
                    matches.append((phrase, clause))
                    break
                start = lowered.find(needle, start + 1)
    return matches


def _boundary_text_diagnostics(
    *,
    doc: DesignDoc,
    spec: SpecDoc,
    field_path: str,
    text: str,
    object_id: str,
    phrases: list[tuple[str, str, list[str]]],
    related_modules: Iterable[str] = (),
    related_interfaces: Iterable[str] = (),
    global_scope: bool = False,
) -> list[dict[str, Any]]:
    diagnostics: list[dict[str, Any]] = []
    if not str(text or "").strip():
        return diagnostics
    all_modules = [str(module.code or "").strip() for module in doc.modules if str(module.code or "").strip()]
    for title, phrase, raw_phrases in phrases:
        for matched_phrase, clause in _positive_boundary_matches(text, raw_phrases):
            diagnostics.append(
                _diagnostic(
                    code="out_of_scope_implementation",
                    message=f"本版不做内容出现在设计内容: {title}（命中“{matched_phrase}”）",
                    category="boundary",
                    object_id=object_id,
                    field_path=field_path,
                    evidence=[f"本版不做：{title}", f"命中片段：{matched_phrase}", f"设计原文：{clause}"],
                    constraint=f"不得实现本版不做内容：{title}",
                    related_modules=all_modules if global_scope else related_modules,
                    related_interfaces=related_interfaces,
                    suggested_scope=all_modules if global_scope else related_modules,
                )
            )
    return diagnostics


def design_diagnostics(
    doc: DesignDoc,
    spec: SpecDoc,
    issues: list[Issue],
    *,
    max_modules: int = 10,
    extra_sources: Iterable[str] = (),
) -> list[dict[str, Any]]:
    diagnostics: list[dict[str, Any]] = []
    chapters = doc.chapters or list(DESIGN_CHAPTERS)
    for name in DESIGN_CHAPTERS:
        if name not in chapters:
            diagnostics.append(
                _diagnostic(
                    code="missing_chapter",
                    message=f"缺章节: {name}",
                    category="structure",
                    object_id="chapters",
                    field_path="chapters",
                    evidence=[f"缺少章节 {name}"],
                    constraint="设计必须包含全部固定章节",
                )
            )
    if len(doc.modules) > max_modules:
        diagnostics.append(
            _diagnostic(
                code="too_many_modules",
                message=f"模块数 {len(doc.modules)} 超过 {max_modules}",
                category="structure",
                object_id="modules",
                field_path="modules",
                evidence=[f"当前模块数 {len(doc.modules)}，上限 {max_modules}"],
                constraint=f"模块数不得超过 {max_modules}",
            )
        )
    modules: dict[str, Any] = {}
    module_index_by_code: dict[str, int] = {}
    for index, module in enumerate(doc.modules):
        code = str(module.code or "").strip()
        if not code:
            diagnostics.append(
                _diagnostic(
                    code="empty_module_id",
                    message=f"模块编号为空: modules[{index}]",
                    category="structure",
                    object_id=f"modules[{index}]",
                    field_path=f"modules[{index}].code",
                    evidence=["code 为空"],
                    constraint="模块必须有唯一非空编号",
                )
            )
            continue
        if code in modules:
            diagnostics.append(
                _diagnostic(
                    code="duplicate_module_id",
                    message=f"模块编号重复: {code}",
                    category="structure",
                    object_id=code,
                    field_path=f"modules[{index}].code",
                    evidence=[f"第 {module_index_by_code[code] + 1} 项与第 {index + 1} 项同为 {code}"],
                    constraint="模块编号必须唯一",
                )
            )
            continue
        modules[code] = module
        module_index_by_code[code] = index
    valid_sources = _valid_design_source_ids(spec, issues, extra_sources)
    for index, module in enumerate(doc.modules):
        code = str(module.code or "").strip()
        object_id = code or f"modules[{index}]"
        if not module.sources:
            diagnostics.append(
                _diagnostic(
                    code="module_missing_source",
                    message=f"模块无来源: {object_id}",
                    category="coverage",
                    object_id=object_id,
                    field_path=f"modules[{index}].sources",
                    evidence=[f"{object_id} sources 为空"],
                    constraint="每个模块必须声明可追溯来源",
                    related_modules=[object_id],
                )
            )
        for source_index, source in enumerate(module.sources):
            if str(source) not in valid_sources:
                diagnostics.append(
                    _diagnostic(
                        code="unknown_source",
                        message=f"{object_id} 来源不存在: {source}",
                        category="coverage",
                        object_id=object_id,
                        field_path=f"modules[{index}].sources[{source_index}]",
                        evidence=[f"来源 {source} 不在当前 SPEC/争议清单中"],
                        constraint="模块来源必须引用真实存在的 SPEC 条目或合法来源类型",
                        related_modules=[object_id],
                    )
                )
        for dep_index, dep in enumerate(module.depends_on):
            dep_code = str(dep or "").strip()
            if dep_code == code:
                diagnostics.append(
                    _diagnostic(
                        code="self_dependency",
                        message=f"{object_id} 存在自依赖: {dep_code}",
                        category="dependency",
                        object_id=object_id,
                        field_path=f"modules[{index}].depends_on[{dep_index}]",
                        evidence=[f"{object_id} -> {dep_code}"],
                        constraint="模块不得依赖自身",
                        related_modules=[object_id],
                    )
                )
            elif dep_code not in modules:
                diagnostics.append(
                    _diagnostic(
                        code="unknown_dependency",
                        message=f"{object_id} 依赖不存在: {dep_code}",
                        category="dependency",
                        object_id=object_id,
                        field_path=f"modules[{index}].depends_on[{dep_index}]",
                        evidence=[f"{object_id} 依赖 {dep_code}，但模块未定义"],
                        constraint="depends_on 只能引用已定义模块",
                        related_modules=[object_id],
                    )
                )
    for cycle in _module_cycles(doc):
        cycle_modules = list(dict.fromkeys(cycle))
        cycle_set = set(cycle_modules)
        edges = [
            f"{cycle[index]} -> {cycle[index + 1]}"
            for index in range(len(cycle) - 1)
        ]
        related_interfaces = sorted(
            {
                str(iface.code)
                for iface in doc.interfaces
                if str(iface.provider) in cycle_set
                or any(str(consumer) in cycle_set for consumer in iface.consumers)
            }
        )
        cycle_diagnostic = _diagnostic(
            code="module_cycle",
            message="模块依赖成环: " + " -> ".join(cycle),
            category="dependency",
            object_id=",".join(cycle_modules),
            field_path="modules[].depends_on",
            evidence=[
                "环路: " + " -> ".join(cycle),
                "相关边: " + ", ".join(edges),
                "相关模块: " + ", ".join(cycle_modules),
            ]
            + ([f"相关接口: {', '.join(related_interfaces)}"] if related_interfaces else []),
            constraint="模块构建依赖必须是有向无环图；修复依赖方向，保留真实业务能力",
            related_modules=cycle_modules,
            related_interfaces=related_interfaces,
            suggested_scope=cycle_modules,
        )
        cycle_diagnostic["edges"] = [
            {"from": cycle[index], "to": cycle[index + 1]}
            for index in range(len(cycle) - 1)
        ]
        cycle_diagnostic["required_change"] = (
            "实际修改以下模块的 depends_on 数组以断开环路："
            + "、".join(cycle_modules)
            + "；保留不构成环的依赖、模块职责与业务能力，系统不会自动删边。"
        )
        diagnostics.append(cycle_diagnostic)
    seen_interfaces: dict[str, int] = {}
    for index, iface in enumerate(doc.interfaces):
        code = str(iface.code or "").strip()
        object_id = code or f"interfaces[{index}]"
        if not code:
            diagnostics.append(
                _diagnostic(
                    code="empty_interface_id",
                    message=f"接口编号为空: interfaces[{index}]",
                    category="structure",
                    object_id=object_id,
                    field_path=f"interfaces[{index}].code",
                    evidence=["code 为空"],
                    constraint="接口必须有唯一非空编号",
                )
            )
        elif code in seen_interfaces:
            diagnostics.append(
                _diagnostic(
                    code="duplicate_interface_id",
                    message=f"接口编号重复: {code}",
                    category="structure",
                    object_id=code,
                    field_path=f"interfaces[{index}].code",
                    evidence=[f"第 {seen_interfaces[code] + 1} 项与第 {index + 1} 项同为 {code}"],
                    constraint="接口编号必须唯一",
                )
            )
        else:
            seen_interfaces[code] = index
        provider = str(iface.provider or "").strip()
        consumers = [str(item or "").strip() for item in iface.consumers]
        if provider not in modules:
            diagnostics.append(
                _diagnostic(
                    code="unknown_interface_provider",
                    message=f"接口提供方不存在: {object_id}",
                    category="interface",
                    object_id=object_id,
                    field_path=f"interfaces[{index}].provider",
                    evidence=[f"provider={provider!r}"],
                    constraint="接口提供方必须是已定义模块",
                    related_interfaces=[object_id],
                )
            )
        elif code and code not in modules[provider].provides:
            diagnostics.append(
                _diagnostic(
                    code="interface_not_declared",
                    message=f"接口 {object_id} 未在提供方 {provider} 的 provides 中声明",
                    category="interface",
                    object_id=object_id,
                    field_path=f"interfaces[{index}].code",
                    evidence=[f"provider {provider}.provides 缺少 {code}"],
                    constraint="接口必须在提供方 provides 中声明",
                    related_modules=[provider],
                    related_interfaces=[object_id],
                )
            )
        if not consumers:
            diagnostics.append(
                _diagnostic(
                    code="interface_no_consumers",
                    message=f"接口缺少调用方: {object_id}",
                    category="interface",
                    object_id=object_id,
                    field_path=f"interfaces[{index}].consumers",
                    evidence=["consumers 为空"],
                    constraint="接口必须有至少一个调用方模块",
                    related_modules=[provider] if provider in modules else [],
                    related_interfaces=[object_id],
                )
            )
        for consumer_index, consumer in enumerate(consumers):
            if consumer not in modules:
                diagnostics.append(
                    _diagnostic(
                        code="unknown_interface_consumer",
                        message=f"接口调用方不存在: {object_id}/{consumer}",
                        category="interface",
                        object_id=object_id,
                        field_path=f"interfaces[{index}].consumers[{consumer_index}]",
                        evidence=[f"consumer={consumer!r}"],
                        constraint="接口调用方必须是已定义模块",
                        related_modules=[provider] if provider in modules else [],
                        related_interfaces=[object_id],
                    )
                )

    # Out-of-scope checks: classify clauses before matching so a negated
    # boundary statement (for example "无学号核验") is not mistaken for an
    # implementation, while mixed sentences still fail on their positive part.
    phrase_entries: list[tuple[str, str, list[str]]] = []
    for entry in spec.out_of_scope:
        title, phrases = _exclusion_phrases(entry)
        if title and phrases:
            phrase_entries.append((title, title, phrases))
    if phrase_entries:
        for index, module in enumerate(doc.modules):
            code = str(module.code or "").strip() or f"modules[{index}]"
            related_interfaces = sorted(
                {
                    str(iface.code)
                    for iface in doc.interfaces
                    if str(iface.provider) == code
                    or any(str(consumer) == code for consumer in iface.consumers)
                }
            )
            for field_name, value in (("name", module.name), ("responsibility", module.responsibility)):
                diagnostics.extend(
                    _boundary_text_diagnostics(
                        doc=doc,
                        spec=spec,
                        field_path=f"modules[{index}].{field_name}",
                        text=str(value or ""),
                        object_id=code,
                        phrases=phrase_entries,
                        related_modules=[code],
                        related_interfaces=related_interfaces,
                    )
                )
            for data_index, data_item in enumerate(module.data):
                diagnostics.extend(
                    _boundary_text_diagnostics(
                        doc=doc,
                        spec=spec,
                        field_path=f"modules[{index}].data[{data_index}]",
                        text=str(data_item or ""),
                        object_id=code,
                        phrases=phrase_entries,
                        related_modules=[code],
                        related_interfaces=related_interfaces,
                    )
                )
        for index, iface in enumerate(doc.interfaces):
            code = str(iface.code or "").strip() or f"interfaces[{index}]"
            related_modules = {
                str(item)
                for item in [iface.provider, *iface.consumers]
                if str(item or "").strip()
            }
            for group_name in ("inputs", "outputs"):
                for field_index, field in enumerate(getattr(iface, group_name)):
                    for part_name in ("name", "description"):
                        value = getattr(field, part_name, "")
                        diagnostics.extend(
                            _boundary_text_diagnostics(
                                doc=doc,
                                spec=spec,
                                field_path=f"interfaces[{index}].{group_name}[{field_index}].{part_name}",
                                text=str(value or ""),
                                object_id=code,
                                phrases=phrase_entries,
                                related_modules=related_modules,
                                related_interfaces=[code],
                            )
                        )
            for error_index, error in enumerate(iface.errors):
                diagnostics.extend(
                    _boundary_text_diagnostics(
                        doc=doc,
                        spec=spec,
                        field_path=f"interfaces[{index}].errors[{error_index}]",
                        text=str(error or ""),
                        object_id=code,
                        phrases=phrase_entries,
                        related_modules=related_modules,
                        related_interfaces=[code],
                    )
                )
        for collection_name, collection in (
            ("data", doc.data),
            ("decisions", doc.decisions),
            ("contingencies", doc.contingencies),
        ):
            for item_index, item in enumerate(collection):
                if isinstance(item, dict):
                    for key, value in item.items():
                        if not isinstance(value, str) or key in {"code", "type"}:
                            continue
                        diagnostics.extend(
                            _boundary_text_diagnostics(
                                doc=doc,
                                spec=spec,
                                field_path=f"{collection_name}[{item_index}].{key}",
                                text=value,
                                object_id=str(item.get("code") or f"{collection_name}[{item_index}]"),
                                phrases=phrase_entries,
                                global_scope=True,
                            )
                        )
                elif isinstance(item, str):
                    diagnostics.extend(
                        _boundary_text_diagnostics(
                            doc=doc,
                            spec=spec,
                            field_path=f"{collection_name}[{item_index}]",
                            text=item,
                            object_id=f"{collection_name}[{item_index}]",
                            phrases=phrase_entries,
                            global_scope=True,
                        )
                    )
        diagnostics.extend(
            _boundary_text_diagnostics(
                doc=doc,
                spec=spec,
                field_path="appendix",
                text=str(doc.appendix or ""),
                object_id="appendix",
                phrases=phrase_entries,
                global_scope=True,
            )
        )

    p_items = [feature for feature in spec.features if feature.priority in {"P0", "P1"}]
    covered: set[str] = set()
    for module in doc.modules:
        covered.update(str(source) for source in module.sources)
    for item in p_items:
        if item.code not in covered:
            diagnostics.append(
                _diagnostic(
                    code="missing_feature_coverage",
                    message=f"{item.code} 没有对应模块",
                    category="coverage",
                    object_id=item.code,
                    field_path="modules[].sources",
                    evidence=[f"P0/P1 功能 {item.code}（{item.title}）未被任何模块 sources 引用"],
                    constraint=f"{item.priority} 功能 {item.code} 必须至少由一个模块承担",
                )
            )
    pending = [issue for issue in issues if issue.status in {"待定", "未讨论"}]
    contig = {str(item.get("code")) for item in doc.contingencies}
    for issue in pending:
        if issue.code not in contig:
            diagnostics.append(
                _diagnostic(
                    code="missing_contingency",
                    message=f"{issue.code} 影响设计但第 6 章无预案",
                    category="structure",
                    object_id=issue.code,
                    field_path="contingencies",
                    evidence=[f"待定/未讨论条目 {issue.code} 未出现在 contingencies"],
                    constraint="影响设计的待定事项必须提供预案",
                )
            )
    return diagnostics


def check_design(
    doc: DesignDoc,
    spec: SpecDoc,
    issues: list[Issue],
    *,
    max_modules: int = 10,
    extra_sources: Iterable[str] = (),
) -> list[str]:
    return [
        str(item["message"])
        for item in design_diagnostics(
            doc,
            spec,
            issues,
            max_modules=max_modules,
            extra_sources=extra_sources,
        )
    ]


def _known_plan_sources(
    spec: SpecDoc, design: DesignDoc, extra_sources: Iterable[str] = ()
) -> set[str]:
    known = (
        {item.code for item in spec.features + spec.nonfunc}
        | {module.code for module in design.modules}
        | {item.code for item in design.interfaces}
        | {
            str(item.get("code"))
            for item in design.decisions
            if item.get("code")
        }
        | {str(item.get("code")) for item in design.data if item.get("code")}
        | {str(item).strip() for item in extra_sources if str(item).strip()}
    )
    return {item for item in known if item}


def check_work_packages(
    graph: TaskGraph,
    spec: SpecDoc,
    design: DesignDoc,
    *,
    extra_sources: Iterable[str] = (),
    min_packages: int = 3,
    max_packages: int = 10,
) -> list[str]:
    packages = graph.work_packages
    if not packages:
        return []
    errors: list[str] = []
    if not min_packages <= len(packages) <= max_packages:
        errors.append(
            f"工作包数量 {len(packages)} 需在 {min_packages}-{max_packages} 之间"
        )
    seen: set[str] = set()
    modules = {module.code for module in design.modules}
    known = _known_plan_sources(spec, design, extra_sources)
    for package in packages:
        if package.code in seen:
            errors.append(f"工作包编号重复: {package.code}")
        seen.add(package.code)
        if not package.title.strip():
            errors.append(f"{package.code} 缺少标题")
        if package.module not in modules:
            errors.append(f"{package.code} 的所属模块无效: {package.module}")
        if not package.sources:
            errors.append(f"{package.code} 缺少来源")
        for source in package.sources:
            if source not in known:
                errors.append(f"{package.code} 来源不存在: {source}")
    if graph.tasks:
        counts = {package.code: 0 for package in packages}
        for task in graph.tasks:
            if task.parent in counts:
                counts[task.parent] += 1
        for code, count in counts.items():
            if count < 1:
                errors.append(f"{code} 至少需要 1 个叶子任务，当前 {count} 个")
    return errors


def _acceptance_cmd_error(cmd: list[str]) -> str | None:
    """验收命令必须可被执行器直接运行：argv 数组、无 shell 元字符、白名单前缀。

    与执行期共用 profile 与 command_allowed，避免生成后才被白名单拒绝。
    """
    from app.settings import load_profile
    from app.tools.sandbox import command_allowed, command_executable, split_simple_command

    if not cmd:
        return "命令为空"
    normalized = split_simple_command(cmd)
    profile = load_profile()
    if command_allowed(normalized, profile["whitelist_prefixes"], profile.get("forbidden_prefixes")):
        if normalized[0] in {"grep", "test"} and not command_executable(normalized[0]):
            return f"当前执行主机缺少 {normalized[0]}；请用 node --test 或 python -m pytest 的测试文件表达检查"
        return None
    meta_chars = sorted({ch for arg in normalized for ch in str(arg) if ch in ";&|`$<>"})
    command_preview = str(normalized)[:200]
    detail = f"命令不在执行白名单或含 shell 元字符: {command_preview}"
    if meta_chars:
        detail += f"（参数中出现禁用字符 {''.join(meta_chars)}，包括正则/引号内也不能使用）"
    executable = str(normalized[0]).rsplit("/", 1)[-1] if normalized else ""
    args = [str(arg) for arg in normalized[1:]]
    is_inline_code = (
        executable in {"python", "python3"} and any(arg == "-c" or arg.startswith("-c") for arg in args)
    ) or (
        executable in {"node", "nodejs"}
        and any(arg in {"-e", "--eval"} or arg.startswith("--eval=") for arg in args)
    ) or (
        executable in {"sh", "bash", "zsh"} and any(arg == "-c" or arg.startswith("-c") for arg in args)
    )
    if is_inline_code:
        detail += (
            "（检测到内联解释器代码：禁止使用 python -c、node -e、sh -c 等内联脚本，即使不含元字符也不允许；"
            "请把最小行为检查写入测试文件并纳入本任务 write_set/outputs，再使用 python -m pytest 或 node --test 运行）"
        )
    return (
        detail + "；所有参数都禁止 ; & | ` $ < >。将复杂检查写入测试文件并纳入写集和输出，"
        "使用 node --test tests/xxx.test.js 或 python -m pytest 执行，不要内联代码或拼接 shell 命令"
    )


def check_task_acceptance(task: TaskCard) -> list[str]:
    """Share command validation between package retries and final graph checks."""
    errors: list[str] = []
    if not task.acceptance or any(not item.cmd for item in task.acceptance):
        errors.append(f"{task.code} 验收命令为空")
    for item in task.acceptance:
        if item.cmd:
            bad = _acceptance_cmd_error(item.cmd)
            if bad:
                errors.append(f"{task.code} 验收命令不可执行: {bad}")
    return errors


def _preflight_command_paths(cmd: list[str]) -> list[str]:
    paths: list[str] = []
    skip = {"python", "python3", "node", "nodejs", "npm", "npx", "pnpm", "yarn", "pytest",
            "-m", "run", "test", "--test", "-q", "-v", "--", "--runInBand"}
    for raw in cmd:
        arg = str(raw)
        if not arg or arg in skip or arg.startswith("-"):
            continue
        token = arg.split("::", 1)[0].strip()
        if not token or token in skip:
            continue
        if token.startswith(("./", "../", "/")) or "/" in token or re.search(r"\.[A-Za-z0-9]{1,8}$", token):
            paths.append(token)
    return paths


def _scan_repo_baseline(root: Any) -> tuple[set[str], set[str], str | None]:
    """Read a trusted existing baseline without confusing unreadable with empty."""
    import os
    from pathlib import Path

    if root is None:
        # No repository baseline is available yet (for example before a run
        # worktree exists): declarations are still checked against empty.
        return set(), set(), None
    path = Path(root)
    try:
        info = os.stat(path)
    except FileNotFoundError:
        return set(), set(), None
    except OSError as exc:
        return set(), set(), f"无法读取已有仓库基线 {path}: {exc}"
    if not os.path.isdir(path):
        return set(), set(), f"已有仓库基线不是可读目录: {path}"
    existing: set[str] = set()
    existing_dirs: set[str] = set()

    def walk(directory: Path, prefix: str) -> None:
        with os.scandir(directory) as iterator:
            for entry in iterator:
                if entry.name in {".git", "node_modules"}:
                    continue
                rel = f"{prefix}/{entry.name}" if prefix else entry.name
                if entry.is_dir(follow_symlinks=False):
                    existing_dirs.add(rel)
                    walk(Path(entry.path), rel)
                elif entry.is_file(follow_symlinks=True):
                    existing.add(rel)

    try:
        walk(path, "")
    except OSError as exc:
        return set(), set(), f"无法读取已有仓库基线 {path}: {exc}"
    return existing, existing_dirs, None


def plan_preflight_diagnostics(graph: TaskGraph, repo_root: Any) -> list[dict[str, Any]]:
    """Static plan-stage preflight; never executes acceptance commands."""
    from pathlib import Path

    existing, existing_dirs, baseline_error = _scan_repo_baseline(repo_root)
    tasks = {task.code: task for task in graph.tasks}

    def ancestors(code: str) -> set[str]:
        seen: set[str] = set()
        stack = list((tasks.get(code).depends_on if tasks.get(code) else []) or [])
        while stack:
            item = stack.pop()
            if item in seen or item not in tasks:
                continue
            seen.add(item)
            stack.extend(tasks[item].depends_on)
        return seen

    def outputs_of(codes: Iterable[str]) -> set[str]:
        result: set[str] = set()
        for code in codes:
            task = tasks.get(code)
            if task:
                result.update(str(item).replace("\\", "/").lstrip("./") for item in task.outputs)
        return result

    findings: list[dict[str, Any]] = []
    if baseline_error:
        findings.append({
            "severity": "error", "code": "plan_baseline_unreadable",
            "task": "", "command": [], "path": str(repo_root),
            "reason": baseline_error,
            "allowed_fix": "确认项目仓库基线可读后重试；不能把暂时不可读的已有仓库当作空仓库跳过路径声明检查",
        })
    for task in graph.tasks:
        own = {str(item).replace("\\", "/").lstrip("./") for item in task.outputs}
        own_writes = {str(item).replace("\\", "/").lstrip("./") for item in task.write_set}
        pred_outputs = outputs_of(ancestors(task.code))
        pred_writes: set[str] = set()
        for code in ancestors(task.code):
            pred = tasks.get(code)
            if pred:
                pred_writes.update(str(item).replace("\\", "/").lstrip("./") for item in pred.write_set)
        for item in task.acceptance:
            command = list(item.cmd)
            bad = _acceptance_cmd_error(command)
            if bad:
                findings.append({
                    "severity": "error", "code": "acceptance_command_invalid",
                    "task": task.code, "command": command, "path": "", "reason": bad,
                    "allowed_fix": "改为白名单内的直接 argv 命令（如 python -m pytest 测试文件 或 node --test 测试文件），不要使用 shell、内联代码或不存在的工具",
                })
                continue
            for raw_path in _preflight_command_paths(command):
                path = raw_path.replace("\\", "/")
                if "'" in path or '"' in path:
                    findings.append({
                        "severity": "error", "code": "acceptance_command_invalid",
                        "task": task.code, "command": command, "path": path,
                        "reason": "参数不能包含引号；命令按 argv 直接执行",
                        "allowed_fix": "去掉引号并直接传入相对路径参数",
                    })
                    continue
                if path.startswith("/") or ".." in Path(path).parts:
                    findings.append({
                        "severity": "error", "code": "invalid_path",
                        "task": task.code, "command": command, "path": path,
                        "reason": "验收路径必须是工作目录内的相对路径且不能越界",
                        "allowed_fix": "改为仓库工作目录内的相对路径（不要使用绝对路径或 ..）",
                    })
                    continue
                clean = path.lstrip("./").rstrip("/")
                if clean in existing or clean in existing_dirs:
                    continue
                def covered(candidates: set[str]) -> bool:
                    return any(clean == cand or clean.startswith(cand.rstrip("/") + "/")
                               or cand.startswith(clean.rstrip("/") + "/") for cand in candidates)
                if covered(own) or covered(own_writes):
                    continue
                if covered(pred_outputs) or covered(pred_writes):
                    continue
                owners = [
                    other.code for other in graph.tasks
                    if covered({str(p).replace("\\", "/").lstrip("./") for p in other.outputs})
                    or covered({str(p).replace("\\", "/").lstrip("./") for p in other.write_set})
                ]
                if not owners:
                    reason = "仓库中不存在该文件，且没有任何任务承诺产出它"
                    fix = f"将 {clean} 加入本任务或前置任务的 outputs/write_set，或修改验收命令指向已承诺产出/已存在的文件"
                else:
                    reason = (
                        f"该路径只由 {', '.join(owners)} 声明；它们属于后继或无关任务，"
                        "不是当前任务的可传递前置（successor/非前置）"
                    )
                    fix = f"为本任务添加对 {owners[0]} 的显式 depends_on（形成可传递前置），或把 {clean} 纳入本任务 outputs/write_set"
                findings.append({
                    "severity": "error", "code": "missing_plan_output",
                    "task": task.code, "command": command, "path": clean,
                    "reason": reason, "allowed_fix": fix,
                })
        for path in sorted(own_writes):
            if not path or any(ch in path for ch in "*?[]"):
                continue
            if path.startswith("/") or ".." in Path(path).parts:
                continue
            if path in own or path in existing:
                continue
            if any(other.outputs and any(
                str(o).lstrip("./") == path or str(o).lstrip("./").startswith(path.rstrip("/") + "/")
                for o in other.outputs
            ) for other in graph.tasks):
                continue
            findings.append({
                "severity": "suggestion", "code": "write_set_without_output",
                "task": task.code, "command": [], "path": path,
                "reason": f"写集允许修改 {path}，但没有任务明确承诺产出该文件",
                "allowed_fix": f"若要生成 {path}，把它加入本任务 outputs；否则缩小 write_set 仅保留实际产出/修改路径",
            })
    return findings


def check_task_graph(
    graph: TaskGraph,
    spec: SpecDoc,
    design: DesignDoc,
    capacity: int,
    *,
    extra_sources: Iterable[str] = (),
    repo_root: Any = None,
) -> list[str]:
    errors: list[str] = []
    if not graph.tasks:
        return ["任务图为空"]
    tasks: dict[str, TaskCard] = {}
    for task in graph.tasks:
        if task.code in tasks:
            errors.append(f"任务编号重复: {task.code}")
        else:
            tasks[task.code] = task
    known = _known_plan_sources(spec, design, extra_sources)
    for task in graph.tasks:
        errors.extend(check_task_acceptance(task))
        if task.code in task.depends_on:
            errors.append(f"{task.code} 存在自依赖")
        if task.points > 8:
            errors.append(f"{task.code} 点数超过 8")
        if len(task.write_set) > 8:
            errors.append(f"{task.code} 写集文件超过 8")
        for dep in task.depends_on:
            if dep not in tasks:
                errors.append(f"{task.code} 悬空依赖 {dep}")
        for src in task.sources:
            if src not in known:
                errors.append(f"{task.code} 来源不存在: {src}")
        for ref in task.inputs:
            if ref.startswith("C") and ref not in {c.code for c in design.interfaces}:
                errors.append(f"{task.code} 输入引用不存在: {ref}")
            elif "/" in ref or ref.endswith(".py"):
                produced = any(ref in other.outputs for other in graph.tasks if other.code in task.depends_on)
                if not produced and ref not in {c.code for c in design.interfaces}:
                    errors.append(f"{task.code} 输入引用不存在: {ref}")
    errors.extend(check_work_packages(graph, spec, design, extra_sources=extra_sources))
    if graph.work_packages:
        package_codes = {package.code for package in graph.work_packages}
        for task in graph.tasks:
            if not task.parent:
                errors.append(f"{task.code} 缺少所属工作包")
            elif task.parent not in package_codes:
                errors.append(f"{task.code} 的工作包不存在: {task.parent}")
    elif any(task.parent for task in graph.tasks):
        errors.append("任务引用了工作包，但计划未声明 work_packages")
    if _task_cycle(graph):
        errors.append("任务图有环: " + " -> ".join(_task_cycle(graph) or []))
    for item in spec.features:
        if item.priority not in {"P0", "P1"}:
            continue
        impl = [t for t in graph.tasks if item.code in t.sources and t.kind in {"impl", "integration"}]
        test = [t for t in graph.tasks if item.code in t.sources and t.kind == "test"]
        if not impl:
            errors.append(f"{item.code} 缺少实现任务")
        if not test:
            errors.append(f"{item.code} 缺少测试任务")
    total = sum(t.points for t in graph.tasks)
    if total > capacity:
        errors.append(f"总点数 {total} 超过容量 {capacity}")
    errors.extend(_write_set_overlap_errors(graph))
    from app.execution.task_contract import check_graph_contract

    errors.extend(check_graph_contract(graph, spec, design, extra_sources=extra_sources))
    for finding in plan_preflight_diagnostics(graph, repo_root):
        if finding.get("severity") != "error":
            continue
        prefix = f"{finding['task']} " if finding.get("task") else ""
        errors.append(
            f"{prefix}计划预检失败 [{finding['code']}] "
            f"path={finding['path'] or '-'} cmd={finding['command']}: {finding['reason']}；"
            f"修复建议：{finding['allowed_fix']}"
        )
    return errors


def critical_path(graph: TaskGraph) -> list[str]:
    tasks = {t.code: t for t in graph.tasks}
    remaining: dict[str, int] = {}

    def walk(code: str) -> int:
        if code in remaining:
            return remaining[code]
        task = tasks[code]
        downstream = [other.code for other in graph.tasks if code in other.depends_on]
        extra = max((walk(d) for d in downstream), default=0)
        remaining[code] = task.points + extra
        return remaining[code]

    for code in tasks:
        walk(code)
    if not remaining:
        return []
    start = max(remaining, key=lambda c: (remaining[c], -{"P0": 3, "P1": 2, "P2": 1}[tasks[c].priority], c))
    path = [start]
    current = start
    while True:
        downs = [o.code for o in graph.tasks if current in o.depends_on]
        if not downs:
            break
        current = max(downs, key=lambda c: remaining[c])
        path.append(current)
    return path


def plan_schedule(graph: TaskGraph) -> dict[str, object]:
    """Forward/backward CPM on the current plan, measured in task points.

    ``on_critical_path`` is membership in ``critical_path(graph)``, not a
    local ``slack == 0`` inference (equal-length branches can all have zero
    slack while only one path is returned).
    """

    empty: dict[str, object] = {"span": 0, "unit": "points", "critical_path": [], "tasks": []}
    if not graph.tasks:
        return empty

    tasks = {task.code: task for task in graph.tasks}
    es: dict[str, int] = {}
    ef: dict[str, int] = {}

    def earliest(code: str) -> tuple[int, int]:
        if code in es:
            return es[code], ef[code]
        start = 0
        for pred in tasks[code].depends_on:
            if pred not in tasks:
                continue
            start = max(start, earliest(pred)[1])
        es[code] = start
        ef[code] = start + tasks[code].points
        return es[code], ef[code]

    for code in tasks:
        earliest(code)
    span = max(ef.values(), default=0)

    successors: dict[str, list[str]] = defaultdict(list)
    for task in graph.tasks:
        for pred in task.depends_on:
            if pred in tasks:
                successors[pred].append(task.code)

    ls: dict[str, int] = {}
    lf: dict[str, int] = {}

    def latest(code: str) -> tuple[int, int]:
        if code in lf:
            return ls[code], lf[code]
        downs = [succ for succ in successors[code] if succ in tasks]
        finish = span if not downs else min(latest(succ)[0] for succ in downs)
        lf[code] = finish
        ls[code] = finish - tasks[code].points
        return ls[code], lf[code]

    for code in tasks:
        latest(code)

    path = critical_path(graph)
    on_path = set(path)
    rows: list[dict[str, object]] = []
    for task in graph.tasks:
        slack = ls[task.code] - es[task.code]
        rows.append(
            {
                "code": task.code,
                "title": task.title,
                "points": task.points,
                "depends_on": list(task.depends_on),
                "role": task.role,
                "es": es[task.code],
                "ef": ef[task.code],
                "ls": ls[task.code],
                "lf": lf[task.code],
                "slack": slack,
                "on_critical_path": task.code in on_path,
            }
        )
    return {"span": span, "unit": "points", "critical_path": path, "tasks": rows}


def _write_set_overlap_errors(graph: TaskGraph) -> list[str]:
    errors: list[str] = []
    reachable = _reachable(graph)
    for i, a in enumerate(graph.tasks):
        for b in graph.tasks[i + 1 :]:
            if _overlap(a.write_set, b.write_set):
                if b.code not in reachable[a.code] and a.code not in reachable[b.code]:
                    errors.append(f"写集重叠无依赖: {a.code} / {b.code}")
    return errors


def _overlap(left: list[str], right: list[str]) -> bool:
    for a in left:
        for b in right:
            if a == b or a.startswith(b.rstrip("/") + "/") or b.startswith(a.rstrip("/") + "/"):
                return True
    return False


def _reachable(graph: TaskGraph) -> dict[str, set[str]]:
    edges: dict[str, list[str]] = defaultdict(list)
    for task in graph.tasks:
        for dep in task.depends_on:
            edges[dep].append(task.code)
    result: dict[str, set[str]] = {}
    for task in graph.tasks:
        seen: set[str] = set()
        queue = deque(edges[task.code])
        while queue:
            node = queue.popleft()
            if node in seen:
                continue
            seen.add(node)
            queue.extend(edges[node])
        result[task.code] = seen
    return result


def _task_cycle(graph: TaskGraph) -> list[str] | None:
    return _cycle({t.code: t.depends_on for t in graph.tasks})


def _module_cycle(doc: DesignDoc) -> list[str] | None:
    return _cycle({m.code: m.depends_on for m in doc.modules})


def _cycle(graph: dict[str, list[str]]) -> list[str] | None:
    visiting: set[str] = set()
    seen: set[str] = set()
    stack: list[str] = []

    def dfs(node: str) -> list[str] | None:
        visiting.add(node)
        stack.append(node)
        for nxt in graph.get(node, []):
            if nxt in visiting:
                return stack[stack.index(nxt) :] + [nxt]
            if nxt not in seen:
                found = dfs(nxt)
                if found:
                    return found
        visiting.remove(node)
        stack.pop()
        seen.add(node)
        return None

    for node in graph:
        if node not in seen:
            found = dfs(node)
            if found:
                return found
    return None


def _spec_text(doc: SpecDoc) -> str:
    parts = [item.title for item in doc.features + doc.nonfunc]
    parts.extend(str(x) for x in doc.out_of_scope)
    parts.extend(str(x) for x in doc.open_questions)
    parts.extend(src for item in doc.features for src in item.sources)
    return " ".join(parts)
